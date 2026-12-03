"""The Fab assets the signed-in account owns, as read by the Chrome extension from fab.com's own library list.

Read-only and private: the extension sends a compact record per asset (id, title, type, publisher, thumbnail URL, format
names, licence); FabBridge keeps it in one JSON file in its config folder so the library opens instantly next time.
Nothing here buys, adds or downloads anything.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Callable

from .providers.base import ProviderAsset
from .providers.fab import TYPE_MAP
from .providers.fab_meta import QUIXEL_NAMES, QUIXEL_SELLER_IDS

log = logging.getLogger(__name__)
STALE_AFTER = 24 * 3600


class FabLibrary:
    def __init__(self, path: str | Path, send: Callable[[dict], bool] | None = None, changed: Callable[[], None] | None = None):
        self.path = Path(path)
        self.send = send or (lambda m: False)
        self.changed = changed or (lambda: None)
        self.items: list[dict] = []
        self.synced_at: float = 0.0
        self.state = "idle"                  # idle | syncing | failed
        self.message = ""
        self.request_id = ""
        self._incoming: list[dict] = []
        self.load()

    # ---- persistence
    def load(self) -> None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [i for i in d.get("items", []) if isinstance(i, dict) and i.get("uid")]
            self.synced_at = float(d.get("synced_at") or 0)
        except (OSError, ValueError):
            self.items, self.synced_at = [], 0.0

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"synced_at": self.synced_at, "items": self.items}, separators=(",", ":")), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("Could not save the Fab library cache: %s", exc)

    # ---- syncing
    @property
    def stale(self) -> bool:
        return not self.items or time.time() - self.synced_at > STALE_AFTER

    def sync(self) -> bool:
        """Ask the extension for the owned list. False when the extension cannot be reached."""
        if self.state == "syncing":
            return True
        rid = uuid.uuid4().hex[:12]
        log.info("Fab library: asking the extension for the owned list (%s)", rid)
        if not self.send({"type": "sync_library", "request_id": rid}):
            self.state, self.message = "failed", "The Chrome extension is not connected (Settings > Browser Integration)."
            log.warning("Fab library: %s", self.message)
            self.changed()
            return False
        self.request_id, self._incoming = rid, []
        self.state, self.message = "syncing", "Reading your Fab library…"
        self.changed()
        return True

    def on_browser(self, m: dict) -> None:
        t = m.get("type")
        if t not in ("library_page", "library_done", "library_failed") or (self.request_id and m.get("request_id") != self.request_id):
            return
        log.info("Fab library: %s %s", t, {k: (len(v) if k == "items" else v) for k, v in m.items() if k in ("items", "page", "message", "reason", "count")})
        if t == "library_page":
            self._incoming += [i for i in m.get("items") or [] if isinstance(i, dict) and i.get("uid")]
            self.message = f"Reading your Fab library… {len(self._incoming)} so far"
        elif t == "library_done":
            seen, items = set(), []
            for i in self._incoming:                       # newest first, no duplicates
                if i["uid"] not in seen:
                    seen.add(i["uid"])
                    items.append(i)
            self.items, self.synced_at, self.state = items, time.time(), "idle"
            self.message = f"{len(items)} owned assets"
            self.save()
        else:
            self.state, self.message = "failed", str(m.get("message") or "Could not read your Fab library.")
        self.changed()

    # ---- as catalogue assets (so the normal cards, info panel and download flow work on them)
    @staticmethod
    def asset(i: dict) -> ProviderAsset:
        sid, seller = i.get("seller_id") or "", i.get("seller") or ""
        return ProviderAsset(
            provider="fab", provider_id=str(i["uid"]).lower(), name=i.get("title") or i["uid"],
            asset_type=TYPE_MAP.get(i.get("type") or "", "other"), author=seller, preview_url=i.get("thumb") or None,
            large_preview_url=i.get("large") or None, formats=list(i.get("formats") or []), license=", ".join(i.get("licenses") or []),
            source_url=f"https://www.fab.com/listings/{i['uid']}",
            extra={"listing_type": i.get("type") or "", "seller_id": sid, "owned": True, "published_at": i.get("created") or "",
                   "quixel": sid in QUIXEL_SELLER_IDS or seller.strip().lower() in QUIXEL_NAMES})

    def assets(self) -> list[ProviderAsset]:
        return [self.asset(i) for i in self.items]
