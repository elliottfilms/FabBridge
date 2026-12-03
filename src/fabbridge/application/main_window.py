"""Main window: sidebar | toolbar + asset browser | info panel, with the download manager along the bottom."""
from __future__ import annotations

import logging
import platform
import time
import uuid
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox, QPushButton,
                               QSplitter, QVBoxLayout, QWidget)

from ..backend.acquisition import Acquisition
from ..backend import browser_integration as bi, search
from ..backend.fab_library import FabLibrary
from ..backend.browser_downloads import BrowserDownloads, Request as BrowserRequest, launch_browser_background
from .browser_page import BrowserApi
from ..backend.downloads.manager import CANCELLED, DONE, FAILED, DownloadManager
from ..backend.fab_connector.client import FabClient, FabError
from ..backend.fab_connector.listing import parse_listing_ref
from ..backend.houdini_bridge.import_log import ImportLog, ImportRecord
from ..backend.houdini_bridge.payload import build_import_payload, importable, verify_payload
from ..backend.houdini_bridge.server import BridgeError, HoudiniBridgeServer, Job
from ..backend.ingest.folder_watch import FolderWatcher
from ..backend.ingest.launcher_socket import LauncherReceiver
from ..backend.providers.base import ProviderError
from ..backend.providers.fab_meta import FILTER_FORMAT_CODES, QUIXEL_NAMES, QUIXEL_SELLER_IDS, is_quixel
from ..backend.providers.registry import ProviderRegistry
from ..config import save_settings
from ..protocol import clear_endpoint, ensure_token, write_endpoint
from . import card_factory as cf
from . import states
from . import icons, theme
from .bottom_panel import BottomPanel
from .browser_view import BrowserView
from . import view_filter
from .cards import COMPACT, GRID, LIST, Card, ThumbnailLoader
from .context import AppContext
from .dialogs import DiagnosticsDialog, SettingsDialog
from .info_panel import InfoPanel, fmt_size
from .batch_dialog import BatchDialog
from .options_dialog import ImportOptionsDialog, merged
from ..backend.batch import BatchTracker, pick_resolution
from .sidebar import Sidebar
from .topbar import TopBar
from .workers import AsyncCalls, IngestJob, IngestWorker

log = logging.getLogger(__name__)
SCENE_UNITS = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}      # scene unit -> metres per unit

PAGE = 48
FAB_LISTING_TYPES = {"model": "3d-model", "surface": "material", "decal": "decal"}
LOCAL_VIEWS = {"library", "downloaded", "progress", "missing", "updates", "favourites", "collection", "fablib", "recent_downloaded",
               "recent_imported"}
RECENT_LIMIT = 50
CATALOGUE_SORTS = [("Most relevant", "popular"), ("Recently added", "newest"), ("Alphabetical", "name"),
                   ("Downloaded first", "downloaded"), ("3D models first", "kind:model"), ("Materials first", "kind:surface")]
LOCAL_SORTS = [("Recently added", "newest"), ("Name A–Z", "name"), ("Largest", "size")]
# Sidebar categories that are not asset types are mapped onto each provider's real vocabulary.
CATEGORY_SEARCH = {"plant": {"polyhaven": {"category": "nature"}, "fab": {"query": "vegetation"}},
                   "industrial": {"polyhaven": {"category": "industrial"}, "fab": {"query": "industrial"}},
                   "architecture": {"polyhaven": {"category": "architect"}, "fab": {"query": "architecture"}}}
KEYWORDS = {"plant": ("plant", "vegetation", "nature", "tree", "grass"), "industrial": ("industrial", "factory", "machinery"),
            "architecture": ("architect", "building", "brick", "facade")}
EMPTY = {
    "library": "Your library is empty.\nDownload assets from Poly Haven, or use Add folder / Add zip, or export from the Fab Launcher.",
    "downloaded": "Nothing downloaded yet.", "progress": "No downloads or imports are in progress.",
    "missing": "No assets have missing files.", "updates": "No updates: every downloaded asset already has its largest size.",
    "favourites": "No favourites yet. Click the heart on a card.", "collection": "This collection is empty.",
    "recent_downloaded": "Nothing downloaded yet.", "recent_imported": "Nothing has been imported into Houdini yet.",
}


class _ErrorToSignal(logging.Handler):
    """Forwards ERROR records (from any thread) to the GUI as a signal, for the status bar's "last error"."""

    def __init__(self, signal):
        super().__init__(level=logging.ERROR)
        self._signal = signal

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._signal.emit(record.getMessage().splitlines()[0] if record.getMessage() else record.name)
        except RuntimeError:                              # the window is gone
            pass


class _LauncherBridge(QObject):
    received = Signal(list)


class _Qt(QObject):
    """Marshals worker-thread callbacks onto the GUI thread."""
    sessions = Signal(list)
    job = Signal(object)
    download = Signal(object)
    registered = Signal(object, object)
    dl_error = Signal(str, str)
    raise_window = Signal()
    browser = Signal(dict)
    scene = Signal(str, dict, dict)
    validated = Signal(dict)
    error = Signal(str)


def _live(fn):
    """Slots fed by worker threads can fire after the window closed (and the database with it): ignore them then."""
    def wrapper(self, *a, **k):
        if getattr(self, "_closed", False):
            return None
        return fn(self, *a, **k)
    wrapper.__name__ = fn.__name__
    return wrapper


def _snapshot(j: Job) -> Job:
    return Job(j.id, j.session_id, j.asset_id, j.label, j.state, j.message, list(j.nodes), j.usd, j.gallery,
               dict(j.diagnostics))


def run_dialog(dlg, keep=None):
    """exec() a dialog parented to the window and then destroy it. Without this every Settings/Account/message box ever opened stays
    alive (hidden) as a child of the main window: measured at ~7 MB and ~120 widgets per Settings opening."""
    r = dlg.exec()
    if keep and r:
        keep()
    dlg.deleteLater()
    return r


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, start_services: bool = True, fab_client=None, registry: ProviderRegistry | None = None,
                 manager: DownloadManager | None = None):
        super().__init__()
        self.ctx = ctx
        s = ctx.settings
        self.setWindowTitle("FabBridge")
        self.resize(1560, 940)
        self.setMinimumSize(1080, 640)
        self.workers: list[IngestWorker] = []
        self.calls = AsyncCalls(self)
        self.view: dict = {"view": "discover"}
        self.query = ""
        self.provider_filter: str | None = None
        self.format_filter: str | None = None
        self.cat_filter: str | None = None
        self.sort = "popular"
        self._gen = 0
        self._cat = {"offsets": {}, "done": set(), "loading": False}
        self._task_cards: dict[str, str] = {}
        self._in_houdini: set[int] = set()
        self._job_meta: dict[str, tuple[int, str, dict]] = {}
        self._pending_fab: tuple[str, str, str] | None = None
        self._online: bool | None = None
        self._service_text: dict[str, str] = {}
        self.houdini: HoudiniBridgeServer | None = None
        self.receiver: LauncherReceiver | None = None
        self.watcher: FolderWatcher | None = None
        self.import_log = ImportLog(Path(s.config_dir) / "imports.jsonl")
        self._favs: set[str] = ctx.db.flagged("favourite")
        self._owned: set[str] = ctx.db.flagged("owned")

        # ---- services
        self.fab_client = fab_client or FabClient()
        self.registry = registry or ProviderRegistry.default(s.cache_dir, fab_client=self.fab_client)
        self._qt = _Qt()
        self._qt.download.connect(self._on_download)
        self._qt.registered.connect(self._on_registered)
        self._qt.dl_error.connect(self._on_registration_error)
        self._qt.raise_window.connect(self.bring_to_front)
        self._qt.browser.connect(self._on_browser_msg)
        self.integration = bi.Integration(browser=s.browser if s.browser in bi.BROWSERS else "chrome",
                                          store=Path(s.config_dir) / "browser_link.json")
        self.integration.load()
        self.browser_dl = BrowserDownloads(
            send=self._send_to_browser, register=self._browser_register,
            changed=self._browser_changed,
            run_async=lambda fn, done: self.calls.submit(fn, done, lambda msg: done((False, msg))),
            ask=self._browser_ask, start_browser=lambda: self._start_browser(self.integration.browser))
        self.browser_dl.dump = self._panel_dump
        self.fablib = FabLibrary(Path(s.config_dir) / "fab_library.json", send=self._send_to_browser, changed=self._fablib_changed)
        self.manager = manager or DownloadManager(max_concurrent=s.max_downloads, history_file=Path(s.cache_dir) / "downloads.json")
        self.manager.on_change = lambda v: self._qt.download.emit(v)
        self.acquisition = Acquisition(self.registry, self.manager, ctx.library, Path(s.cache_dir) / "staging",
                                       on_registered=lambda row, view: self._qt.registered.emit(row, view),
                                       on_error=lambda label, why: self._qt.dl_error.emit(label, why))
        self.loader = ThumbnailLoader(Path(s.cache_dir) / "thumbs")
        self.loader.ready.connect(self._thumb_ready)

        # ---- layout
        root = QWidget(objectName="root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        outer.addWidget(self.split, 1)
        self.sidebar = Sidebar()
        self.split.addWidget(self.sidebar)
        centre = QWidget()
        cl = QVBoxLayout(centre)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.topbar = TopBar()
        cl.addWidget(self.topbar)
        self.browser = BrowserView(self.loader, self._fetcher_for)
        cl.addWidget(self.browser, 1)
        self.split.addWidget(centre)
        self.info = InfoPanel()
        self.split.addWidget(self.info)
        self.info.hide()                                  # like Quixel Bridge: the panel opens when something is selected
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([232, 1000, 380])
        self.bottom = BottomPanel()
        outer.addWidget(self.bottom)
        self.activity = self.bottom.activity
        self._build_status_bar()

        # ---- wiring
        self.sidebar.navigated.connect(self._navigate)
        self.sidebar.new_collection_requested.connect(self._new_collection_prompt)
        self.sidebar.rescan_requested.connect(self._rescan_library)
        self.sidebar.collection_menu.connect(self._collection_menu)
        self.topbar.search_changed.connect(self._search_changed)
        self.topbar.filter_changed.connect(self._apply_view_filter)
        self.topbar.provider_changed.connect(self._provider_changed)
        self.topbar.category_changed.connect(self._category_changed)
        self.topbar.format_changed.connect(self._format_changed)
        self.topbar.sort_changed.connect(self._sort_changed)
        self.topbar.mode_changed.connect(self._mode_changed)
        self.topbar.size_changed.connect(self.browser.set_target_width)
        self.topbar.size_changed.connect(self._thumb_size_changed)
        self.sidebar.groups_changed.connect(self._nav_folded)
        self.topbar.refresh_clicked.connect(self._refresh_clicked)
        self.topbar.settings_clicked.connect(lambda: self._open_settings())
        self.browser.selection_changed.connect(self._selection_changed)
        self.browser.activated.connect(self._activated)
        self.browser.heart_clicked.connect(self.toggle_favourite)
        self.browser.context_requested.connect(self._card_menu)
        self.browser.load_more.connect(self._load_more)
        self.browser.retry_clicked.connect(self.refresh)
        self.bottom.downloads.action.connect(self._download_action)
        self.bottom.activity.changed.connect(self._update_status)
        self.info.download_requested.connect(self._download)
        self.info.open_source_requested.connect(self._open_source)
        self.info.favourite_toggled.connect(self.toggle_favourite)
        self.info.import_requested.connect(self._import_to_houdini)
        self.info.advanced_requested.connect(self._open_options)
        self.info.delete_requested.connect(self.delete_asset)
        self.info.link_requested.connect(self._link_by_url_prompt)
        self.info.tags_changed.connect(self._save_tags)
        self.info.collection_requested.connect(self._add_to_collection)
        self.info.reveal_requested.connect(self._reveal_asset)
        self.info.mark_owned_requested.connect(self._mark_owned)
        self.info.publisher_requested.connect(self._publisher_filter)
        self.info.browser_download_requested.connect(self._browser_download)
        self.info.browser_option_selected.connect(self._browser_option_selected)
        self.info.browser_manual_requested.connect(self._browser_manual)
        self.info.browser_cancel_requested.connect(lambda key: [self.browser_dl.cancel(r.id) for r in list(self.browser_dl.requests.values()) if r.active])
        self.info.apply_defaults(merged(s.import_defaults))
        self.info.auto_import.setChecked(s.auto_import_after_download)
        self.info.auto_import_toggled.connect(self._auto_import_toggled)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: (self.topbar.search.setFocus(), self.topbar.search.selectAll()))
        QShortcut(QKeySequence("F5"), self, activated=self.refresh)
        # Enter (import / open) is the grid's own; these act on the current card and stay out of the way while typing
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self._shortcut_download)
        QShortcut(QKeySequence("F"), self, activated=lambda: self._shortcut_card(self.toggle_favourite))
        QShortcut(QKeySequence("Delete"), self, activated=lambda: self._shortcut_card(
            lambda c: c.local_id and self.delete_asset(c.local_id)))

        # ---- initial state
        self.topbar.slider.setValue(s.thumb_size)
        self.sidebar.set_collapsed_groups(s.nav_collapsed)
        self.browser.set_target_width(s.thumb_size)
        self.topbar.set_mode(s.view_mode)
        self.browser.set_mode(s.view_mode if s.view_mode in (GRID, COMPACT, LIST) else GRID)
        self.topbar.set_sort_options(CATALOGUE_SORTS)
        self.sidebar.select(self.view)
        self._status_timer = QTimer(self, interval=1000)
        self._status_timer.timeout.connect(self._update_status)
        self._status_timer.start()
        if start_services:
            self.start_services()
            self._startup_recovery()
            QTimer.singleShot(4000, self._update_startup)
        self.reload_collections()
        self.refresh()
        self._update_status()

    def bring_to_front(self) -> None:
        """Called when the Houdini shelf tool asks for the window (and by a second launch)."""
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.WinDLL("user32").SetForegroundWindow(int(self.winId()))
            except Exception:
                pass

    # ================================================================== status bar
    def _build_status_bar(self) -> None:
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        self.sb = {k: QLabel("") for k in ("conn", "dl", "lib", "houdini")}
        for k, w in self.sb.items():
            w.setTextFormat(Qt.RichText)
            sb.addWidget(w)
            if k != "houdini":
                sep = QLabel("│")
                sep.setStyleSheet(f"color:{theme.BORDER_STRONG};")
                sb.addWidget(sep)
        self.diag_btn = QPushButton("Diagnostics", objectName="flat")
        self.diag_btn.setIcon(icons.icon("log"))
        self.diag_btn.clicked.connect(self.show_diagnostics)
        self.sb_activity = QPushButton("Activity", objectName="flat")
        self.sb_activity.clicked.connect(lambda: self.bottom.show_tab(1, expand=True))
        self.sb_error = QPushButton("", objectName="flat")             # the last logged error; click opens the log
        self.sb_error.setVisible(False)
        self.sb_error.clicked.connect(self.show_diagnostics)
        self._qt.error.connect(self._show_last_error)
        self._err_handler = _ErrorToSignal(self._qt.error)
        logging.getLogger("fabbridge").addHandler(self._err_handler)
        logging.getLogger("fabbridge_houdini").addHandler(self._err_handler)
        sb.addPermanentWidget(self.sb_error)
        sb.addPermanentWidget(self.sb_activity)
        sb.addPermanentWidget(self.diag_btn)

    def _show_last_error(self, text: str) -> None:
        short = text if len(text) <= 70 else text[:67] + "…"
        self.sb_error.setText(f"⚠ {short}")
        self.sb_error.setToolTip(f"{text}\n\nClick to open Diagnostics and the log.")
        self.sb_error.setVisible(True)

    @staticmethod
    def _dot(color: str) -> str:
        return f"<span style='color:{color}'>●</span>&nbsp;"

    @_live
    def _update_status(self) -> None:
        self.browser_dl.tick()
        on = self._online
        ph = "Poly Haven"
        self.sb["conn"].setText(self._dot(theme.MUTED if on is None else (theme.OK if on else theme.BAD))
                                + (f"{ph}: checking…" if on is None else (f"{ph}: online" if on else f"{ph}: offline (cached)")))
        self.sb["dl"].setText(self._dot(theme.ACCENT if self.bottom.downloads.counts()["active"] else theme.MUTED)
                              + self.bottom.downloads.summary())
        if not hasattr(self, "_lib_text") or getattr(self, "_lib_dirty", True):
            n = len(self.ctx.db.search_assets())
            self._lib_text = f"Library: {n} asset{'s' if n != 1 else ''} · {fmt_size(self.ctx.db.storage_usage())}"
            self._lib_dirty = False
            self._update_sidebar_counts()
        self.sb["lib"].setText(self._lib_text)
        if self.houdini:
            ss = self.houdini.sessions()
            n = len(ss)
            label = (ss[0]["name"] if n == 1 else f"{n} sessions connected") if n else "waiting for Houdini"
            self.sb["houdini"].setText(self._dot(theme.OK if n else theme.MUTED) + f"Houdini: {label}")
            self.sb["houdini"].setToolTip(f"Bridge on 127.0.0.1:{self.houdini.port}" + "".join(
                f"\n{x['name']} (pid {x['pid']}) {x['hip']}" for x in ss))
        else:
            self.sb["houdini"].setText(self._dot(theme.BAD if self._service_text.get("houdini") else theme.MUTED) + "Houdini: bridge off")
        c = self.bottom.activity.counts()
        self.sb_activity.setText("Activity" + (f" ({c['running'] + c['queued']})" if c["running"] + c["queued"] else "")
                                 + (" ⚠" if c["failed"] else ""))
        self.bottom.refresh_summary()

    def show_diagnostics(self) -> None:
        run_dialog(DiagnosticsDialog(self._diagnostics, str(Path(self.ctx.settings.config_dir) / "fabbridge.log"), self,
                                     extra=lambda: "--- recent imports ---\n" + self.import_log.text()))

    def _diagnostics(self) -> dict:
        s = self.ctx.settings
        try:
            import PySide6
            qt = PySide6.__version__
        except Exception:
            qt = "?"
        d = {"FabBridge": "0.1", "Python": sys.version.split()[0], "PySide6": qt, "Platform": platform.platform(),
             "Library": s.library_dir, "Database": str(s.db_path), "Cache": s.cache_dir, "Watch folder": s.watch_dir,
             "Launcher port": f"{s.launcher_port} ({'listening' if self.receiver else 'not listening'})",
             "Houdini port": (str(self.houdini.port) + " (listening)") if self.houdini else f"{s.houdini_port} (not listening)",
             "Houdini sessions": ", ".join(x["name"] for x in self.houdini.sessions()) if self.houdini and self.houdini.sessions() else "none",
             "Providers": ", ".join(f"{p.name} ({'download' if p.can_download else 'hand-off'})" for p in self.registry.all()),
             "Poly Haven reachable": {None: "not checked", True: "yes", False: "no (using cache)"}[self._online],
             "Downloads": self.bottom.downloads.summary()}
        d.update({k: v for k, v in self._service_text.items() if v})
        return d

    # ================================================================== services
    def _update_startup(self) -> None:
        """The window is up: a freshly installed version is confirmed (else it would be rolled back), then one update check."""
        from .update_page import manager_for
        try:
            mgr = manager_for(self.ctx.settings)
            mgr.confirm_started()
        except OSError as exc:
            log.warning("Update bookkeeping failed: %s", exc)
            return
        if not (self.ctx.settings.update_check_on_startup and self.ctx.settings.update_source):
            return
        self.calls.submit(lambda: mgr.check(), self._update_checked, lambda m: log.warning("Update check failed: %s", m))

    @_live
    def _update_checked(self, info) -> None:
        log.info("Update check: %s %s", info.state, info.message)
        if info.available:
            self.statusBar().showMessage(f"FabBridge {info.release.version} is available (Settings > Updates & Sync)"
                                         + (" - this version is no longer supported." if info.mandatory else "."), 20000)

    def restart_after_update(self) -> None:
        from ..backend import updates
        if QMessageBox.question(self, "Restart FabBridge", "Restart FabBridge now to finish the update?") == QMessageBox.Yes:
            updates.restart_detached(Path(__file__).resolve().parents[3])
            QApplication.quit()

    def _startup_recovery(self) -> None:
        try:
            rep = self.ctx.library.recover(self.ctx.settings.temp_dir)
            missing = self.ctx.library.check_missing()
        except OSError as exc:
            log.error("Startup recovery failed: %s", exc)
            return
        notes = []
        if rep["incomplete"]:
            notes.append(f"{len(rep['incomplete'])} unfinished import(s) set aside in Library/.incomplete")
        if missing:
            notes.append(f"{len(missing)} asset(s) have missing files")
        if notes:
            log.warning("Startup recovery: %s", "; ".join(notes))
            QTimer.singleShot(0, lambda: self.statusBar().showMessage("Recovery: " + "; ".join(notes), 15000))

    def start_services(self) -> None:
        s = self.ctx.settings
        if Path(s.watch_dir).is_dir():
            self.watcher = FolderWatcher(s.watch_dir)
            self._watch_timer = QTimer(self, interval=2000)
            self._watch_timer.timeout.connect(self._poll_watcher)
            self._watch_timer.start()
        else:
            self._service_text["Download folder"] = f"not found: {s.watch_dir}"
        self._bridge = _LauncherBridge()
        self._bridge.received.connect(self._launcher_assets)
        self.receiver = LauncherReceiver(s.launcher_port, s.captures_dir, lambda assets, payload: self._bridge.received.emit(assets))
        try:
            self.receiver.start()
        except OSError as exc:
            self.receiver = None
            self._service_text["Launcher port"] = f"{s.launcher_port} unavailable ({exc.strerror or exc})"
            log.error("Could not open launcher port %s: %s", s.launcher_port, exc)
        self.start_houdini_bridge()

    def start_houdini_bridge(self) -> None:
        s = self.ctx.settings
        if not getattr(self, "_houdini_wired", False):
            self._qt.sessions.connect(self._houdini_sessions)
            self._qt.job.connect(self._houdini_job)
            self._qt.scene.connect(self._scene_state)
            self._qt.validated.connect(self._validate_result)
            self._houdini_wired = True
        try:
            self.houdini = HoudiniBridgeServer(
                s.houdini_port, ensure_token(s.config_dir),
                on_sessions=lambda ss: self._qt.sessions.emit(ss), on_job=lambda j: self._qt.job.emit(_snapshot(j)),
                on_raise=lambda: self._qt.raise_window.emit(), on_browser=lambda m: self._qt.browser.emit(m),
                on_scene=lambda sid, before, after: self._qt.scene.emit(sid, dict(before), dict(after)),
                on_validate=lambda m: self._qt.validated.emit(dict(m)))
            # The preferred port may be taken (another program, a second FabBridge): fall back to the next ones and
            # publish whichever we got in bridge.json, which is where the Houdini side looks.
            self.houdini.port = self.houdini.start_on_any_port(s.houdini_port)
            write_endpoint(self.houdini.port, s.config_dir)
            if self.houdini.port != s.houdini_port:
                log.warning("Houdini bridge is on port %s (preferred %s was busy)", self.houdini.port, s.houdini_port)
        except OSError as exc:
            self.houdini = None
            self._service_text["houdini"] = f"no free port ({exc.strerror or exc})"
            log.error("Could not open the Houdini bridge: %s", exc)

    def closeEvent(self, e):
        self._closed = True
        for name in ("fabbridge", "fabbridge_houdini"):
            logging.getLogger(name).removeHandler(self._err_handler)
        self._status_timer.stop()
        try:
            self.manager.shutdown(wait=False)
        except Exception:
            log.exception("download manager shutdown")
        if self.houdini:
            self.houdini.stop()
            clear_endpoint(self.ctx.settings.config_dir)
        if self.receiver:
            self.receiver.stop()
        self.loader.pool.waitForDone(1500)
        self.calls.wait(1500)
        for w in self.workers:
            w.wait(3000)
        super().closeEvent(e)

    # ================================================================== navigation and filters
    def _navigate(self, flt: dict) -> None:
        self.view = flt
        kind = flt.get("view")
        if kind == "category":
            self.cat_filter = flt["category"]
            self.topbar.set_category(self.cat_filter)
        elif kind == "provider":
            self.provider_filter = flt.get("provider")
            self.topbar.set_provider(self.provider_filter)
        if kind == "fablib" and self.fablib.stale and self.fablib.state != "syncing":
            self.fablib.sync()                                   # first visit (or a day old): read the owned list from Fab
        if kind == "featured":
            self.sort = "popular"
        elif kind == "recent":
            self.sort = "newest"
        self._sync_sort_box()
        self.refresh()

    def _sync_sort_box(self) -> None:
        local = self.view.get("view") in LOCAL_VIEWS
        self.topbar.set_sort_options(LOCAL_SORTS if local else CATALOGUE_SORTS)
        valid = {v for _, v in (LOCAL_SORTS if local else CATALOGUE_SORTS)}
        if self.sort not in valid:
            self.sort = "newest" if local else "popular"
        i = self.topbar.sort.findData(self.sort)
        self.topbar.sort.blockSignals(True)
        self.topbar.sort.setCurrentIndex(max(0, i))
        self.topbar.sort.blockSignals(False)

    def _apply_view_filter(self) -> None:
        """Show / Resolution combos: hide cards that do not match (nothing is reloaded; the loaded cards are kept)."""
        pred = view_filter.make_predicate(self.topbar.show.currentData() or "", self.topbar.resolution.currentData() or "",
                                          in_scene=lambda c: c.status == "imported" or (c.local_id in self._in_houdini))
        self.browser.model.set_predicate(pred)

    def _search_changed(self, text: str) -> None:
        self.query = text
        self.refresh()

    def _provider_changed(self, pid) -> None:
        self.provider_filter = pid
        self.refresh()

    def _auto_import_toggled(self, on: bool) -> None:
        self.ctx.settings.auto_import_after_download = on
        self._save_settings_quietly()

    def _format_changed(self, key) -> None:
        self.format_filter = key
        self.refresh()

    def _publisher_filter(self, card: Card) -> None:
        pa = card.provider_asset
        sid = (pa.extra.get("seller_id") if pa else "") or ""
        if sid:
            self.provider_filter = f"fab:seller:{sid}"
            self.topbar.set_publisher(sid, pa.author or "publisher")
            self.refresh()

    def _category_changed(self, key) -> None:
        self.cat_filter = key
        self.refresh()

    def _sort_changed(self, key: str) -> None:
        self.sort = key
        self.refresh()

    def _thumb_size_changed(self, px: int) -> None:
        self.ctx.settings.thumb_size = int(px)                 # remembered; written once the slider stops moving
        if not hasattr(self, "_thumb_save"):
            self._thumb_save = QTimer(self, singleShot=True, interval=600)
            self._thumb_save.timeout.connect(self._save_settings_quietly)
        self._thumb_save.start()

    def _nav_folded(self) -> None:
        self.ctx.settings.nav_collapsed = self.sidebar.collapsed_groups()
        self._save_settings_quietly()

    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_chrome_done", False):
            self._chrome_done = True
            from .winstyle import style_title_bar
            style_title_bar(self)                               # dark caption instead of the Windows accent colour

    def _mode_changed(self, mode: str) -> None:
        self.browser.set_mode(mode)
        self.ctx.settings.view_mode = mode
        self._save_settings_quietly()

    def _refresh_clicked(self) -> None:
        if self.view.get("view") == "fablib":
            self.fablib.sync()
            return
        for p in self.registry.all():
            clear = getattr(p, "clear_cache", None)
            if clear:
                clear()
        self.refresh()

    def _save_settings_quietly(self) -> None:
        try:
            save_settings(self.ctx.settings)
        except OSError as exc:
            log.warning("Could not save settings: %s", exc)

    # ================================================================== listing
    def is_local_view(self) -> bool:
        return self.view.get("view") in LOCAL_VIEWS

    def refresh(self, keep_scroll: bool = False) -> None:
        """Re-run the current view. ``keep_scroll`` is for data changes (a favourite, a finished download): the grid
        stays where it was. Changing the search or a filter starts from the top."""
        self._gen += 1
        scroll = self.browser.view.verticalScrollBar().value()
        keep = self.browser.current_card()
        self.browser.set_banner(None)
        self.browser.set_footer("")
        if self.is_local_view():
            self._show_local()
        else:
            self._cat = {"offsets": {}, "done": set(), "loading": False}
            self.browser.model.set_cards([])
            self.browser.set_empty_message("Loading…")
            self._load_more()
        if keep:
            self.browser.select_key(keep.key)
        if keep_scroll and self.is_local_view():
            self.browser.view.verticalScrollBar().setValue(scroll)

    # ---- local (library) views
    def _terms(self) -> list[str]:
        return [t for t in self.query.lower().split() if t]

    def _asset_score(self, a: dict, terms: list[str]) -> float:
        """Fuzzy relevance over name, tags, category, publisher, description and id (0 = does not match)."""
        if not terms:
            return 1.0
        pm = (a.get("meta") or {}).get("provider_meta") or {}
        return search.score(" ".join(terms), {"name": a["name"], "publisher": a.get("publisher") or "",
                                              "description": pm.get("description") or "", "category": pm.get("category") or "",
                                              "tags": " ".join(self.ctx.db.get_tags(a["id"])),
                                              "id": f"{a.get('uid') or ''} {a['id']}"})

    def _asset_matches(self, a: dict, terms: list[str]) -> bool:
        return self._asset_score(a, terms) > 0

    def _category_matches(self, a: dict) -> bool:
        key = self.cat_filter
        if not key:
            return True
        typ = cf.CATEGORY_TYPES.get(key)
        if typ and key not in KEYWORDS:
            return a.get("asset_type") == typ
        pm = (a.get("meta") or {}).get("provider_meta") or {}
        hay = " ".join([pm.get("category") or "", a.get("asset_type") or "", " ".join(self.ctx.db.get_tags(a["id"]))]).lower()
        return any(k in hay for k in KEYWORDS.get(key, (key,)))

    def local_assets(self) -> list[dict]:
        kind, db = self.view.get("view"), self.ctx.db
        coll = self.view.get("collection") if kind == "collection" else None
        pid, _scope = self._scope()
        assets = db.search_assets("", None, "missing" if kind == "missing" else None, coll, provider=pid)
        assets = [a for a in assets if self._scope_matches(a)]
        if kind == "downloaded":
            assets = [a for a in assets if a["state"] != "missing"]
        elif kind == "progress":
            assets = [a for a in assets if a["import_status"] == "importing"]
        elif kind == "recent_downloaded":
            assets = [a for a in assets if a["state"] != "missing"]
        elif kind == "recent_imported":
            assets = [a for a in assets if a.get("imported_at")]
        elif kind == "updates":
            assets = [a for a in assets if cf.update_available(a)]
        elif kind == "favourites":
            assets = [a for a in assets if cf.key_of_asset(a) in self._favs]
        terms = self._terms()
        scored = [(self._asset_score(a, terms), a) for a in assets if self._category_matches(a)]
        assets = [a for sc, a in scored if sc > 0]
        if terms and self.sort not in ("name", "size"):               # typed a search: best matches first
            rank = {a["id"]: sc for sc, a in scored}
            assets.sort(key=lambda a: -rank[a["id"]])
        if kind in ("recent_downloaded", "recent_imported"):         # newest first, and only the latest few
            col = "added_at" if kind == "recent_downloaded" else "imported_at"
            assets.sort(key=lambda a: -(a.get(col) or 0))
            return assets[:RECENT_LIMIT]
        if self.sort == "name":
            assets.sort(key=lambda a: a["name"].lower())
        elif self.sort == "size":
            assets.sort(key=lambda a: -(a["size_bytes"] or 0))
        return assets

    def _fablib_changed(self) -> None:
        if self.view.get("view") != "fablib":
            return
        if self.fablib.state == "syncing":
            self.browser.set_footer(self.fablib.message)
            if not self.browser.model.rowCount():
                self.browser.set_empty_message(self.fablib.message)
        else:
            self.refresh(keep_scroll=True)

    def _show_fablib(self) -> None:
        lib = self.fablib
        terms = self._terms()
        pf = self.provider_filter
        cards = []
        for pa in lib.assets():
            if terms and not all(t in f"{pa.name} {pa.author} {' '.join(pa.formats)}".lower() for t in terms):
                continue
            if self.cat_filter:
                typ = cf.CATEGORY_TYPES.get(self.cat_filter)
                if typ and self.cat_filter not in KEYWORDS and pa.asset_type != typ:
                    continue
                if self.cat_filter in KEYWORDS and not any(k in f"{pa.name} {pa.author}".lower() for k in KEYWORDS[self.cat_filter]):
                    continue
            if pf == "fab:quixel" and not pa.extra.get("quixel"):
                continue
            if pf == "fab:other" and pa.extra.get("quixel"):
                continue
            if pf and pf.startswith("fab:seller:") and pa.extra.get("seller_id") != pf.split(":", 2)[2]:
                continue
            if pf == "polyhaven":
                continue
            cards.append(pa)
        if self.sort == "name":
            cards.sort(key=lambda p: p.name.lower())
        downloaded = self.ctx.db.provider_ids("fab")
        out = [cf.card_from_provider(p, self.ctx.db.get_asset_by_provider("fab", p.provider_id) if p.provider_id in downloaded else None,
                                     self._favs, downloading=self._card_downloading(p.uid)) for p in cards]
        self.browser.model.set_cards(out)
        if lib.state == "syncing":
            msg = lib.message
        elif lib.state == "failed" and not lib.items:
            msg = lib.message
        elif not lib.items:
            msg = "Your Fab library is empty (or not read yet). Press refresh to read it from Fab."
        else:
            msg = "No assets match your search or filters."
        self.browser.set_empty_message("" if out else msg)
        self.browser.set_banner(lib.message if lib.state == "failed" and lib.items else None, retry=False)
        when = time.strftime("%d %b %H:%M", time.localtime(lib.synced_at)) if lib.synced_at else "never"
        self.browser.set_footer(lib.message if lib.state == "syncing" else f"{len(out)} of {len(lib.items)} owned Fab assets · synced {when} · refresh to re-read")

    def _show_local(self) -> None:
        kind = self.view.get("view")
        if kind == "fablib":
            self._show_fablib()
            return
        cards = [cf.card_from_asset(a, self._favs) for a in self.local_assets()]
        if kind in ("progress",):                                 # downloads that have not reached the library yet
            for tid, key in self._task_cards.items():
                v = self.bottom.downloads.views.get(tid)
                if v and v.state not in (DONE, FAILED, CANCELLED) and not any(c.key == key for c in cards):
                    prov, _, pid = key.partition(":")
                    pa = self._card_for_key(key)
                    if pa:
                        cards.append(pa)
        if kind == "favourites":
            have = {c.key for c in cards}
            missing = [k for k in sorted(self._favs) if k not in have and k.split(":")[0] in self.registry.ids()]
            if missing and not self.query:
                self._load_favourite_stubs(missing)
        self.browser.model.set_cards(cards)
        self.browser.set_empty_message("" if cards else (EMPTY.get(kind, "Nothing to show.") if not (self.query or self.cat_filter or self.provider_filter)
                                                         else "No assets match your search or filters."))
        self.browser.set_footer(f"{len(cards)} asset{'s' if len(cards) != 1 else ''}")
        self._lib_dirty = True

    def _card_for_key(self, key: str) -> Card | None:
        row = self.browser.model.row_of(key)
        return self.browser.model.card_at(row) if row is not None else None

    def _load_favourite_stubs(self, keys: list[str]) -> None:
        gen = self._gen

        def work():
            out = []
            for k in keys[:60]:
                prov, _, pid = k.partition(":")
                try:
                    out.append(self.registry.get(prov).details(pid))
                except ProviderError:
                    continue
            return out
        self.calls.submit(work, lambda pas: gen == self._gen and self.browser.model.append_cards(
            [cf.card_from_provider(p, self.ctx.db.get_asset_by_provider(p.provider, p.provider_id), self._favs) for p in pas]))

    # ---- catalogue views
    def _scope(self):
        """The provider filter split into (provider id | None, Fab scope). Values: polyhaven, fab, fab:quixel,
        fab:other, fab:seller:<sellerId>."""
        pf = self.provider_filter
        if not pf:
            return None, None
        if pf == "fab:quixel":
            return "fab", "quixel"
        if pf == "fab:other":
            return "fab", "other"
        if pf.startswith("fab:seller:"):
            return "fab", ("seller", pf.split(":", 2)[2])
        return pf, None

    @staticmethod
    def _asset_seller(a: dict) -> tuple[str, str]:
        """(seller id, seller name) of a downloaded Fab asset, from its stored listing record."""
        lst = ((a.get("meta") or {}).get("listing")) or {}
        return str(lst.get("seller_id") or ""), str(lst.get("seller") or a.get("publisher") or "")

    def _scope_matches(self, a: dict) -> bool:
        """Does a downloaded asset belong to the Fab scope chosen in the sidebar (Quixel, other publishers, one seller)?
        The filter value ('fab:quixel') is NOT a provider name: it must never be handed to the database as one."""
        _pid, scope = self._scope()
        if scope is None:
            return True
        sid, name = self._asset_seller(a)
        quixel = sid in QUIXEL_SELLER_IDS or name.strip().lower() in QUIXEL_NAMES
        if scope == "quixel":
            return quixel
        if scope == "other":
            return not quixel
        if isinstance(scope, tuple) and scope[0] == "seller":
            return sid == scope[1]
        return True

    def _providers_to_query(self) -> list[str]:
        if parse_listing_ref(self.query):                         # a pasted fab.com link: look that listing up
            return ["fab"] if "fab" in self.registry.ids() else []
        prov, _ = self._scope()
        if prov:
            return [prov] if prov in self.registry.ids() else []
        ids = []
        for p in self.registry.all():
            if p.id == "fab" and not self.query:                  # Fab's public search is unofficial: only on request
                continue
            ids.append(p.id)
        return ids

    def _load_more(self) -> None:
        if self.is_local_view() or self._cat["loading"]:
            return
        pids = [p for p in self._providers_to_query() if p not in self._cat["done"]]
        if not pids:
            self._finish_catalogue()
            return
        self._cat["loading"] = True
        gen = self._gen
        query, typ, cat, sort = self.query, cf.CATEGORY_TYPES.get(self.cat_filter), self.cat_filter, self.sort
        offsets = dict(self._cat["offsets"])
        ref = parse_listing_ref(query)
        _, scope = self._scope()
        fmt = self.format_filter
        psort = "popular" if sort == "downloaded" or sort.startswith("kind:") else sort

        def work():
            out = {}
            for pid in pids:
                p = self.registry.get(pid)
                if ref:
                    try:
                        out[pid] = ([p.details(ref)], 1, "", False, "", 1)
                    except ProviderError as exc:
                        out[pid] = ([], 0, "", False, str(exc), 0)
                    continue
                q, c, t = query, None, typ
                if cat in CATEGORY_SEARCH:
                    spec = CATEGORY_SEARCH[cat].get(pid, {})
                    c = spec.get("category")
                    if spec.get("query") and not q:
                        q = spec["query"]
                    t = None
                kw = {}
                if getattr(p, "supports_filters", False):               # Fab: server-side filters, verified against the live API
                    f = {}
                    if scope == "quixel":
                        f["sellers"] = ",".join(QUIXEL_SELLER_IDS)          # Megascans and Megaplants are separate sellers
                    elif isinstance(scope, tuple):
                        f["sellers"] = scope[1]
                    if fmt in FILTER_FORMAT_CODES:
                        f["asset_formats"] = FILTER_FORMAT_CODES[fmt]
                    if fmt == "textures":
                        f["listing_types"] = "material"
                    elif t in FAB_LISTING_TYPES:
                        f["listing_types"] = FAB_LISTING_TYPES[t]
                    t = None
                    kw["filters"] = f
                else:                                                   # Poly Haven: the format filter picks the asset type
                    t = {"textures": "surface", "hdri": "hdri", "fbx": "model", "usd": "model", "gltf": "model"}.get(fmt, t)
                if t and t not in p.asset_types:
                    out[pid] = ([], 0, "", False, "", 0)
                    continue
                try:
                    r = p.search(q, t, c, psort, PAGE, offsets.get(pid, 0), **kw)
                    out[pid] = (r.assets, r.total, r.note, r.stale, "", len(r.assets))
                except ProviderError as exc:
                    out[pid] = ([], 0, "", False, str(exc), 0)
                except Exception as exc:                  # one broken provider must not blank the others
                    log.exception("Provider %s search failed", pid)
                    out[pid] = ([], 0, "", False, f"unexpected error: {exc}", 0)
            return out
        self.calls.submit(work, lambda r: self._page_loaded(gen, r), lambda m: self._page_failed(gen, m))

    @_live
    def _page_failed(self, gen: int, msg: str) -> None:
        if gen != self._gen:
            return
        self._cat["loading"] = False
        self.browser.set_banner(f"Could not load assets: {msg}", retry=True)
        self.browser.set_empty_message("")

    @_live
    def _page_loaded(self, gen: int, results: dict) -> None:
        if gen != self._gen:
            return
        self._cat["loading"] = False
        errors, stale = [], False
        lists = []
        for pid, (assets, total, note, was_stale, err, raw) in results.items():
            if err:
                errors.append(f"{self.registry.get(pid).name}: {err}")
                self._cat["done"].add(pid)
                if pid == "polyhaven":
                    self._online = False
                continue
            if pid == "polyhaven":
                self._online = not was_stale
            stale = stale or was_stale
            # Offsets follow what the provider RETURNED (raw), not what is shown after client-side filters. A short page
            # is not the end (Fab pages hold 24 whatever is asked): the end is when a page is empty or total is reached.
            self._cat["offsets"][pid] = self._cat["offsets"].get(pid, 0) + raw
            if raw == 0 or self._cat["offsets"][pid] >= total:
                self._cat["done"].add(pid)
            _, scope = self._scope()
            kept = []
            for a in assets:
                if pid == "fab" and scope == "other" and is_quixel(a):
                    continue
                if pid == "fab" and self.format_filter == "houdini" and a.extra.get("houdini") not in ("houdini", "textures"):
                    continue
                kept.append(a)
            lists.append(kept)
        # interleave providers so a page is a fair mix, not one provider after the other
        merged_assets = [x for tup in zip(*lists) for x in tup] + [x for l in lists for x in l[min(map(len, lists)):]] if lists else []
        downloaded = {p: self.ctx.db.provider_ids(p) for p in self.registry.ids()}
        cards = []
        for a in merged_assets:
            row = self.ctx.db.get_asset_by_provider(a.provider, a.provider_id) if a.provider_id in downloaded.get(a.provider, ()) else None
            cards.append(cf.card_from_provider(a, row, self._favs, downloading=a.uid in self._task_cards.values()
                                               and self._card_downloading(a.uid)))
        first = self.browser.model.rowCount() == 0
        self.browser.model.append_cards(cards)
        if self.sort == "downloaded" or self.sort.startswith("kind:"):   # stable: the chosen group first, order otherwise unchanged
            if self.sort == "downloaded":
                allc = sorted(self.browser.model.cards, key=lambda c: c.status not in ("downloaded", "imported"))
            else:
                want = self.sort.split(":", 1)[1]
                allc = sorted(self.browser.model.cards, key=lambda c: c.asset_type != want)
            if [c.key for c in allc] != [c.key for c in self.browser.model.cards]:
                self.browser.model.set_cards(allc)
        if errors and not cards and first:
            self.browser.set_banner("; ".join(errors), retry=True)
        elif errors:
            self.browser.set_banner("; ".join(errors), retry=False)
        elif stale:
            self.browser.set_banner("Poly Haven is unreachable: showing the cached catalogue.", retry=True)
        self.browser.set_empty_message("" if self.browser.model.rowCount() else self._empty_catalogue_text())
        self._finish_catalogue()
        # keep filling the viewport when the first page does not need a scrollbar
        QTimer.singleShot(50, self._fill_viewport)

    def _fill_viewport(self) -> None:
        bar = self.browser.view.verticalScrollBar()
        if bar.maximum() == 0 and not self._cat["loading"] and self.browser.model.rowCount() and self._providers_pending():
            self._load_more()

    def _providers_pending(self) -> bool:
        return any(p not in self._cat["done"] for p in self._providers_to_query())

    def _finish_catalogue(self) -> None:
        n = self.browser.model.rowCount()
        self.browser.set_footer(f"{n} asset{'s' if n != 1 else ''}" + ("" if not self._providers_pending() else " · scroll for more"))

    def _empty_catalogue_text(self) -> str:
        if self.query or self.cat_filter or self.format_filter:
            return "No assets match your search or filters."
        return "Nothing to show."

    def _card_downloading(self, uid: str) -> bool:
        for tid, key in self._task_cards.items():
            v = self.bottom.downloads.views.get(tid)
            if key == uid and v and v.state not in (DONE, FAILED, CANCELLED):
                return True
        return False

    def _load_more_guard(self) -> None:
        pass

    # ================================================================== selection and info
    def _fetcher_for(self, card: Card):
        try:
            return self.registry.get(card.provider).fetch_image if card.provider in self.registry.ids() else None
        except ProviderError:
            return None

    @_live
    def _thumb_ready(self, key: str) -> None:
        card = self.browser.current_card()
        if card and key in (card.key, card.key + "#L"):
            self.info.set_preview(self.loader.pixmap(card.key + "#L") or self.loader.pixmap(card.key))

    @_live
    def _selection_changed(self, cards: list) -> None:
        card = self.browser.current_card() or (cards[-1] if cards else None)
        if not card:
            self.info.clear()
            self.info.hide()
            return
        if not self.info.isVisible():
            self.info.show()
            self.split.setSizes([232, max(600, self.split.width() - 232 - 390), 390])
        self._render_info(card)
        pa_id = card.key.partition(":")[2]
        if card.provider in self.registry.ids() and card.provider != "local":
            prov = self.registry.get(card.provider)
            key = card.key

            def work():
                pa = card.provider_asset
                if pa is None or (pa.extra.get("owned") and not pa.extra.get("detailed")):
                    try:                                                      # owned-library cards carry only a summary: add the details
                        full = prov.details(pa_id)
                        if pa is not None:
                            full.extra["owned"] = True
                        pa = full
                    except ProviderError:
                        if pa is None:
                            raise
                variants = prov.available_variants(pa_id) if prov.can_download else []
                return pa, variants
            self.calls.submit(work, lambda r, k=key: self._details_loaded(k, *r),
                              lambda m, k=key: self.info.set_variants(k, None, f"Could not load download options: {m}"))

    @_live
    def _details_loaded(self, key: str, pa, variants) -> None:
        card = self._card_for_key(key)
        if not card or (self.browser.current_card() and self.browser.current_card().key != key):
            return
        card.provider_asset = pa
        if card.preview is None:
            card.preview = pa.preview_url
        self._render_info(card)
        self.info.set_variants(key, variants, "" if variants else "No downloadable files are listed for this asset.",
                               preferred=self.ctx.settings.default_resolution)
        if self._card_downloading(key):
            self.info.set_downloading(key, "Downloading…")

    def _asset_for(self, card: Card) -> dict | None:
        if card.local_id:
            a = self.ctx.db.get_asset(card.local_id)
            if a:
                a["collections"] = self.ctx.db.collections_of(a["id"])
                return a
        if card.provider != "local":
            a = self.ctx.db.get_asset_by_provider(card.provider, card.key.partition(":")[2])
            if a:
                a["collections"] = self.ctx.db.collections_of(a["id"])
            return a
        return None

    def _fab_state(self, card: Card, asset: dict | None) -> str:
        if card.provider != "fab" and not (asset and asset.get("fab_listing")):
            return ""
        if asset:
            if asset["id"] in self._in_houdini:
                return "In Houdini"
            if asset["import_status"] == "imported":
                return "Imported"
            return "Downloaded"
        return "Owned (your note)" if card.key in self._owned else "Discovered"

    @_live
    def _render_info(self, card: Card) -> None:
        asset = self._asset_for(card)
        prov = self.registry.get(card.provider) if card.provider in self.registry.ids() else None
        tags = self.ctx.db.get_tags(asset["id"]) if asset else None
        pm = self.loader.pixmap(card.key + "#L") or self.loader.pixmap(card.key)
        pa = card.provider_asset
        large = getattr(pa, "large_preview_url", None) if pa else None
        if large:
            self.loader.request(card.key + "#L", large, self._fetcher_for(card), 900)
        elif card.preview:
            self.loader.request(card.key, card.preview, self._fetcher_for(card))
        if asset and card.status not in states.IN_FLIGHT:
            card.status = states.from_asset(asset)
        elif not asset and card.status in states.IN_LIBRARY:
            card.status = "available"                         # it was removed from the library meanwhile
        self.info.show_card(card, asset, tags, pm, bool(prov and prov.can_download), getattr(prov, "attribution", "") if prov else "",
                            self._fab_state(card, asset))
        self.info.set_sessions(self.houdini.sessions() if self.houdini else [])
        if card.provider == "fab":                      # a render must not wipe the live state of a Chrome download
            reqs = [r for r in self.browser_dl.requests.values() if f"fab:{r.uid}" == card.key]
            if reqs:
                self.info.set_browser(card.key, max(reqs, key=lambda r: r.started))

    def _refresh_info_if_current(self, key: str) -> None:
        cur = self.browser.current_card()
        if cur and cur.key == key:
            self._render_info(cur)
            if cur.provider_asset and cur.provider in self.registry.ids() and self.registry.get(cur.provider).can_download:
                pass

    # ================================================================== card actions
    def _activated(self, card: Card) -> None:
        if card.local_id and self.houdini and self.houdini.sessions():
            sid = self.info.session_combo.currentData() or self.houdini.sessions()[0]["id"]
            ok, why = self._send_to_houdini(card.local_id, sid, self.info.import_options())
            self.statusBar().showMessage(f"Sending “{card.title}” to Houdini…" if ok else f"Cannot import: {why}", 6000)
        else:
            self._selection_changed([card])

    def _typing(self) -> bool:
        from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLineEdit, QPlainTextEdit, QTextEdit
        return isinstance(QApplication.focusWidget(), (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox))

    def _shortcut_card(self, fn) -> None:
        card = self.browser.current_card()
        if card is not None and not self._typing():
            fn(card)

    def _shortcut_download(self) -> None:
        """Ctrl+D: press the Download button of the current asset (so the chosen quality / format applies)."""
        card = self.browser.current_card()
        if card is None:
            return
        btn = self.info.download_btn
        if btn.isEnabled() and btn.isVisible():
            btn.click()
        else:
            self.statusBar().showMessage("Nothing to download for this asset (already downloaded, or choose a format first)", 4000)

    def _usd_path_of(self, asset: dict) -> str:
        """The USD an asset has: a component Houdini wrote for it, else its own USD file ('' if none)."""
        meta = asset.get("meta") or {}
        for c in reversed(meta.get("components") or []):
            return str(c)
        root = Path(asset.get("local_path") or "") / "source"
        for m in (meta.get("inventory") or {}).get("meshes", []):
            if str(m.get("format", "")).lower() in ("usd", "usdc", "usda", "usdz"):
                return str(root / m["file"])
        return ""

    def _copy(self, text: str, what: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self.statusBar().showMessage(f"Copied {what}: {text}", 5000)

    def toggle_favourite(self, card: Card) -> None:
        on = card.key not in self._favs
        (self._favs.add if on else self._favs.discard)(card.key)
        self.ctx.db.set_flag(card.key, "favourite", on)
        self.browser.model.update_card(card.key, favourite=on)
        if self.view.get("view") == "favourites" and not on:
            self.refresh(keep_scroll=True)
        self._refresh_info_if_current(card.key)

    def _open_source(self, card: Card) -> None:
        pa = card.provider_asset
        asset = self._asset_for(card)
        url = (pa.source_url if pa else "") or (asset or {}).get("listing_url") or ""
        if not url:
            return
        QDesktopServices.openUrl(QUrl(url))
        if card.provider == "fab" and not asset:
            self._pending_fab = (card.key, card.key.partition(":")[2], card.title)
            self.statusBar().showMessage(f"Opened “{card.title}” on Fab. Download or export it there; FabBridge will notice the "
                                         f"file in {self.ctx.settings.watch_dir} and offer to link it.", 12000)

    def _mark_owned(self, card: Card) -> None:
        self._owned.add(card.key)
        self.ctx.db.set_flag(card.key, "owned", True)
        self._refresh_info_if_current(card.key)

    def _reveal_asset(self, asset: dict) -> None:
        if asset and asset.get("local_path"):
            QDesktopServices.openUrl(QUrl.fromLocalFile(asset["local_path"]))

    def _card_menu(self, card, pos: QPoint) -> None:
        if card is None:
            return
        cards = self.browser.selected_cards() or [card]
        local_ids = [c.local_id for c in cards if c.local_id]
        menu = QMenu(self)
        menu.addAction("Remove from favourites" if card.key in self._favs else "Add to favourites").triggered.connect(
            lambda: [self.toggle_favourite(c) for c in cards])
        sub = menu.addMenu("Add to collection")
        sub.setEnabled(bool(local_ids))
        for name in self.ctx.db.list_collections():
            sub.addAction(name).triggered.connect(lambda _=False, n=name: [self._add_to_collection(i, n) for i in local_ids])
        sub.addSeparator()
        sub.addAction("New collection…").triggered.connect(lambda: self._new_collection_for(local_ids))
        if not local_ids:
            sub.setToolTip("Download the asset first")
        coll = self.view.get("collection")
        if coll and local_ids:
            menu.addAction(f"Remove from “{coll}”").triggered.connect(lambda: self._remove_from_collection(coll, local_ids))
        menu.addSeparator()
        prov = self.registry.get(card.provider) if card.provider in self.registry.ids() else None
        if card.provider == "fab" and card.provider_asset and not card.local_id:
            ch = menu.addAction("Download in Chrome")
            ch.setEnabled(card.provider_asset.extra.get("houdini") != "incompatible")
            ch.triggered.connect(lambda: self._browser_download(card))
        todo = [c for c in cards if self._batch_downloadable(c)]
        if len(todo) > 1:
            have = [c for c in cards if c not in todo and (c.local_id or c.status in states.IN_LIBRARY)]
            menu.addAction(f"Download {len(todo)} selected…").triggered.connect(lambda: self._download_batch(todo, have))
        dl = menu.addAction("Download…")
        dl.setEnabled(bool(prov and prov.can_download and not card.local_id))
        dl.triggered.connect(lambda: self._focus_download(card))
        menu.addAction("Open source listing").triggered.connect(lambda: self._open_source(card))
        if card.provider_asset and card.provider_asset.extra.get("seller_id"):
            menu.addAction("More from this publisher").triggered.connect(lambda: self._publisher_filter(card))
        menu.addAction("Open folder").triggered.connect(lambda: self._reveal_asset(self._asset_for(card)))
        menu.actions()[-1].setText("Open folder")
        menu.actions()[-1].setEnabled(bool(card.local_id))
        asset = self._asset_for(card) if card.local_id else None
        cid = menu.addAction("Copy asset ID")
        cid.triggered.connect(lambda: self._copy((asset or {}).get("uid") or card.key, "asset ID"))
        usd = self._usd_path_of(asset) if asset else ""
        cu = menu.addAction("Copy USD path")
        cu.setEnabled(bool(usd))
        cu.triggered.connect(lambda: self._copy(usd.replace("\\", "/"), "USD path"))
        sid = self.info.session_combo.currentData()
        imp = menu.addAction(f"Import selected ({len(local_ids)}) into Houdini" if len(local_ids) > 1 else "Import into Houdini")
        imp.setEnabled(bool(local_ids and sid))
        imp.triggered.connect(self.import_selected)
        val = menu.addAction("Validate asset")
        val.setToolTip("Check the asset's USD (materials, bindings, textures) in the connected Houdini and show the findings")
        val.setEnabled(bool(card.local_id and sid))
        val.triggered.connect(lambda: self._validate_asset(card))
        menu.exec(pos)

    # ---- batch downloads: one quality choice for many assets ---------------------------------------------------------
    def _batch_downloadable(self, card: Card) -> bool:
        if card.local_id or card.status in states.IN_LIBRARY or card.provider not in self.registry.ids() or card.provider == "local":
            return False
        if card.provider == "fab":
            pa = card.provider_asset
            return bool(pa and pa.extra.get("houdini") != "incompatible")
        return bool(self.registry.get(card.provider).can_download)

    def _download_batch(self, cards: list, already: list | None = None) -> None:
        """Ask the quality once, then queue every asset. Poly Haven goes through the download manager (parallel, ``max_downloads``);
        Fab assets go through Chrome with the quality picked automatically. Each asset that lacks the quality falls back to the
        nearest lower one; the summary at the end lists what was downloaded, skipped and failed."""
        if getattr(self, "_batch", None) is not None and not self._batch.finished:
            self.statusBar().showMessage("A batch is already running. Wait for it to finish or cancel it first.", 6000)
            return
        dlg = BatchDialog(cards, self.ctx.settings.batch_quality, self)
        picked = []
        if not run_dialog(dlg, keep=lambda: picked.append((dlg.default_quality, dict(dlg.overrides)))):
            return
        quality, overrides = picked[0]
        self.ctx.settings.batch_quality = quality
        save_settings(self.ctx.settings)
        tracker = self._batch = BatchTracker(default_quality=quality)
        self._batch_tasks: dict[str, str] = {}                      # download task / Fab request id -> card key
        for c in cards:
            tracker.add(c.key, c.title, overrides.get(c.key, ""))
        for c in already or []:                                       # selected too, but already in the library: reported as skipped
            tracker.add(c.key, c.title)
            tracker.set(c.key, "skipped", "already in your library")
        self._batch_widgets(True)
        self.bottom.show_tab(0, expand=True)
        for c in cards:
            self._batch_start_one(c, tracker)
        self._batch_update()

    def _batch_start_one(self, card: Card, tracker: BatchTracker) -> None:
        q = tracker.effective_quality(card.key)
        pid = card.key.partition(":")[2]
        if card.provider == "fab":
            pa = card.provider_asset
            try:
                req = self.browser_dl.start(pa.provider_id, pa.source_url or f"https://www.fab.com/listings/{pa.provider_id}", card.title,
                                            pa.extra.get("listing_type", ""), price=pa.extra.get("price"),
                                            discounted=pa.extra.get("discounted"), auto_quality=q)
            except RuntimeError as exc:
                tracker.set(card.key, "failed", str(exc))
                return
            self._batch_tasks[req.id] = card.key
            tracker.set(card.key, "running")
            return
        tracker.set(card.key, "running")

        def work():
            prov = self.registry.get(card.provider)
            choice, note = pick_resolution(prov.available_variants(pid), q)
            if choice is None:
                raise ProviderError(f"no download offered ({note})")
            return choice, note, self.acquisition.start(card.provider, pid, **choice)

        def ok(res):
            choice, note, st = res
            if st.already_running:
                tracker.set(card.key, "skipped", "already downloading")
            else:
                self._batch_tasks[st.task_id] = card.key
                self._task_cards[st.task_id] = card.key
                tracker.note_fallback(card.key, note)
                self.browser.model.update_card(card.key, status="queued", progress=0.0)
            self._batch_update()

        def bad(msg):
            tracker.set(card.key, "failed", msg)
            self._batch_update()
        self.calls.submit(work, ok, bad)

    def _batch_event(self, task_id: str, state: str, note: str = "") -> None:
        """A download task / Fab request that belongs to the running batch changed state."""
        key = getattr(self, "_batch_tasks", {}).get(task_id)
        tracker = getattr(self, "_batch", None)
        if key and tracker is not None:
            tracker.set(key, state, note)
            self._batch_update()

    def _batch_update(self) -> None:
        tracker = getattr(self, "_batch", None)
        if tracker is None:
            return
        done, total = tracker.progress()
        if hasattr(self, "_batch_bar"):
            self._batch_bar.setMaximum(max(1, total))
            self._batch_bar.setValue(done)
            self._batch_bar.setFormat(f"Batch {done}/{total}")
        if tracker.finished:
            self._batch_widgets(False)
            text = tracker.summary()
            self._batch = None
            self._batch_tasks = {}
            self.statusBar().showMessage(text.splitlines()[0], 15000)
            self.bottom.activity.upsert("batch-summary", "Batch download", "done" if "0 failed" in text else "failed", text)
            QMessageBox.information(self, "Batch download finished", text)

    def _batch_widgets(self, show: bool) -> None:
        if show and not hasattr(self, "_batch_bar"):
            from PySide6.QtWidgets import QProgressBar, QPushButton
            self._batch_bar = QProgressBar()
            self._batch_bar.setFixedWidth(160)
            self._batch_cancel = QPushButton("Cancel batch")
            self._batch_cancel.clicked.connect(self._batch_cancel_all)
            self.statusBar().addPermanentWidget(self._batch_bar)
            self.statusBar().addPermanentWidget(self._batch_cancel)
        if hasattr(self, "_batch_bar"):
            self._batch_bar.setVisible(show)
            self._batch_cancel.setVisible(show)

    def _batch_cancel_all(self) -> None:
        tracker = getattr(self, "_batch", None)
        if tracker is None:
            return
        tracker.cancel()
        for tid in list(getattr(self, "_batch_tasks", {})):
            if tid in self.browser_dl.requests:
                self.browser_dl.cancel(tid)
            else:
                try:
                    self.manager.cancel(tid)
                except Exception:
                    log.exception("could not cancel %s", tid)
        self._batch_update()

    def _focus_download(self, card: Card) -> None:
        self.browser.select_key(card.key)
        self.info.scroll.ensureWidgetVisible(self.info.download_btn)
        self.info.download_btn.setFocus()

    # ================================================================== downloads
    def _download(self, card: Card, choice: dict) -> None:
        pid = card.key.partition(":")[2]
        self.bottom.show_tab(0, expand=True)
        self.info.set_downloading(card.key, "Starting…")
        label = card.title

        def work():
            return self.acquisition.start(card.provider, pid, **choice)
        self.calls.submit(work, lambda st: self._download_started(card, st), lambda m: self._download_refused(card, m))

    @_live
    def _download_started(self, card: Card, st) -> None:
        self._task_cards[st.task_id] = card.key
        if st.already_running:
            self.statusBar().showMessage(f"“{st.label}” is already downloading.", 5000)
        self.browser.model.update_card(card.key, status="queued", progress=0.0)
        self.info.set_downloading(card.key, "Queued…")

    @_live
    def _download_refused(self, card: Card, msg: str) -> None:
        self.info.set_downloading(card.key, None)
        self.info.dl_note.setText(msg)
        self.bottom.activity.upsert(f"dl-plan:{card.key}", f"Download · {card.title}", "failed", msg)

    @_live
    def _on_download(self, view) -> None:
        self.bottom.downloads.update_task(view)
        key = self._task_cards.get(view.id)
        if key:
            self.bottom.downloads.set_thumb(view.id, self.loader.pixmap(key))
        if key:
            if view.state == FAILED:
                self._batch_event(view.id, "failed", view.error or "download failed")
            elif view.state == CANCELLED:
                self._batch_event(view.id, "failed", "Cancelled")
            st = states.from_task(view.state)
            if st:
                self.browser.model.update_card(key, status=st, progress=view.fraction if st == "downloading" else None)
                self.info.set_progress(key, st, view)
                if st == "failed":
                    self.bottom.show_tab(0, expand=True)
            elif view.state == CANCELLED:
                asset = self.ctx.db.get_asset_by_provider(*key.split(":", 1))
                self.browser.model.update_card(key, status=states.from_asset(asset) if asset else "available", progress=None)
                self.info.set_downloading(key, None)
                self._refresh_info_if_current(key)
        self._update_status()

    @_live
    def _on_registered(self, row: dict, view) -> None:
        key = cf.key_of_asset(row)
        self._lib_dirty = True
        self.browser.model.update_card(key, status=states.from_asset(row), local_id=row["id"], progress=None,
                                       size_bytes=row.get("size_bytes") or 0)
        self._batch_event(view.id, "done")
        self.statusBar().showMessage(f"“{row['name']}” downloaded and added to your library.", 8000)
        if self.is_local_view():
            self.refresh(keep_scroll=True)
        self.info.set_downloading(key, None)
        self._refresh_info_if_current(key)
        cur = self.browser.current_card()
        if cur and cur.key == key and cur.provider in self.registry.ids():
            self._selection_changed([cur])           # reload variants so the next download offers the right choices
        self.reload_collections()
        if self.ctx.settings.auto_import_after_download:
            self._auto_import(row)

    def _auto_import(self, row: dict) -> None:
        """Optional (Settings / the checkbox next to Download): send a finished download straight to Houdini."""
        sessions = self.houdini.sessions() if self.houdini else []
        if not sessions:
            self.statusBar().showMessage(f"“{row['name']}” downloaded. Not imported automatically: no Houdini session is connected.", 10000)
            return
        sid = self.info.session_combo.currentData() or max(sessions, key=lambda s: s.get("active_at") or 0)["id"]
        ok, why = self._send_to_houdini(row["id"], sid, self.info.import_options())
        if not ok:
            self.bottom.activity.upsert(f"auto-import:{row['id']}", f"Houdini · {row['name']}", "failed", why)
            self.bottom.show_tab(1, expand=True)
        else:
            self.statusBar().showMessage(f"Importing “{row['name']}” into Houdini…", 6000)

    @_live
    def _on_registration_error(self, label: str, why: str) -> None:
        for tid, key in list(getattr(self, "_batch_tasks", {}).items()):
            if self._batch and key in self._batch.members and self._batch.members[key].title in label:
                self._batch_event(tid, "failed", f"could not be added to the library: {why}")
        self.bottom.activity.upsert(f"dl-register:{label}", f"Library · {label}", "failed", why)
        self.bottom.show_tab(1, expand=True)

    def _download_action(self, tid: str, action: str) -> None:
        if tid in self.browser_dl.requests:                       # a Fab download handled by the Chrome extension
            req = self.browser_dl.requests[tid]
            if action == "cancel":
                self.browser_dl.cancel(tid)
            elif action == "focus":
                self.browser_dl.focus(tid)
            elif action == "retry":
                self.bottom.downloads.remove_task(tid)
                self.browser_dl.requests.pop(tid, None)
                try:
                    self.browser_dl.start(req.uid, req.url, req.name, req.listing_type, req.api_price, req.api_discounted,
                                          auto_quality=req.auto_quality)
                except RuntimeError as exc:
                    self.statusBar().showMessage(str(exc), 8000)
            elif action == "remove" and not req.active:
                self.bottom.downloads.remove_task(tid)
                self.browser_dl.requests.pop(tid, None)
            elif action == "reveal":
                a = self.ctx.db.get_asset_by_provider("fab", req.uid)
                if a:
                    self._reveal_asset(a)
            return
        m = self.manager
        if action == "pause":
            m.pause(tid)
        elif action == "resume":
            m.resume(tid)
        elif action == "cancel":
            m.cancel(tid)
        elif action == "retry":
            m.retry(tid)
        elif action == "remove":
            m.remove(tid)
            self.bottom.downloads.remove_task(tid)
            self._task_cards.pop(tid, None)
        elif action == "reveal":
            key = self._task_cards.get(tid)
            a = self.ctx.db.get_asset_by_provider(*key.split(":", 1)) if key else None
            if a:
                self._reveal_asset(a)

    # ================================================================== settings
    def _open_settings(self, tab: str | None = None) -> None:
        api = BrowserApi(self.integration, self._send_to_browser,
                         lambda: self.houdini.browser_links() if self.houdini else [], self._start_browser)
        dlg = SettingsDialog(self.ctx, self, houdini_info=self._houdini_info, clear_cache=self._refresh_clicked_cache_only,
                             browser_api=api)
        if tab:
            dlg.show_tab(tab)
        dlg.saved.connect(self._settings_saved)
        dlg.restart_prompt.connect(self.restart_after_update)
        run_dialog(dlg)
        self.integration.browser = self.ctx.settings.browser if self.ctx.settings.browser in bi.BROWSERS else "chrome"

    def _houdini_info(self) -> dict:
        if not self.houdini:
            return {"text": "The Houdini bridge is not running (its port may be in use)."}
        n = len(self.houdini.sessions())
        return {"text": f"Bridge listening on port {self.houdini.port}. {n} Houdini session(s) connected."}

    def _refresh_clicked_cache_only(self) -> None:
        for p in self.registry.all():
            if getattr(p, "clear_cache", None):
                p.clear_cache()

    def _settings_saved(self) -> None:
        self.integration.browser = self.ctx.settings.browser if self.ctx.settings.browser in bi.BROWSERS else "chrome"
        self.info.auto_import.blockSignals(True)
        self.info.auto_import.setChecked(self.ctx.settings.auto_import_after_download)
        self.info.auto_import.blockSignals(False)
        self.info.apply_defaults(merged(self.ctx.settings.import_defaults))

    # ================================================================== Houdini
    @_live
    def _houdini_sessions(self, sessions: list) -> None:
        self.info.set_sessions(sessions)
        self._update_status()

    def _send_to_houdini(self, asset_id: int, session_id: str, options: dict, hold: list | None = None) -> tuple[bool, str]:
        """One import request, start to finish. Every step is recorded (Diagnostics > import log) and only Houdini's
        reply can mark the import as done. Returns (accepted, reason-if-not)."""
        a = self.ctx.db.get_asset(asset_id)
        if not a:
            return False, "asset not found"
        options = dict(options)
        options["scene_meters_per_unit"] = SCENE_UNITS.get(self.ctx.settings.scene_units, 1.0)
        st = self.ctx.settings
        options["library_root"] = str(self.ctx.library.root)               # lets Houdini tell which files are library files (collect)
        if st.path_mode != "absolute":
            options.update(path_mode=st.path_mode, path_var=st.path_var)
        if self.ctx.settings.colorspace_map:
            options["colorspace_map"] = dict(self.ctx.settings.colorspace_map)
        inv = a["meta"].get("inventory") or {}
        if not inv.get("meshes"):
            options["target"] = "hdri" if inv.get("hdris") and not inv.get("textures") else "component"
        sessions = {s["id"]: s for s in (self.houdini.sessions() if self.houdini else [])}
        rec = ImportRecord(uuid.uuid4().hex[:12], asset_id, a["uid"], a["name"], a.get("provider") or "", a.get("local_path") or "",
                           options.get("target", "obj"), sorted({m["format"] for m in inv.get("meshes", [])}),
                           session_id or "", (sessions.get(session_id) or {}).get("name", ""))
        self.import_log.add(rec)

        def refuse(stage: str, why: str) -> tuple[bool, str]:
            rec.stage(stage, False, why)
            self.import_log.finish(rec.request_id, False, why)
            log.warning("Import refused (%s) %s: %s", rec.request_id, a["name"], why)
            return False, why
        if not self.houdini:
            return refuse("bridge running", "the Houdini connection is not running (its port may be in use)")
        rec.stage("bridge running", True, f"port {self.houdini.port}")
        if session_id not in sessions:
            return refuse("Houdini session connected", "that Houdini session is no longer connected; pick one from the list")
        rec.stage("Houdini session connected", True, rec.session_name)
        try:
            payload = build_import_payload(a, self.ctx.library.root)
        except ValueError as exc:
            return refuse("asset importable", str(exc))
        rec.stage("asset importable", True, "")
        checks = verify_payload(payload)
        for c in checks:
            rec.stage(c["stage"], c["ok"], c["detail"])
        bad = [c for c in checks if not c["ok"]]
        if bad:
            return refuse(bad[0]["stage"], "; ".join(f"{c['stage']}: {c['detail']}" for c in bad))
        previous = a["import_status"]
        self._set_import_status(asset_id, "importing")
        try:
            job = self.houdini.send_import(session_id, payload, options, asset_id, request_id=rec.request_id, hold=hold)
        except (ValueError, BridgeError) as exc:
            self._set_import_status(asset_id, previous)
            return refuse("sent to Houdini", str(exc))
        rec.state = "sent"
        rec.stage("sent to Houdini", True, f"request {job.id}")
        log.info("Import %s sent: %s -> %s (%s)", job.id, a["name"], rec.session_name, rec.mode)
        self._job_meta[job.id] = (asset_id, session_id, options)
        self._activity_houdini(job, a["name"])
        return True, ""

    def _activity_houdini(self, job, name: str) -> None:
        state = {"queued": "queued", "sent": "running", "done": "done", "failed": "failed"}[job.state]
        meta = self._job_meta.get(job.id)
        retry = (lambda m=meta: self._retry_houdini(*m)) if meta and state == "failed" else None
        self.activity.upsert(f"houdini:{job.id}", f"Houdini · {name}", state, job.message, retry)

    def _retry_houdini(self, asset_id: int, session_id: str, options: dict) -> None:
        sid = session_id if session_id in {s["id"] for s in self.houdini.sessions()} else self.info.session_combo.currentData()
        ok, why = self._send_to_houdini(asset_id, sid, options) if sid else (False, "no Houdini session is connected")
        if not ok:
            a = self.ctx.db.get_asset(asset_id)
            self.activity.upsert(f"houdini:retry:{asset_id}", f"Houdini · {a['name'] if a else asset_id}", "failed", why,
                                 lambda: self._retry_houdini(asset_id, session_id, options))

    def _import_to_houdini(self, asset_id: int, session_id: str, options: dict) -> None:
        ok, why = self._send_to_houdini(asset_id, session_id, options)
        if not ok:
            QMessageBox.warning(self, "Cannot import", why)
            return
        a = self.ctx.db.get_asset(asset_id)
        self.statusBar().showMessage(f"Sending “{a['name']}” to Houdini…")

    def import_selected(self) -> None:
        """Import every selected asset in ONE step: one undo group in Houdini (Ctrl+Z removes the whole batch) and, for Solaris
        assets, one Merge LOP. Assets that are not downloaded yet are skipped and listed; download them (right-click >
        Download N selected) and import again."""
        cards = self.browser.selected_cards()
        ids = [c.local_id for c in cards if c.local_id]
        sid = self.info.session_combo.currentData()
        if not sid:
            QMessageBox.information(self, "Import selected", "No Houdini session is connected.")
            return
        not_downloaded = [c.title for c in cards if not c.local_id]
        if not ids:
            if not_downloaded:
                QMessageBox.information(self, "Import selected", "None of the selected assets is downloaded yet.\n"
                                        "Right-click > Download N selected first.")
            return
        options = self.info.import_options()
        hold: list = []
        skipped = [f"{t}: not downloaded yet" for t in not_downloaded]
        sent = 0
        for aid in ids:
            ok, why = self._send_to_houdini(aid, sid, options, hold=hold)
            if ok:
                sent += 1
            else:
                a = self.ctx.db.get_asset(aid)
                skipped.append(f"{a['name'] if a else aid}: {why}")
        if hold:
            self.houdini.send_batch(sid, hold, merge=bool(self.ctx.settings.merge_batch))
            log.info("Batch of %d import(s) sent to Houdini (merge=%s)", len(hold), self.ctx.settings.merge_batch)
        self.statusBar().showMessage(f"Sent {sent} of {len(cards)} asset(s) to Houdini as one batch"
                                     + (f"; {len(skipped)} skipped" if skipped else ""), 8000)
        if skipped:
            QMessageBox.information(self, "Some assets were not sent", "\n".join(skipped))

    def _validate_asset(self, card) -> None:
        """Right-click > Validate asset: Houdini reads the asset's USD and reports why it might render flat (materials outside the
        default prim, unresolved or missing textures, purpose-only bindings, shader types...). The report is also logged."""
        a = self._asset_for(card)
        sid = self.info.session_combo.currentData()
        if not a or not sid or not self.houdini:
            return
        inv = (a.get("meta") or {}).get("inventory") or {}
        root = Path(a["local_path"]) / "source"
        usd = [str(root / m["file"]) for m in inv.get("meshes", []) if str(m.get("format", "")).lower() in ("usd", "usdc", "usda", "usdz")]
        if not usd:
            QMessageBox.information(self, "Validate asset", f"“{a['name']}” has no USD file to check (only USD assets are validated).")
            return
        self._validating = getattr(self, "_validating", {})
        rid = uuid.uuid4().hex[:10]
        self._validating[rid] = (a["name"], len(usd))
        if not self.houdini.send_validate(sid, rid, usd[0]):
            self._validating.pop(rid, None)
            QMessageBox.warning(self, "Validate asset", "That Houdini session is no longer connected.")
            return
        self.statusBar().showMessage(f"Validating “{a['name']}” in Houdini…", 6000)

    @_live
    def _validate_result(self, m: dict) -> None:
        name, n = (getattr(self, "_validating", {}) or {}).pop(m.get("request_id"), ("asset", 1))
        log.info("Validate asset “%s”: %s", name, "ok" if m.get("ok") else f"{len(m.get('problems') or [])} problem(s)")
        box = QMessageBox(self)
        box.setWindowTitle(f"Validate asset: {name}")
        box.setIcon(QMessageBox.Information if m.get("ok") else QMessageBox.Warning)
        box.setText("No structural problem found in the USD." if m.get("ok") else
                    f"{len(m.get('problems') or [])} problem(s) found:\n• " + "\n• ".join((m.get("problems") or [])[:8]))
        if n > 1:
            box.setInformativeText(f"The asset has {n} USD files; the first one was checked.")
        box.setDetailedText(m.get("text") or "")
        box.setStandardButtons(QMessageBox.Ok)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.show()
        self._validate_box = box

    def _open_options(self) -> None:
        s = self.ctx.settings
        dlg = ImportOptionsDialog(s.import_defaults, str(self.ctx.library.root / "FabBridge_Gallery.db"), self)
        vals = []
        if run_dialog(dlg, keep=lambda: vals.append(dlg.values())):
            s.import_defaults = vals[0]
            self.info.apply_defaults(merged(s.import_defaults))
            try:
                save_settings(s)
            except OSError as exc:
                log.error("Could not save settings: %s", exc)
                QMessageBox.warning(self, "Settings not saved", f"Your options apply now but could not be saved:\n{exc}")

    def _set_import_status(self, asset_id: int, status: str) -> None:
        a = self.ctx.db.get_asset(asset_id)
        if a:
            self.ctx.db.upsert_asset(a["uid"], a["name"], a["origin"], import_status=status)
            key = cf.key_of_asset(a)
            try:                                  # a display problem must never abort the import pipeline (it once did)
                self.browser.model.update_card(key, status=states.from_asset(self.ctx.db.get_asset(asset_id) or a))
                self._refresh_info_if_current(key)
            except Exception:
                log.exception("Could not refresh the interface after an import status change")

    @_live
    def _scene_state(self, session_id: str, before: dict, after: dict) -> None:
        """A Houdini session says which of our assets are in its scene. An asset that was there and is gone now (its nodes were
        deleted, or a different scene was loaded) goes back to 'Import', unless another session still has it."""
        if not self.ctx.settings.track_scene_state:
            return
        gone = set(before) - set(after)
        if not gone:
            return
        elsewhere = self.houdini.assets_elsewhere(session_id) if self.houdini else set()      # other open Houdini sessions
        for uid in gone - elsewhere:
            a = self.ctx.db.get_asset_by_uid(uid)
            if a and a["import_status"] == "imported":
                self._set_import_status(a["id"], "none")
                self._in_houdini.discard(a["id"])
                log.info("“%s” is no longer in the Houdini scene: back to Import", a["name"])

    @_live
    def _houdini_job(self, job) -> None:
        if job.asset_id is None:
            return
        self._activity_houdini(job, job.label)
        if job.state in ("queued", "sent"):
            return
        self.import_log.finish(job.id, job.state == "done", job.message, job.diagnostics)
        if job.state != "done":
            log.warning("Import %s failed: %s", job.id, job.message)
        if job.state == "done":
            self._in_houdini.add(job.asset_id)
            self._set_import_status(job.asset_id, "imported")
            if job.usd:
                self.ctx.library.record_component(job.asset_id, job.usd)
            a = self.ctx.db.get_asset(job.asset_id)
            if a:
                self._refresh_info_if_current(cf.key_of_asset(a))
            self.statusBar().showMessage(job.message, 10000)
        else:
            self._set_import_status(job.asset_id, "failed")
            self.bottom.show_tab(1, expand=True)

    # ================================================================== ingestion (folders, zips, launcher, watcher)
    def _poll_watcher(self) -> None:
        for z in self.watcher.poll() if self.watcher else []:
            if self.browser_dl.active_request():              # the Chrome extension is handling a download: no second prompt
                continue
            pend = self._pending_fab
            text = (f"“{z.name}” looks like an asset package.\n" +
                    (f"Import it and link it to the Fab listing “{pend[2]}”?" if pend else "Import it into your library?"))
            if QMessageBox.question(self, "New download detected", text) == QMessageBox.Yes:
                self.start_ingest([IngestJob(z, "browser", pend[2] if pend else None, delete_source=True)], link_uid=pend[1] if pend else None)
                self._pending_fab = None

    def _launcher_assets(self, assets: list) -> None:
        jobs = []
        for a in assets:
            paths = sorted({p for p in a["paths"] if p.is_dir() or p.suffix.lower() == ".zip"}, key=lambda p: len(p.parts))
            kept: list[Path] = []
            for p in paths:
                if not any(k in p.parents for k in kept):
                    kept.append(p)
            jobs += [IngestJob(p, "launcher", a.get("name") if len(kept) == 1 else None, delete_source=True) for p in kept]
        if jobs:
            self.start_ingest(jobs)
        else:
            self.statusBar().showMessage("Launcher export received, but it contained no folder or zip I could import "
                                         "(payload saved to captures)", 8000)

    def add_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Import an asset folder")
        if d:
            self.start_ingest([IngestJob(Path(d), "local")])

    def add_zip(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Import asset archives", "", "ZIP archives (*.zip)")
        if files:
            self.start_ingest([IngestJob(Path(f), "browser") for f in files])

    def reindex(self) -> None:
        n = self.ctx.library.reindex()
        missing = self.ctx.library.check_missing()
        self.loader.clear()
        self.refresh()
        self.statusBar().showMessage(f"Re-indexed {n} asset(s); {len(missing)} with missing files", 8000)

    def start_ingest(self, jobs: list[IngestJob], link_uid: str | None = None) -> None:
        w = IngestWorker(self.ctx, jobs, self)
        batch = f"{id(w):x}"
        key = lambda i: f"ingest:{batch}:{i}"
        for i, job in enumerate(jobs):
            self.activity.upsert(key(i), f"Import · {job.name or job.path.name}", "queued", "waiting")
        w.job_started.connect(lambda i, label: self.activity.upsert(key(i), f"Import · {label}", "running", "extracting and indexing"))
        w.job_done.connect(lambda i, label, d: self.activity.upsert(key(i), f"Import · {label}", "done", d))
        w.job_failed.connect(lambda i, label, why: (self.activity.upsert(
            key(i), f"Import · {label}", "failed", why, lambda j=jobs[i]: self.start_ingest([j])),
            link_uid and self.browser_dl.register_failed(link_uid, why)))
        w.asset_added.connect(lambda a, u=link_uid: self._ingested(a, u))
        w.finished.connect(lambda: (self.workers.remove(w) if w in self.workers else None, self._lib_dirty_refresh()))
        self.workers.append(w)
        self.statusBar().showMessage(f"Importing {len(jobs)} item(s)…")
        w.start()

    def _update_sidebar_counts(self) -> None:
        """'Quixel Megascans (42)': how many DOWNLOADED assets each library section holds. Cheap: one query, in memory."""
        try:
            assets = [a for a in self.ctx.db.search_assets() if a["state"] != "missing"]
            counts: dict[str, int] = {}
            for flt, label in self._count_filters():
                if flt.get("view") == "category":
                    key = flt["category"]
                    saved = self.cat_filter
                    self.cat_filter = key
                    try:
                        counts[self.sidebar._key(flt)] = sum(1 for a in assets if self._category_matches(a))
                    finally:
                        self.cat_filter = saved
                else:
                    pf = flt.get("provider")
                    saved = self.provider_filter
                    self.provider_filter = pf
                    try:
                        pid, _ = self._scope()
                        counts[self.sidebar._key(flt)] = sum(1 for a in assets if (pid is None or a["provider"] == pid) and self._scope_matches(a))
                    finally:
                        self.provider_filter = saved
            self.sidebar.set_counts(counts)
        except Exception:                                                  # a label must never break the window
            log.exception("Could not update the sidebar counts")

    def _count_filters(self):
        from .sidebar import NAV
        for title, entries in NAV:
            if title in ("CATEGORIES", "PROVIDERS"):
                for label, _ic, flt in entries:
                    yield flt, label

    def _rescan_library(self) -> None:
        """Re-read asset.json files from disk and re-check which files are present (the 'Rescan library' action)."""
        self.statusBar().showMessage("Rescanning the library…", 4000)

        def work():
            n = self.ctx.library.reindex()
            missing = len(self.ctx.library.check_missing())
            return n, missing
        self.calls.submit(work, self._rescan_done, lambda m: self.statusBar().showMessage(f"Rescan failed: {m}", 8000))

    @_live
    def _rescan_done(self, res) -> None:
        n, missing = res
        self._lib_dirty = True
        self.refresh(keep_scroll=True)
        self._update_status()
        self.statusBar().showMessage(f"Library rescanned: {n} asset(s) indexed, {missing} with missing files.", 8000)

    def _lib_dirty_refresh(self) -> None:
        self._lib_dirty = True
        if self.is_local_view():
            self.refresh(keep_scroll=True)

    def _ingested(self, a: dict, link_uid: str | None = None) -> None:
        self.statusBar().showMessage(f"“{a['name']}” is already in your library" if a.get("duplicate") else f"Imported “{a['name']}”", 6000)
        if link_uid and not a.get("duplicate"):
            self._link(a["id"], link_uid)
        elif link_uid:                                       # already in the library: just report it
            self.browser_dl.registered(link_uid, a)

    # ================================================================== Fab downloads through Chrome
    def _browser_pending(self, uid: str) -> bool:
        return any(r.uid == uid.lower() and r.active for r in self.browser_dl.requests.values())

    @_live
    def _send_to_browser(self, m: dict, browser: str | None = None) -> bool:
        """Only ever to the selected browser's extension: never a silent fall-back to another browser."""
        return bool(self.houdini and self.houdini.send_browser(m, browser or self.integration.browser))

    def _start_browser(self, browser: str) -> bool:
        return launch_browser_background(browser)

    def _on_browser_msg(self, m: dict) -> None:
        self.integration.on_browser(m)
        self.fablib.on_browser(m)
        self.browser_dl.on_browser(m)
        self._update_status()

    def _browser_ask(self, req) -> None:
        QTimer.singleShot(0, lambda: self.browser_dl.confirm_acquire(req.id, self.confirm_acquire_dialog(req)))

    def confirm_acquire_dialog(self, req) -> bool:
        """The explicit question before anything is added to the user's Fab library (tests replace this)."""
        self.bring_to_front_quietly()
        box = QMessageBox(QMessageBox.Question, "Add to your Fab library?",
                          "This free asset isn't in your Fab library. Would you like to add it?\n\n"
                          f"{req.name}\n\nIt is free, and FabBridge only ever adds free assets: it never buys anything.",
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        return run_dialog(box) == QMessageBox.Yes

    def bring_to_front_quietly(self) -> None:
        if self.isMinimized():
            self.showNormal()

    def _browser_row(self, req) -> None:
        """Show a Chrome download in the same download manager as everything else (state, message, cancel / retry / show tab)."""
        from ..backend.downloads.manager import PAUSED, RUNNING, TaskView
        from ..backend.providers.base import DownloadPlan
        state = {"done": DONE, "failed": FAILED, "needs_user": PAUSED, "needs_confirm": PAUSED, "choose": PAUSED}.get(req.state, RUNNING)
        label = f"Fab · {req.name}" + (f" · {req.label}" if req.label else "")
        view = TaskView(req.id, label, state, req.received, req.total, 0.0, None, 0, 0, req.message,
                        req.message if req.state == "failed" else "", "", req.started, req.updated if not req.active else None,
                        (["browser"] + (["needs_user"] if req.state in ("needs_user", "needs_confirm", "choose") else [])),
                        DownloadPlan("fab", req.uid, label, "model", []))
        self.bottom.downloads.update_task(view)

    def _browser_option_selected(self, key: str, kind: str, value: str) -> None:
        uid = key.split(":", 1)[-1].lower()
        req = next((r for r in self.browser_dl.requests.values() if r.uid == uid and r.state == "choose"), None)
        if req:
            (self.browser_dl.select_format if kind == "format" else self.browser_dl.select_option)(req.id, value)

    def _panel_dump(self, text: str, req) -> None:
        """What Fab's download panel looked like (structure only), kept for diagnosing a layout change."""
        try:
            (Path(self.ctx.settings.config_dir) / "fab_panel_outline.txt").write_text(f"listing {req.uid}"+chr(10)+text, encoding="utf-8")
        except OSError:
            pass

    def _browser_download(self, card: Card) -> None:
        pa = card.provider_asset
        if not pa:
            return
        waiting = next((r for r in self.browser_dl.requests.values() if r.uid == pa.provider_id.lower() and r.state == "choose"), None)
        if waiting:                                              # the options are on screen: this press means "download the selected one"
            self.browser_dl.download_selected(waiting.id)
            self.bottom.show_tab(0, expand=True)
            return
        try:
            self.browser_dl.start(pa.provider_id, pa.source_url or f"https://www.fab.com/listings/{pa.provider_id}", card.title,
                                  pa.extra.get("listing_type", ""), price=pa.extra.get("price"), discounted=pa.extra.get("discounted"))
        except RuntimeError as exc:
            self.statusBar().showMessage(str(exc), 8000)
            return
        self.bottom.show_tab(0, expand=True)

    def _browser_manual(self, card: Card) -> None:
        pa = card.provider_asset
        if not pa:
            return
        path, _ = QFileDialog.getOpenFileName(self, f"Choose the file you downloaded for “{card.title}”", self.ctx.settings.watch_dir,
                                              "Asset files (*.zip *.fbx *.obj *.glb *.gltf *.usd *.usdc *.usdz *.abc);;All files (*)")
        if not path:
            return
        req = next((r for r in self.browser_dl.requests.values() if r.uid == pa.provider_id.lower() and r.active), None)
        if req is None:
            req = BrowserRequest(uuid.uuid4().hex[:12], pa.provider_id.lower(), pa.source_url, card.title, state="needs_user")
            self.browser_dl.requests[req.id] = req
        self.browser_dl.manual_file(req.id, path)

    def _browser_register(self, req, path: str) -> None:
        if self.watcher:
            self.watcher.mark_reported(path)
        p = Path(path)
        self.start_ingest([IngestJob(p, "browser", req.name, delete_source=True)], link_uid=req.uid)

    def _browser_changed(self, req) -> None:
        key = f"fab:{req.uid}"
        self._browser_row(req)
        st = {"waiting_browser": "queued", "listing": "queued", "plan_sent": "queued", "needs_user": "queued", "needs_confirm": "queued", "choose": "queued",
              "downloading": "downloading", "verifying": "processing", "registering": "processing", "failed": "failed"}.get(req.state)
        if req.state == "done":
            self._batch_event(req.id, "done", req.fallback)
        elif req.state == "failed":
            self._batch_event(req.id, "failed", req.message)
        if req.state == "done":
            asset = self.ctx.db.get_asset_by_provider("fab", req.uid)
            if asset:
                self.browser.model.update_card(key, status=states.from_asset(asset), local_id=asset["id"], progress=None)
                self._lib_dirty = True
                self.statusBar().showMessage(f"“{req.name}” downloaded from Fab and added to your library.", 8000)
                if self.ctx.settings.auto_import_after_download:
                    self._auto_import(asset)
        elif st:
            self.browser.model.update_card(key, status=st, progress=req.fraction if st == "downloading" else None)
        if req.state == "needs_user":                            # the one case where FabBridge asks for you
            self.statusBar().showMessage(f"“{req.name}” needs you in Chrome: {req.message}", 15000)
            self.bottom.show_tab(0, expand=True)
        if req.state == "failed":
            self.bottom.activity.upsert(f"fab-dl:{req.id}", f"Fab · {req.name}", "failed", req.message)
        self.info.set_browser(key, req)
        self._refresh_info_if_current(key) if req.state == "done" else None
        self._update_status()

    # ================================================================== Fab listing links
    def _link_by_url_prompt(self, asset_id: int) -> None:
        text, ok = QInputDialog.getText(self, "Link Fab listing", "Paste the fab.com listing link:")
        if not ok or not text.strip():
            return
        uid = parse_listing_ref(text)
        if not uid:
            QMessageBox.warning(self, "Not a Fab listing link", "That doesn't look like a fab.com listing link (…/listings/<id>).")
            return
        self._link(asset_id, uid)

    def _link(self, asset_id: int, uid: str, listing=None) -> None:
        client = self.fab_client

        def work():
            item = listing if listing is not None and listing.detailed else client.listing(uid)
            preview = None
            url = item.preview_url(960)
            if url:
                try:
                    preview = client.image(url)
                except FabError as exc:
                    log.warning("Preview not saved: %s", exc)
            return self.ctx.library.link_listing(asset_id, item, preview), item
        self.statusBar().showMessage("Linking Fab listing…")
        self.calls.submit(work, self._linked, lambda t: (self.statusBar().clearMessage(),
                                                         self.browser_dl.registered(uid, None),
                                                         self.statusBar().showMessage(f"Imported, but the Fab listing could not be linked: {t}", 12000)
                                                         if self._browser_pending(uid) else QMessageBox.warning(self, "Could not link listing", t)))

    @_live
    def _linked(self, result) -> None:
        asset, item = result
        self.loader.clear()
        if self.is_local_view():
            self.refresh(keep_scroll=True)
        self.statusBar().showMessage(f"Linked “{asset['name']}” to “{item.title}” on Fab", 8000)
        self.browser_dl.registered(item.uid, asset)
        self._refresh_info_if_current(cf.key_of_asset(asset))

    # ================================================================== editing and collections
    def _save_tags(self, asset_id: int, text: str) -> None:
        self.ctx.db.add_tags(asset_id, text.split(","))
        self.statusBar().showMessage("Tags saved", 3000)

    def _add_to_collection(self, asset_id: int, name: str) -> None:
        self.ctx.db.add_to_collection(name, asset_id)
        self.reload_collections()
        self.statusBar().showMessage(f"Added to “{name}”", 3000)

    def reload_collections(self) -> None:
        names = self.ctx.db.list_collections()
        self.sidebar.set_collections(names)
        self.info.set_collections(names)

    def _new_collection_prompt(self) -> None:
        self._new_collection_for([])

    def _new_collection_for(self, ids: list[int]) -> None:
        name, ok = QInputDialog.getText(self, "New collection", "Collection name:")
        if ok and name.strip():
            self.ctx.db.create_collection(name.strip())
            for i in ids:
                self._add_to_collection(i, name.strip())
            self.reload_collections()

    def _remove_from_collection(self, collection: str, ids: list[int]) -> None:
        for i in ids:
            self.ctx.db.remove_from_collection(collection, i)
        self.refresh()
        self.statusBar().showMessage(f"Removed {len(ids)} asset(s) from “{collection}”", 4000)

    def _collection_menu(self, name: str, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("Rename…").triggered.connect(lambda: self._rename_collection_prompt(name))
        menu.addAction("Delete collection").triggered.connect(lambda: self._delete_collection(name, confirm=True))
        menu.exec(pos)

    def _rename_collection_prompt(self, old: str) -> None:
        new, ok = QInputDialog.getText(self, "Rename collection", "New name:", text=old)
        if ok:
            self._rename_collection(old, new)

    def _rename_collection(self, old: str, new: str) -> bool:
        if not self.ctx.db.rename_collection(old, new):
            self.statusBar().showMessage("Could not rename: that name is empty or already used", 5000)
            return False
        if self.view.get("collection") == old:
            self.view = {**self.view, "collection": new.strip()}
        self.reload_collections()
        self.sidebar.select(self.view)
        self.refresh()
        return True

    def _delete_collection(self, name: str, confirm: bool = False) -> None:
        if confirm and QMessageBox.question(self, "Delete collection",
                                            f"Delete the collection “{name}”?\nThe assets in it stay in your library.") != QMessageBox.Yes:
            return
        self.ctx.db.delete_collection(name)
        if self.view.get("collection") == name:
            self.view = {"view": "library"}
            self._sync_sort_box()
        self.reload_collections()
        self.sidebar.select(self.view)
        self.refresh()

    def delete_asset(self, asset_id: int) -> None:
        a = self.ctx.db.get_asset(asset_id)
        if not a:
            return
        box = QMessageBox(QMessageBox.Warning, "Delete asset",
                          f"Delete “{a['name']}”?\n\nThis permanently removes its folder from your library:\n"
                          f"{a['local_path']}\n\nThis cannot be undone.", QMessageBox.Cancel, self)
        keep = box.addButton("Remove from library only", QMessageBox.ActionRole)
        kill = box.addButton("Delete files", QMessageBox.DestructiveRole)
        box.exec()
        box.deleteLater()
        if box.clickedButton() in (keep, kill):
            key = cf.key_of_asset(a)
            self.ctx.library.delete(asset_id, delete_files=box.clickedButton() is kill)
            self.info.clear()
            self._lib_dirty = True
            if self.is_local_view():
                self.refresh()
            else:
                self.browser.model.update_card(key, status="available", local_id=None)
