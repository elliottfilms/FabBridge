"""SQLite persistence for the asset library.

The per-asset ``asset.json`` is the portable source of truth; this database is
an index that can always be rebuilt by re-scanning the library directory.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS assets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    uid           TEXT UNIQUE NOT NULL,        -- stable id: fab listing uid if known, else generated
    name          TEXT NOT NULL,
    origin        TEXT NOT NULL,               -- 'launcher' | 'browser' | 'local'
    fab_listing   TEXT,                        -- Fab listing uid, if known
    listing_url   TEXT,
    publisher     TEXT,
    asset_type    TEXT,                        -- 'model' | 'surface' | 'decal' | 'plant' | 'other'
    license       TEXT,
    local_path    TEXT,
    state         TEXT NOT NULL DEFAULT 'downloaded',  -- 'acquired' | 'downloaded' | 'missing'
    import_status TEXT NOT NULL DEFAULT 'none',
    added_at      REAL NOT NULL,
    content_hash  TEXT,
    size_bytes    INTEGER DEFAULT 0,
    meta_json     TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_assets_name ON assets(name);
CREATE INDEX IF NOT EXISTS idx_assets_hash ON assets(content_hash);
CREATE TABLE IF NOT EXISTS tags (
    asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    tag      TEXT NOT NULL,
    PRIMARY KEY (asset_id, tag)
);
CREATE TABLE IF NOT EXISTS collections (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS flags (
    key  TEXT NOT NULL,          -- card key: "polyhaven:rock_01", "fab:<uuid>" or "local:<uid>"
    flag TEXT NOT NULL,          -- 'favourite' | 'owned' (the user's own note that a Fab listing is in their library)
    PRIMARY KEY (key, flag)
);
CREATE TABLE IF NOT EXISTS collection_assets (
    collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    asset_id      INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    PRIMARY KEY (collection_id, asset_id)
);
"""


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),)
            )

    def _migrate(self) -> None:
        """Additive migrations only, so an existing library keeps working (old rows get NULL provider = local/other)."""
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(assets)")}
        for col in ("provider", "provider_id"):
            if col not in cols:
                self._conn.execute(f"ALTER TABLE assets ADD COLUMN {col} TEXT")
        if "imported_at" not in cols:                 # when the asset last reached Houdini (the "Recently imported" list)
            self._conn.execute("ALTER TABLE assets ADD COLUMN imported_at REAL")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_assets_provider ON assets(provider, provider_id)")

    def get_asset_by_provider(self, provider: str, provider_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM assets WHERE provider=? AND provider_id=?",
                                     (provider, provider_id)).fetchone()
        return self._asset(row) if row else None

    def provider_ids(self, provider: str) -> set[str]:
        """Provider ids already in the library: lets the UI mark catalogue cards as downloaded."""
        with self._lock:
            return {r[0] for r in self._conn.execute(
                "SELECT provider_id FROM assets WHERE provider=? AND state!='missing'", (provider,))}

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- assets ---------------------------------------------------------
    def upsert_asset(self, uid: str, name: str, origin: str, **fields: Any) -> int:
        meta = fields.pop("meta", None)
        allowed = {"fab_listing", "listing_url", "publisher", "asset_type", "license", "local_path",
                   "state", "import_status", "content_hash", "size_bytes", "provider", "provider_id", "imported_at"}
        if fields.get("import_status") == "imported" and "imported_at" not in fields:
            fields["imported_at"] = time.time()
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown asset fields: {sorted(bad)}")
        with self._lock, self._conn:
            row = self._conn.execute("SELECT id FROM assets WHERE uid=?", (uid,)).fetchone()
            if row is None:
                cols = ["uid", "name", "origin", "added_at", "meta_json"] + list(fields)
                vals = [uid, name, origin, time.time(), json.dumps(meta or {})] + list(fields.values())
                cur = self._conn.execute(
                    f"INSERT INTO assets({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals
                )
                return int(cur.lastrowid)
            sets = ["name=?"] + [f"{k}=?" for k in fields]
            vals = [name] + list(fields.values())
            if meta is not None:
                sets.append("meta_json=?")
                vals.append(json.dumps(meta))
            self._conn.execute(f"UPDATE assets SET {','.join(sets)} WHERE id=?", vals + [row["id"]])
            return int(row["id"])

    def get_asset(self, asset_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
        return self._asset(row) if row else None

    def get_asset_by_uid(self, uid: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM assets WHERE uid=?", (uid,)).fetchone()
        return self._asset(row) if row else None

    def search_assets(self, text: str = "", asset_type: str | None = None, state: str | None = None,
                      collection: str | None = None, tag: str | None = None, provider: str | None = None) -> list[dict]:
        sql = ["SELECT DISTINCT a.* FROM assets a"]
        args: list[Any] = []
        if collection:
            sql.append("JOIN collection_assets ca ON ca.asset_id=a.id JOIN collections c ON c.id=ca.collection_id")
        if tag:
            sql.append("JOIN tags t ON t.asset_id=a.id")
        where = []
        if text:
            where.append("(a.name LIKE ? ESCAPE '\\' OR a.publisher LIKE ? ESCAPE '\\')")
            like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            args += [like, like]
        if provider:
            where.append("a.provider=?"); args.append(provider)
        if asset_type:
            where.append("a.asset_type=?"); args.append(asset_type)
        if state:
            where.append("a.state=?"); args.append(state)
        if collection:
            where.append("c.name=?"); args.append(collection)
        if tag:
            where.append("t.tag=?"); args.append(tag)
        if where:
            sql.append("WHERE " + " AND ".join(where))
        sql.append("ORDER BY a.added_at DESC")
        with self._lock:
            rows = self._conn.execute(" ".join(sql), args).fetchall()
        return [self._asset(r) for r in rows]

    def set_flag(self, key: str, flag: str, on: bool = True) -> None:
        with self._lock, self._conn:
            if on:
                self._conn.execute("INSERT OR IGNORE INTO flags(key, flag) VALUES(?,?)", (key, flag))
            else:
                self._conn.execute("DELETE FROM flags WHERE key=? AND flag=?", (key, flag))

    def flagged(self, flag: str) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT key FROM flags WHERE flag=?", (flag,))}

    def delete_asset(self, asset_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM assets WHERE id=?", (asset_id,))

    def find_duplicates(self) -> list[list[dict]]:
        with self._lock:
            hashes = [r[0] for r in self._conn.execute(
                "SELECT content_hash FROM assets WHERE content_hash IS NOT NULL "
                "GROUP BY content_hash HAVING COUNT(*)>1")]
        return [[self._asset(r) for r in self._conn.execute(
            "SELECT * FROM assets WHERE content_hash=?", (h,))] for h in hashes]

    def storage_usage(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COALESCE(SUM(size_bytes),0) FROM assets").fetchone()[0])

    # -- tags & collections ---------------------------------------------
    def add_tags(self, asset_id: int, tags: Iterable[str]) -> None:
        with self._lock, self._conn:
            self._conn.executemany("INSERT OR IGNORE INTO tags(asset_id,tag) VALUES(?,?)",
                                   [(asset_id, t.strip().lower()) for t in tags if t.strip()])

    def get_tags(self, asset_id: int) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute(
                "SELECT tag FROM tags WHERE asset_id=? ORDER BY tag", (asset_id,))]

    def create_collection(self, name: str) -> int:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO collections(name) VALUES(?)", (name,))
            return int(self._conn.execute("SELECT id FROM collections WHERE name=?", (name,)).fetchone()[0])

    def list_collections(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute("SELECT name FROM collections ORDER BY name")]

    def add_to_collection(self, collection: str, asset_id: int) -> None:
        cid = self.create_collection(collection)
        with self._lock, self._conn:
            self._conn.execute("INSERT OR IGNORE INTO collection_assets VALUES(?,?)", (cid, asset_id))

    def remove_from_collection(self, collection: str, asset_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM collection_assets WHERE asset_id=? AND collection_id=(SELECT id FROM collections WHERE name=?)",
                (asset_id, collection))

    def rename_collection(self, old: str, new: str) -> bool:
        """Rename; False if ``new`` is empty or already taken (collections stay unique)."""
        new = new.strip()
        if not new or old == new:
            return False
        with self._lock, self._conn:
            if self._conn.execute("SELECT 1 FROM collections WHERE name=?", (new,)).fetchone():
                return False
            return self._conn.execute("UPDATE collections SET name=? WHERE name=?", (new, old)).rowcount > 0

    def delete_collection(self, name: str) -> None:
        """Deletes the collection only; its assets stay in the library."""
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM collections WHERE name=?", (name,))

    def collections_of(self, asset_id: int) -> list[str]:
        with self._lock:
            return [r[0] for r in self._conn.execute(
                "SELECT c.name FROM collections c JOIN collection_assets ca ON ca.collection_id=c.id "
                "WHERE ca.asset_id=? ORDER BY c.name", (asset_id,))]

    @staticmethod
    def _asset(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["meta"] = json.loads(d.pop("meta_json") or "{}")
        return d
