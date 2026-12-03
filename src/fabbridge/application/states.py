"""One vocabulary for where an asset is in the pipeline, shared by cards, the info panel and the status bar.

available -> queued -> downloading -> processing -> downloaded -> importing -> imported
                          |                              |            |
                        failed                        missing    import_failed
"""
from __future__ import annotations

from . import theme

LABEL = {
    "available": "Available", "queued": "Download queued", "paused": "Download paused", "downloading": "Downloading",
    "failed": "Download failed", "processing": "Processing", "downloaded": "Downloaded", "ready": "Ready to import",
    "importing": "Importing", "imported": "Imported", "import_failed": "Import failed", "missing": "Missing local files",
}
COLOR = {
    "available": theme.MUTED, "queued": theme.MUTED, "paused": theme.WARN, "downloading": theme.ACCENT, "failed": theme.BAD,
    "processing": theme.WARN, "downloaded": theme.OK, "ready": theme.OK, "importing": theme.ACCENT, "imported": theme.ACCENT,
    "import_failed": theme.BAD, "missing": theme.BAD,
}
# badge icon (name in icons.SHAPES) per state; None = no badge
BADGE = {"queued": "recent", "paused": "pause", "downloading": "progress", "processing": "progress", "failed": "missing",
         "downloaded": "check", "ready": "check", "importing": "progress", "imported": "check", "import_failed": "missing",
         "missing": "missing"}
IN_FLIGHT = {"queued", "paused", "downloading", "processing", "importing"}
IN_LIBRARY = {"downloaded", "ready", "importing", "imported", "import_failed", "missing"}


def from_asset(asset: dict) -> str:
    """State of something that is in the library, from its database row."""
    if asset.get("state") == "missing":
        return "missing"
    return {"importing": "importing", "imported": "imported", "failed": "import_failed"}.get(asset.get("import_status"), "downloaded")


def from_task(task_state: str) -> str | None:
    return {"queued": "queued", "running": "downloading", "paused": "paused", "done": "processing", "failed": "failed"}.get(task_state)
