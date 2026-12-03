"""Application configuration and directory layout.

All locations are configurable and none are hardcoded. Defaults follow
platform conventions (XDG on Linux, %APPDATA% on Windows, ~/Library on macOS).
The asset library lives outside the install directory by default.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass, asdict, field
from pathlib import Path

log = logging.getLogger(__name__)

APP_NAME = "FabBridge"


def _default_config_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME


def _default_cache_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP_NAME / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / APP_NAME
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / APP_NAME


@dataclass
class Settings:
    config_dir: str = field(default_factory=lambda: str(_default_config_dir()))
    library_dir: str = field(default_factory=lambda: str(Path.home() / APP_NAME / "Library"))
    cache_dir: str = field(default_factory=lambda: str(_default_cache_dir()))
    temp_dir: str = field(default_factory=lambda: str(_default_cache_dir() / "tmp"))
    # Directory the user's browser saves Fab downloads to (folder-watch source).
    watch_dir: str = field(default_factory=lambda: str(Path.home() / "Downloads"))
    # Local TCP port the Fab Launcher "Custom (socket port)" export target posts to.
    launcher_port: int = 13291
    # Local TCP port Houdini sessions connect to (Phase 4).
    houdini_port: int = 13292
    # Saved advanced import options (see application/options_dialog.py for the keys and defaults).
    import_defaults: dict = field(default_factory=dict)
    # Interface
    view_mode: str = "grid"                 # grid | compact | list
    thumb_size: int = 190                   # target card width in px (the slider in the toolbar)
    nav_collapsed: list = field(default_factory=lambda: ["CATEGORIES"])   # sidebar groups the user folded away
    # Downloads
    max_downloads: int = 3                  # simultaneous downloads
    auto_import_after_download: bool = False   # send a finished download straight to the connected Houdini
    delete_archives_after_import: bool = True   # remove the downloaded .zip from Downloads once it is in the library
    batch_quality: str = "4k"               # last quality chosen in the batch download dialog (remembered between sessions)
    default_resolution: str = "2k"          # preselected size in the download controls when the asset offers it
    # Application updates (documentation/product-plan.md): where releases are published and how often to look.
    update_source: str = "elliottfilms/FabBridge"              # https URL of the FabBridge manifest or a GitHub Releases API list; empty = not configured
    update_channel: str = "stable"          # stable | beta
    path_mode: str = "absolute"                  # absolute | env | hip | job: how library file paths are written on Houdini nodes
    path_var: str = "QUIXEL_LIB"                 # the variable used when path_mode is env
    colorspace_map: dict = field(default_factory=dict)   # logical space -> OCIO name overrides, e.g. {"srgb_texture": "sRGB - Texture"}
    scene_units: str = "m"                       # the unit of the Houdini scene; imports are scaled to it (see fabbridge_houdini/units.py)
    merge_batch: bool = True                     # "Import selected" ties the new Solaris nodes together with one Merge LOP
    track_scene_state: bool = True               # the Import button returns when the imported nodes are deleted in Houdini
    update_check_on_startup: bool = True
    # Preferred Fab download choice, used to preselect (never to download without asking): "" = FabBridge's own Houdini-aware pick
    default_fab_quality: str = ""           # high | medium | low | raw | ""
    default_fab_format: str = ""            # FBX | USD | GLB | ... | ""
    # Which browser integration Fab downloads use. Chrome is the default; another browser is used only when chosen here.
    browser: str = "chrome"                 # chrome | edge

    @property
    def db_path(self) -> Path:
        return Path(self.config_dir) / "fabbridge.sqlite3"

    @property
    def captures_dir(self) -> Path:
        return Path(self.cache_dir) / "captures"

    def ensure_dirs(self) -> None:
        for p in (self.config_dir, self.library_dir, self.cache_dir, self.temp_dir, self.captures_dir):
            Path(p).mkdir(parents=True, exist_ok=True)


def settings_path(config_dir: str | None = None) -> Path:
    return Path(config_dir or _default_config_dir()) / "settings.json"


def load_settings(config_dir: str | None = None) -> Settings:
    path = settings_path(config_dir)
    s = Settings()
    if config_dir:
        s.config_dir = config_dir
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for k, v in data.items():
                if hasattr(s, k):
                    setattr(s, k, v)
        except (OSError, json.JSONDecodeError) as exc:
            log.error("Could not read settings %s (%s); using defaults", path, exc)
    return s


def save_settings(s: Settings) -> None:
    path = settings_path(s.config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
