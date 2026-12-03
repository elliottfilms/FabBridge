"""Acquisition service: provider choice -> download plan -> background download -> library registration.

This is the one place that knows how the three subsystems fit together, so the UI only has to say
"download this asset at this resolution" and listen for progress:

    provider.plan_download()  ->  DownloadManager (staging folder, resumable)  ->  Library.register_provider_download()

Downloads are staged under ``<staging_root>/<provider>_<id>/<variant>/`` (a stable path, so an interrupted
download resumes), and only when every file is complete and verified do they move into the library. A download that
fails or is cancelled never produces a library entry, and an already-downloaded variant is never fetched twice.
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .asset_manager.library import Library
from .downloads.manager import DONE, FINISHED, DownloadManager, TaskView
from .providers.base import ProviderAsset, ProviderError
from .providers.registry import ProviderRegistry

log = logging.getLogger(__name__)


@dataclass
class Started:
    task_id: str
    label: str
    already_running: bool = False


class Acquisition:
    def __init__(self, registry: ProviderRegistry, manager: DownloadManager, library: Library,
                 staging_root: str | Path, on_registered: Callable[[dict, TaskView], None] | None = None,
                 on_error: Callable[[str, str], None] | None = None):
        self.registry, self.manager, self.library = registry, manager, library
        self.staging_root = Path(staging_root)
        self.on_registered = on_registered or (lambda row, view: None)
        self.on_error = on_error or (lambda label, why: None)
        self._active: dict[tuple, str] = {}               # (uid, variant) -> task id, to avoid duplicate downloads
        self._lock = threading.Lock()

    @staticmethod
    def _safe(text: str) -> str:
        return re.sub(r"[^A-Za-z0-9._-]+", "_", text)[:80] or "x"

    def start(self, provider_id: str, asset_id: str, **choice) -> Started:
        """Plan and queue a download. Network calls happen here (details/files), so call it off the UI thread.
        Raises ProviderError with a readable message if the choice isn't available."""
        provider = self.registry.get(provider_id)
        if not provider.can_download:
            raise ProviderError(f"{provider.name} does not support direct downloads.")
        asset = provider.details(asset_id)
        plan = provider.plan_download(asset_id, **choice)
        key = (asset.uid, plan.variant)
        with self._lock:
            tid = self._active.get(key)
            if tid:
                v = self.manager.task(tid)
                if v and v.state not in FINISHED:
                    return Started(tid, plan.label, already_running=True)
        staging = self.staging_root / f"{self._safe(asset.uid)}"
        variant_dir = staging / self._safe(plan.variant or "default")
        tid = self.manager.submit(plan, variant_dir, on_complete=lambda view, a=asset: self._finished(a, view, staging))
        with self._lock:
            self._active[key] = tid
        return Started(tid, plan.label)

    def _finished(self, asset: ProviderAsset, view: TaskView, staging: Path) -> None:
        """Runs on a download worker thread once every file is complete and verified."""
        preview = None
        if asset.large_preview_url or asset.preview_url:
            try:
                preview = self.registry.get(asset.provider).fetch_image(asset.large_preview_url or asset.preview_url)
            except ProviderError as exc:                       # a missing preview must not fail the download
                log.warning("Preview for %s not saved: %s", asset.uid, exc)
        try:
            row = self.library.register_provider_download(asset, view.plan, staging, preview)
        except Exception as exc:
            log.exception("Registering %s in the library failed", asset.uid)
            self.on_error(view.plan.label, f"Downloaded, but adding it to the library failed: {exc}")
            raise
        self.on_registered(row, view)

    def downloaded_ids(self, provider_id: str) -> set[str]:
        return self.library.db.provider_ids(provider_id)
