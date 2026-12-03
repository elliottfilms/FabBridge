"""Shared application services (settings, database, library) with no Qt dependency."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from ..backend.asset_manager.library import Library
from ..config import Settings, load_settings
from ..database.db import Database

log = logging.getLogger(__name__)


@dataclass
class AppContext:
    settings: Settings
    db: Database
    library: Library

    @classmethod
    def create(cls, config_dir: str | None = None, library_dir: str | None = None) -> "AppContext":
        s = load_settings(config_dir)
        if library_dir:
            s.library_dir = library_dir
        s.ensure_dirs()
        db = Database(s.db_path)
        lib = Library(Path(s.library_dir), db)
        return cls(s, db, lib)


def setup_logging(config_dir: str) -> None:
    """Log to <config>/fabbridge.log (and the console if there is one). Unhandled exceptions are logged too,
    because a windowless launch has nowhere else to show them."""
    import sys
    Path(config_dir).mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(Path(config_dir) / "fabbridge.log", encoding="utf-8")]
    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers, force=True)

    def _hook(exc_type, exc, tb):
        logging.getLogger("fabbridge").critical("Unhandled exception", exc_info=(exc_type, exc, tb))
        sys.__excepthook__(exc_type, exc, tb)
    sys.excepthook = _hook
