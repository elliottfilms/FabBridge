"""Local asset library: inspect, ingest, index, re-index, missing-file detection.

Layout::

    <library_dir>/<asset-slug>/
        asset.json      FabBridge metadata (portable source of truth)
        source/         original files exactly as downloaded (never modified)
        converted/      derived data (RAT/EXR, previews); safe to delete

Original files are copied/moved into ``source/`` and never rewritten.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path

from ...database.db import Database
from .textures import IMAGE_EXTS, classify_texture

log = logging.getLogger(__name__)

MESH_EXTS = {".fbx", ".obj", ".gltf", ".glb", ".usd", ".usda", ".usdc", ".usdz", ".abc", ".blend", ".ma", ".mb"}
LOD_RE = re.compile(r"(?:^|[_\-. ])lod[_\-]?(\d+)(?:$|[_\-. ])", re.I)
META_FILE = "asset.json"
PREVIEW_NAME = "fab_preview.jpg"                 # picture from a linked Fab listing
PROVIDER_PREVIEW = "provider_preview.jpg"        # picture from a provider download (e.g. Poly Haven)
PREVIEW_NAMES = (PREVIEW_NAME, PROVIDER_PREVIEW)
PROVIDER_FOLDERS = {"polyhaven": "PolyHaven", "fab": "Fab"}
TYPE_FOLDERS = {"surface": "Materials", "model": "Models", "hdri": "HDRIs", "decal": "Decals", "plant": "Vegetation",
                "environment": "Environments"}
HDRI_EXTS = {".hdr", ".exr"}
RES_RE = re.compile(r"(?:^|[_\-. ])(\d{1,2})k(?:$|[_\-. ])", re.I)
INVENTORY_KEYS = ("meshes", "textures", "hdris", "other_files", "formats", "lods")


def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
    return s[:80] or "asset"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_directory(root: Path, hint: str | None = None) -> dict:
    """Describe what is actually in a downloaded asset. Makes no assumptions about structure.

    ``hint`` is the asset type when a provider already knows it: only then are .exr files treated as environment
    maps (an .exr inside a material is a data texture); .hdr is always an environment map."""
    root = Path(root)
    meshes, textures, other, hdris = [], [], [], []
    total = 0
    hashes: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        size = p.stat().st_size
        total += size
        hashes.append(file_sha256(p))
        ext = p.suffix.lower()
        if ext in HDRI_EXTS and (ext == ".hdr" or hint == "hdri"):
            r = RES_RE.search(p.stem)
            hdris.append({"file": rel, "format": ext.lstrip("."), "resolution": f"{r.group(1)}K" if r else None,
                          "size": size})
        elif ext in MESH_EXTS:
            m = LOD_RE.search(p.stem)
            meshes.append({"file": rel, "format": ext.lstrip("."), "lod": int(m.group(1)) if m else None})
        elif ext in IMAGE_EXTS:
            info = classify_texture(p.name)
            info["file"] = rel
            textures.append(info)
        else:
            other.append(rel)
    return {
        "meshes": meshes,
        "textures": textures,
        "hdris": hdris,
        "other_files": other,
        "formats": sorted({m["format"] for m in meshes}),
        "lods": sorted({m["lod"] for m in meshes if m["lod"] is not None}),
        "size_bytes": total,
        "content_hash": hashlib.sha256("".join(sorted(hashes)).encode()).hexdigest() if hashes else None,
    }


def guess_asset_type(inv: dict, name: str = "", hint: str | None = None) -> str:
    if hint:
        return hint
    if inv.get("hdris") and not inv["meshes"] and not inv["textures"]:
        return "hdri"
    if inv["meshes"]:
        return "model"
    if inv["textures"]:
        return "decal" if "decal" in name.lower() else "surface"
    return "other"


class Library:
    def __init__(self, library_dir: str | Path, db: Database):
        self.root = Path(library_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = db

    # -- ingest ---------------------------------------------------------
    def add_from_directory(self, src: Path, name: str, origin: str, move: bool = False,
                           meta: dict | None = None, subdir: str | None = None, uid: str | None = None,
                           asset_type: str | None = None, **fields) -> dict:
        """Copy (or move) ``src`` into the library as a new asset. Returns the asset row.

        Duplicate content (same hash) is detected and reported, not silently re-added, for assets without a
        provider identity. ``uid``/``subdir``/``asset_type`` are used for provider downloads (stable
        "provider:id" identity, library/<Provider>/<Type>/<asset>/ layout, known type).
        """
        src = Path(src)
        if not src.is_dir():
            raise NotADirectoryError(f"{src} is not a directory")
        inv = inspect_directory(src, hint=asset_type)
        if not inv["content_hash"]:
            raise ValueError(f"{src} contains no files")
        if uid is None:
            for existing in self.db.search_assets():
                if existing["content_hash"] == inv["content_hash"] and Path(existing["local_path"] or "").exists():
                    log.info("Duplicate of existing asset %s; not re-adding", existing["name"])
                    existing["duplicate"] = True
                    return existing
        slug = slugify(name)
        base = self.root / subdir if subdir else self.root
        dest = base / slug
        n = 2
        while dest.exists():
            dest = base / f"{slug}_{n}"
            n += 1
        dest.mkdir(parents=True)
        source_dir = dest / "source"
        (shutil.move if move else shutil.copytree)(str(src), str(source_dir))
        (dest / "converted").mkdir()
        inv = inspect_directory(source_dir, hint=asset_type)  # re-inspect: paths are now relative to source/
        record = {
            "schema": 1,
            "name": name,
            "origin": origin,
            "downloaded": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "local_path": str(dest),
            **({"uid": uid, "provider": fields.get("provider"), "provider_id": fields.get("provider_id"),
                "provider_meta": fields.get("provider_meta") or {}} if uid else {}),
            "asset_type": guess_asset_type(inv, name, asset_type),
            "inventory": {k: inv[k] for k in INVENTORY_KEYS},
            "import_status": "none",
            "fab": {k: fields.get(k) for k in ("fab_listing", "listing_url", "publisher", "license")},
            "extra": meta or {},
        }
        (dest / META_FILE).write_text(json.dumps(record, indent=2), encoding="utf-8")
        return self._index(dest, record, inv)

    # -- provider downloads ---------------------------------------------------
    def register_provider_download(self, asset, plan, staging: Path, preview_bytes: bytes | None = None) -> dict:
        """Put a finished provider download into the library.

        ``staging`` holds the downloaded files (``<variant>/<files>``). A new asset is created under
        ``<Provider>/<Type>/<name>/source/<variant>/``; if the asset is already in the library the new variant
        (another resolution/format) is merged into it instead of creating a duplicate. The staging folder is
        consumed (moved), the original provider files are never modified afterwards.
        """
        existing = self.db.get_asset_by_uid(asset.uid)
        if existing and (Path(existing["local_path"] or "") / "source").is_dir():
            row = self.add_variant(existing["id"], staging, asset_type=asset.asset_type)
        else:
            subdir = f"{PROVIDER_FOLDERS.get(asset.provider, slugify(asset.provider))}/" \
                     f"{TYPE_FOLDERS.get(asset.asset_type, 'Other')}"
            row = self.add_from_directory(
                staging, asset.name, "provider", move=True, subdir=subdir, uid=asset.uid, asset_type=asset.asset_type,
                provider=asset.provider, provider_id=asset.provider_id, listing_url=asset.source_url,
                publisher=asset.author or None, license=asset.license or None, provider_meta=asset.to_meta())
        if preview_bytes:
            conv = Path(row["local_path"]) / "converted"
            conv.mkdir(exist_ok=True)
            (conv / PROVIDER_PREVIEW).write_bytes(preview_bytes)
            row = self.db.get_asset(row["id"])
        if asset.tags:
            self.db.add_tags(row["id"], asset.tags)
        return row

    def add_variant(self, asset_id: int, src: Path, asset_type: str | None = None) -> dict:
        """Merge freshly downloaded files into an existing asset's source/ folder and refresh its inventory."""
        a = self.db.get_asset(asset_id)
        if not a or not a["local_path"]:
            raise ValueError("asset not found")
        dest = Path(a["local_path"])
        src = Path(src)
        for f in sorted(src.rglob("*")):
            if f.is_file():
                target = dest / "source" / f.relative_to(src)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(f, target)                             # same file name = same variant: replaced, not duplicated
        shutil.rmtree(src, ignore_errors=True)
        meta_file = dest / META_FILE
        record = json.loads(meta_file.read_text(encoding="utf-8"))
        hint = asset_type or record.get("asset_type")
        inv = inspect_directory(dest / "source", hint=hint)
        record["inventory"] = {k: inv[k] for k in INVENTORY_KEYS}
        record["asset_type"] = guess_asset_type(inv, a["name"], hint)
        meta_file.write_text(json.dumps(record, indent=2), encoding="utf-8")
        return self._index(dest, record, inv)

    def _index(self, dest: Path, record: dict, inv: dict) -> dict:
        # Stable id from content only, so linking a Fab listing later never changes identity.
        uid = record.get("uid") or "local-" + (inv["content_hash"] or "")[:16]
        fab = record["fab"]
        aid = self.db.upsert_asset(
            uid, record["name"], record["origin"],
            fab_listing=fab.get("fab_listing"), listing_url=fab.get("listing_url"),
            publisher=fab.get("publisher"), license=fab.get("license"),
            asset_type=record["asset_type"], local_path=str(dest), state="downloaded",
            import_status=record.get("import_status", "none"),
            content_hash=inv["content_hash"], size_bytes=inv["size_bytes"],
            provider=record.get("provider"), provider_id=record.get("provider_id"),
            meta={"inventory": record["inventory"], "extra": record.get("extra", {}),
                  **({"provider_meta": record["provider_meta"]} if record.get("provider_meta") else {}),
                  **({"listing": record["listing"]} if record.get("listing") else {}),
                  **({"components": record["components"]} if record.get("components") else {})},
        )
        return self.db.get_asset(aid)

    # -- maintenance ----------------------------------------------------
    def reindex(self) -> int:
        """Rebuild the DB index from asset.json files on disk. Returns assets indexed."""
        count = 0
        for meta_file in self._asset_records():
            try:
                record = json.loads(meta_file.read_text(encoding="utf-8"))
                dest = meta_file.parent
                inv = inspect_directory(dest / "source", hint=record.get("asset_type"))
                record["local_path"] = str(dest)  # tolerate a moved library
                record["inventory"] = {k: inv[k] for k in INVENTORY_KEYS}
                self._index(dest, record, inv)
                count += 1
            except (OSError, json.JSONDecodeError, KeyError) as exc:
                log.error("Skipping unreadable asset %s: %s", meta_file, exc)
        return count

    def _asset_records(self) -> list[Path]:
        """asset.json files at depth 1-3 (library/<asset>, library/<Provider>/<Type>/<asset>), never in
        quarantine and never inside an asset's own source/ or converted/ folders."""
        found = []
        for depth in (1, 2, 3):
            pattern = "/".join(["*"] * depth) + f"/{META_FILE}"
            found += [m for m in self.root.glob(pattern)
                      if not any(part.startswith(".") or part in ("source", "converted")
                                 for part in m.relative_to(self.root).parts[:-1])]
        return sorted(set(found))

    def check_missing(self) -> list[dict]:
        """Mark assets whose files are gone as 'missing' (and restore the flag if they return)."""
        missing = []
        for a in self.db.search_assets():
            path = Path(a["local_path"] or "")
            gone = not (path / "source").is_dir()
            new_state = "missing" if gone else ("downloaded" if a["state"] == "missing" else a["state"])
            if new_state != a["state"]:
                self.db.upsert_asset(a["uid"], a["name"], a["origin"], state=new_state)
            if gone:
                missing.append(a)
        return missing

    def recover(self, temp_dir: str | Path | None = None, max_age_hours: float = 1.0) -> dict:
        """Clean up after an interrupted session. Nothing is deleted from the library.

        * folders in the library with no asset.json are half-copied imports: moved aside into
          ``.incomplete/`` (the user can inspect or delete them) so they never show up as assets;
        * stale extraction folders in ``temp_dir`` (older than ``max_age_hours``) are removed.
        """
        report = {"incomplete": [], "temp_removed": 0}
        quarantine = self.root / ".incomplete"
        # An unfinished import is a folder holding source/ or converted/ but no asset.json (the record is written
        # last). Provider container folders (PolyHaven/Materials/...) hold neither and are left alone.
        for d in self._unfinished_imports():
            quarantine.mkdir(exist_ok=True)
            target = quarantine / d.name
            n = 2
            while target.exists():
                target = quarantine / f"{d.name}_{n}"
                n += 1
            shutil.move(str(d), str(target))
            report["incomplete"].append(d.name)
            log.warning("Moved incomplete import %s to %s", d, target)
        if temp_dir and Path(temp_dir).is_dir():
            cutoff = time.time() - max_age_hours * 3600
            for d in Path(temp_dir).iterdir():
                try:
                    if d.is_dir() and d.stat().st_mtime < cutoff:
                        shutil.rmtree(d, ignore_errors=True)
                        report["temp_removed"] += 1
                except OSError:
                    pass
        return report

    def _unfinished_imports(self) -> list[Path]:
        out = []
        for depth in (1, 2, 3):
            for d in self.root.glob("/".join(["*"] * depth)):
                rel = d.relative_to(self.root).parts
                if (not d.is_dir() or any(x.startswith(".") or x in ("source", "converted") for x in rel)
                        or (d / META_FILE).exists()):
                    continue
                if (d / "source").is_dir() or (d / "converted").is_dir():
                    out.append(d)
        return out

    def record_component(self, asset_id: int, usd_path: str) -> None:
        """Remember a USD component Houdini wrote for this asset (asset.json + index), without duplicates."""
        a = self.db.get_asset(asset_id)
        if not a or not a["local_path"]:
            return
        meta_file = Path(a["local_path"]) / META_FILE
        record = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
        comps = record.setdefault("components", [])
        norm = str(usd_path).replace("\\", "/")
        if norm not in comps:
            comps.append(norm)
        meta_file.write_text(json.dumps(record, indent=2), encoding="utf-8")
        meta = dict(a["meta"])
        meta["components"] = comps
        self.db.upsert_asset(a["uid"], a["name"], a["origin"], meta=meta)

    def link_listing(self, asset_id: int, listing, preview_bytes: bytes | None = None) -> dict:
        """Attach Fab listing metadata (and optionally its preview image) to a library asset.

        Only FabBridge's own files change (asset.json, converted/fab_preview.*); source/ is untouched.
        """
        a = self.db.get_asset(asset_id)
        if not a or not a["local_path"]:
            raise ValueError("asset not found")
        dest = Path(a["local_path"])
        meta_file = dest / META_FILE
        record = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {"fab": {}}
        meta = listing.to_meta()
        licence = ", ".join(listing.licenses) or None
        record.setdefault("fab", {}).update({"fab_listing": listing.uid, "listing_url": listing.url,
                                             "publisher": listing.seller or None, "license": licence})
        record["listing"] = meta
        record["provider"], record["provider_id"] = "fab", listing.uid          # so the library knows it is this Fab item
        if preview_bytes:
            (dest / "converted").mkdir(exist_ok=True)
            (dest / "converted" / PREVIEW_NAME).write_bytes(preview_bytes)
        meta_file.write_text(json.dumps(record, indent=2), encoding="utf-8")
        new_meta = dict(a["meta"])
        new_meta["listing"] = meta
        self.db.upsert_asset(a["uid"], a["name"], a["origin"], fab_listing=listing.uid, listing_url=listing.url,
                             publisher=listing.seller or None, license=licence, meta=new_meta,
                             provider="fab", provider_id=listing.uid)
        self.db.add_tags(asset_id, listing.tags)
        return self.db.get_asset(asset_id)

    def delete(self, asset_id: int, delete_files: bool = True) -> None:
        a = self.db.get_asset(asset_id)
        if not a:
            return
        if delete_files and a["local_path"]:
            p = Path(a["local_path"]).resolve()
            # Safety: only ever delete inside the library root, and only a folder holding asset.json.
            if self.root.resolve() in p.parents and (p / META_FILE).exists():
                shutil.rmtree(p)
            else:
                log.error("Refusing to delete %s: not a library asset folder", p)
        self.db.delete_asset(asset_id)
