"""Browser-assisted acquisition: watch a download folder for finished Fab packages.

Polling (stdlib, works the same on Windows and Linux). A file is reported only
after its size has been stable for two consecutive polls and it is not a
partial-download file. Candidates are *reported*, never ingested automatically:
the caller (UI) decides, because a Downloads folder holds unrelated archives.
"""
from __future__ import annotations

from pathlib import Path

from .archives import looks_like_asset

PARTIAL_SUFFIXES = {".crdownload", ".part", ".partial", ".tmp", ".download"}


class FolderWatcher:
    def __init__(self, watch_dir: str | Path):
        self.watch_dir = Path(watch_dir)
        self._sizes: dict[Path, int] = {}
        self._reported: set[Path] = set()
        # Anything already present at startup is not "new".
        self._baseline = {p for p in self._iter_files()}

    def mark_reported(self, path) -> None:
        """A file that something else already handled (e.g. a download the Chrome extension reported) is not "new"."""
        self._reported.add(Path(path))

    def _iter_files(self):
        try:
            for p in self.watch_dir.iterdir():
                if p.is_file() and p.suffix.lower() not in PARTIAL_SUFFIXES:
                    yield p
        except OSError:
            return

    def poll(self) -> list[Path]:
        """Return newly completed asset-looking archives since the last poll."""
        ready: list[Path] = []
        current = set()
        for p in self._iter_files():
            current.add(p)
            if p in self._baseline or p in self._reported or p.suffix.lower() != ".zip":
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if self._sizes.get(p) == size and size > 0:
                if looks_like_asset(p):
                    ready.append(p)
                self._reported.add(p)
            else:
                self._sizes[p] = size
        for gone in set(self._sizes) - current:
            self._sizes.pop(gone, None)
        return ready
