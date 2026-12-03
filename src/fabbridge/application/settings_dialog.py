"""Settings: a persistent category list on the left, one page at a time on the right.

Performance rules (each one was a measured cause of stutter, see fabbridge/perf.py):
* pages are built the first time they are opened, not all at once;
* nothing on the UI thread touches the registry, the file system scan, the database size query or a subprocess: the Library size,
  the Houdini install list and the browser status are produced by background workers and shown when they arrive;
* one worker per kind at a time; results that arrive after the dialog closed are dropped; closing waits for workers to finish.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget,
                               QVBoxLayout, QWidget)

from .. import perf
from ..config import save_settings

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]
INSTALLER = ROOT / "houdini" / "package" / "install_package.py"

PAGES = [("General", "Appearance of the asset browser."),
         ("Library", "Where downloaded assets live."),
         ("Providers", "Poly Haven and Fab."),
         ("Downloads", "How downloads behave and where browser downloads are picked up."),
         ("Houdini", "Install the FabBridge package and shelf into Houdini."),
         ("Browser Integration", "Connect FabBridge to your own browser to download from Fab."),
         ("Updates & Sync", "Keep FabBridge up to date and move your settings between machines."),
         ("Colour Management", "How imported textures are interpreted.")]


def _open(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


_HOUDINI_CACHE = {"t": 0.0, "text": ""}


def run_installer(*args: str) -> str:
    if not INSTALLER.is_file():
        return "The installer script is only available in a source checkout."
    r = subprocess.run([sys.executable, str(INSTALLER), *args], capture_output=True, text=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return (r.stdout + r.stderr).strip()


class _Bus(QObject):
    done = Signal(str, object)


class _Task(QRunnable):
    def __init__(self, name, fn, bus):
        super().__init__()
        self.name, self.fn, self.bus = name, fn, bus

    def run(self):
        try:
            with perf.timed("settings.worker." + self.name, budget_ms=1e9):
                res = self.fn()
        except Exception as exc:
            res = f"Failed: {exc}"
        self.bus.done.emit(self.name, res)


class SettingsDialog(QDialog):
    saved = Signal()
    restart_prompt = Signal()

    def __init__(self, ctx, parent=None, houdini_info=None, clear_cache=None, browser_api=None):
        super().__init__(parent)
        with perf.timed("settings.init"):
            self.ctx, self.s = ctx, ctx.settings
            self.houdini_info = houdini_info or (lambda: {})
            self.clear_cache, self.browser_api = clear_cache, browser_api
            self.setWindowTitle("Settings")
            self.resize(900, 620)
            self.setMinimumSize(720, 480)
            self.pool = QThreadPool(self)
            self.pool.setMaxThreadCount(2)
            self.pool.setExpiryTimeout(300)                  # idle workers exit quickly: no thread pile-up from repeated opens
            self.bus = _Bus()
            self.bus.done.connect(self._worker_done)
            self._running: set[str] = set()
            self._closed = False
            self._built: dict[str, QWidget] = {}
            self._build_shell()
            for name in ("General", "Library", "Providers", "Downloads"):     # cheap, and they own the fields Save reads
                self._ensure(name)
            self.nav.setCurrentRow(0)

    # ---- shell -------------------------------------------------------------------------------------------------------
    def _build_shell(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        body = QHBoxLayout()
        body.setSpacing(0)
        side = QWidget(objectName="settingsSide")
        sl = QVBoxLayout(side)
        sl.setContentsMargins(12, 18, 12, 12)
        sl.addWidget(QLabel("Settings", objectName="h1"))
        sl.addSpacing(10)
        self.nav = QListWidget(objectName="settingsNav")
        self.nav.setFocusPolicy(Qt.NoFocus)
        for name, _ in PAGES:
            self.nav.addItem(QListWidgetItem(name))
        self.nav.currentRowChanged.connect(self._go)
        sl.addWidget(self.nav, 1)
        side.setFixedWidth(210)
        body.addWidget(side)
        right = QVBoxLayout()
        right.setContentsMargins(28, 22, 28, 0)
        self.title = QLabel(objectName="h1")
        self.subtitle = QLabel(objectName="muted", wordWrap=True)
        right.addWidget(self.title)
        right.addWidget(self.subtitle)
        right.addSpacing(10)
        self.stack = QStackedWidget()
        right.addWidget(self.stack, 1)
        body.addLayout(right, 1)
        root.addLayout(body, 1)
        foot = QWidget(objectName="settingsFoot")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(24, 10, 24, 10)
        fl.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.save_btn = QPushButton("Save")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self._save)
        fl.addWidget(cancel)
        fl.addWidget(self.save_btn)
        root.addWidget(foot)
        for _ in PAGES:
            self.stack.addWidget(QWidget())                   # placeholders; replaced when a page is first built

    def show_tab(self, name: str) -> None:
        for i, (n, _) in enumerate(PAGES):
            if n == name:
                self.nav.setCurrentRow(i)

    def tab_names(self) -> list[str]:
        return [n for n, _ in PAGES]

    def _go(self, row: int) -> None:
        if row < 0:
            return
        name, sub = PAGES[row]
        with perf.timed("settings.page." + name):
            self._ensure(name)
            self.stack.setCurrentIndex(row)
            self.title.setText(name)
            self.subtitle.setText(sub)

    def _ensure(self, name: str) -> None:
        if name in self._built:
            return
        idx = self.tab_names().index(name)
        with perf.timed("settings.build." + name):
            page = getattr(self, "_p_" + name.split()[0].lower())()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 8, 16)
        wl.addWidget(page)
        wl.addStretch(1)
        scroll.setWidget(wrap)
        old = self.stack.widget(idx)
        self.stack.removeWidget(old)
        old.deleteLater()
        self.stack.insertWidget(idx, scroll)
        self._built[name] = page

    # ---- building blocks -----------------------------------------------------------------------------------------------
    @staticmethod
    def _card(rows: list[tuple[str, str, QWidget]]) -> QFrame:
        """A framed group of label + hint on the left, control on the right, hairline between rows."""
        card = QFrame(objectName="card")
        g = QGridLayout(card)
        g.setContentsMargins(18, 4, 18, 4)
        g.setHorizontalSpacing(24)
        g.setVerticalSpacing(0)
        for i, (label, hint, w) in enumerate(rows):
            box = QVBoxLayout()
            box.setSpacing(2)
            box.setContentsMargins(0, 12, 0, 12)
            box.addWidget(QLabel(label))
            if hint:
                box.addWidget(QLabel(hint, objectName="muted", wordWrap=True))
            cell = QWidget()
            cell.setLayout(box)
            g.addWidget(cell, i * 2, 0)
            g.addWidget(w, i * 2, 1, Qt.AlignRight | Qt.AlignVCenter)
            if i < len(rows) - 1:
                line = QFrame(objectName="hairline")
                line.setFixedHeight(1)
                g.addWidget(line, i * 2 + 1, 0, 1, 2)
        g.setColumnStretch(0, 1)
        return card

    @staticmethod
    def _stack(*widgets) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        for x in widgets:
            v.addWidget(x)
        return w

    @staticmethod
    def _text(t: str) -> QLabel:
        return QLabel(t, objectName="muted", wordWrap=True)

    def _folder_row(self, value: str):
        e = QLineEdit(value)
        e.setMinimumWidth(260)
        b = QPushButton("Browse…")
        b.clicked.connect(lambda: e.setText(QFileDialog.getExistingDirectory(self, "Choose folder", e.text()) or e.text()))
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(e, 1)
        h.addWidget(b)
        return e, w

    # ---- pages ---------------------------------------------------------------------------------------------------------
    def _p_general(self) -> QWidget:
        self.view_mode = QComboBox()
        for label, v in (("Large grid", "grid"), ("Compact grid", "compact"), ("List", "list")):
            self.view_mode.addItem(label, v)
        self.view_mode.setCurrentIndex(max(0, self.view_mode.findData(self.s.view_mode)))
        self.thumb = QSlider(Qt.Horizontal, minimum=150, maximum=420, value=self.s.thumb_size)
        self.thumb.setFixedWidth(200)
        return self._stack(self._card([("Default view", "How assets are laid out when FabBridge starts.", self.view_mode),
                                       ("Thumbnail size", "The toolbar slider changes this instantly.", self.thumb)]),
                           self._text("These are applied the next time FabBridge starts."))

    def _p_library(self) -> QWidget:
        self.lib_dir = QLineEdit(self.s.library_dir, readOnly=True)
        self.lib_dir.setMinimumWidth(300)
        open_b = QPushButton("Open folder")
        open_b.clicked.connect(lambda: _open(self.s.library_dir))
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.lib_dir, 1)
        h.addWidget(open_b)
        self.lib_size = QLabel("Calculating…", objectName="muted")
        db = self.ctx.db
        self._run("libsize", lambda: db.storage_usage())
        return self._stack(self._card([("Library folder", "Provider downloads are never modified after they land.", w),
                                       ("Library size", "", self.lib_size)]),
                           self._text("Layout: Library/&lt;Provider&gt;/&lt;Type&gt;/&lt;asset&gt;/source/&lt;variant&gt;/… "
                                      "To move the library, copy the folder, then start FabBridge with the new location. Changing it here is "
                                      "intentionally not offered: a half-moved library is the one thing that can lose assets."))

    def _p_providers(self) -> QWidget:
        parts = [self._card([("Poly Haven", "Official public API, no account. CC0 assets. Catalogue cached for 12 hours.",
                              self._button("Clear catalogue cache", self.clear_cache) if self.clear_cache else QLabel(""))]),
                 self._card([("Fab", "No public download API: FabBridge reads listing metadata and downloads through your own browser "
                                     "(see Browser Integration).", QLabel(""))])]
        return self._stack(*parts)

    def _button(self, text, fn) -> QPushButton:
        b = QPushButton(text)
        b.clicked.connect(lambda: (fn(), b.setText("Done")))
        return b

    def _p_downloads(self) -> QWidget:
        self.max_dl = QSpinBox(minimum=1, maximum=8, value=self.s.max_downloads)
        self.max_dl.setButtonSymbols(QSpinBox.PlusMinus)
        self.max_dl.setFixedWidth(84)
        self.def_res = QComboBox()
        for r in ("1k", "2k", "4k", "8k"):
            self.def_res.addItem(r.upper(), r)
        self.def_res.setCurrentIndex(max(0, self.def_res.findData(self.s.default_resolution)))
        self.del_zip = QCheckBox()
        self.del_zip.setChecked(self.s.delete_archives_after_import)
        self.auto_imp = QCheckBox()
        self.auto_imp.setChecked(self.s.auto_import_after_download)
        self.scene_units = QComboBox()
        for label, val in (("Metres (Houdini default)", "m"), ("Centimetres", "cm"), ("Millimetres", "mm"), ("Feet", "ft"), ("Inches", "in")):
            self.scene_units.addItem(label, val)
        self.scene_units.setCurrentIndex(max(0, self.scene_units.findData(self.s.scene_units)))
        self.path_mode = QComboBox()
        for label, val in (("Absolute paths (this machine)", "absolute"), ("Environment variable (farm friendly)", "env"),
                           ("Relative to $HIP", "hip"), ("Relative to $JOB", "job")):
            self.path_mode.addItem(label, val)
        self.path_mode.setCurrentIndex(max(0, self.path_mode.findData(self.s.path_mode)))
        self.path_var = QLineEdit(self.s.path_var)
        self.cs_edits = {}
        for logical, label in (("srgb_texture", "Colour maps"), ("Raw", "Data maps"), ("lin_rec709", "Linear colour maps")):
            e = QLineEdit(self.s.colorspace_map.get(logical, ""))
            e.setPlaceholderText("automatic (from $OCIO)")
            self.cs_edits[logical] = e
        self.merge_batch = QCheckBox()
        self.merge_batch.setChecked(self.s.merge_batch)
        self.track_scene = QCheckBox()
        self.track_scene.setChecked(self.s.track_scene_state)
        self.watch, row = self._folder_row(self.s.watch_dir)
        return self._stack(self._card([("Import into Houdini automatically", "Send a finished download straight to the connected Houdini.", self.auto_imp),
                                       ("Scene units", "Imports are scaled to this unit using the file's own units (USD metersPerUnit; FBX/OBJ are centimetres).", self.scene_units),
                                       ("Paths written into scenes", "How library files are referenced on nodes. A variable or $HIP/$JOB path lets another machine or the render farm find the files.", self.path_mode),
                                       ("Path variable", "Used by the environment-variable mode, e.g. QUIXEL_LIB. Must point at the library root on every machine.", self.path_var),
                                       ("Colour space: colour maps", "OCIO name for base colour/emissive. Empty = found in the $OCIO config automatically.", self.cs_edits["srgb_texture"]),
                                       ("Colour space: data maps", "OCIO name for roughness, normal, AO, displacement, opacity, metalness.", self.cs_edits["Raw"]),
                                       ("Colour space: linear colour", "OCIO name for linear EXR/HDR colour maps.", self.cs_edits["lin_rec709"]),
                                       ("Merge batch imports", "Import selected connects the new Solaris nodes to one Merge LOP (they are always one undo step).", self.merge_batch),
                                       ("Track scene state", "The Import button returns when you delete an imported asset's nodes in Houdini.", self.track_scene),
                                       ("Delete downloaded zips after import", "Removes the .zip from your Downloads folder once the asset is in the library.", self.del_zip),
                                       ("Simultaneous downloads", "Applies after a restart.", self.max_dl),
                                       ("Preferred size", "Preselected when an asset offers several resolutions.", self.def_res)]),
                           self._card([("Browser download folder", "Archives you download from Fab in your browser are picked up here. Applies after a restart.", row)]))

    def _p_updates(self) -> QWidget:
        from .update_page import UpdatesPanel
        self.updates_panel = UpdatesPanel(self.ctx, lambda rows: self._card(rows), None, self)
        self.updates_panel.restart_requested.connect(lambda: self.restart_prompt.emit())
        return self.updates_panel

    def _p_houdini(self) -> QWidget:
        info = self.houdini_info()
        self.h_status = QLabel(info.get("text", "Houdini connection not running."), wordWrap=True)
        self.h_list = QPlainTextEdit(readOnly=True)
        self.h_list.setFixedHeight(120)
        if time.time() - _HOUDINI_CACHE["t"] < 120 and _HOUDINI_CACHE["text"]:      # the list rarely changes: no process per opening
            self.h_list.setPlainText(_HOUDINI_CACHE["text"])
        else:
            self.h_list.setPlainText("Looking for Houdini installs…")
            self._run("houdini_list", lambda: run_installer("--list"))
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        self.h_buttons = []
        for ver in ("21.0", "22.0"):
            b = QPushButton(f"Install into Houdini {ver}")
            b.clicked.connect(lambda _=False, v=ver: self._install(v))
            h.addWidget(b)
            self.h_buttons.append(b)
        return self._stack(self.h_status, self.h_list, row,
                           self._text("Installs the FabBridge package and the FabBridge shelf into your Houdini preferences folder "
                                      "(nothing is copied into the Houdini install itself)."))

    def _p_browser(self) -> QWidget:
        from .browser_page import BrowserApi, BrowserPage
        if self.browser_api is None:
            from ..backend import browser_integration as bi
            self.browser_api = BrowserApi(bi.Integration(browser=self.s.browser), lambda m, b=None: False, lambda: [])
        self.browser_page = BrowserPage(self.browser_api, self.s)
        return self.browser_page

    def _p_colour(self) -> QWidget:
        return self._text(
            "FabBridge does not change your OCIO configuration. Imported materials follow fixed, tested rules:<br><br>"
            "• Colour maps (base colour, emissive) are read as <b>sRGB texture</b>.<br>"
            "• Data maps (roughness, metallic, normal, displacement, AO, ORM/ARM) are read as <b>Raw</b>.<br>"
            "• HDRIs (EXR/HDR) are treated as linear Rec.709, which Karma converts to your rendering space.<br><br>"
            "Verified against Karma renders and PyOpenColorIO with the ACES 2.0 config; see documentation/phase5-usd-materialx.md. "
            "To use another config, set the OCIO environment variable before starting Houdini.")

    # ---- workers ---------------------------------------------------------------------------------------------------------
    def _run(self, name: str, fn) -> None:
        if name in self._running or self._closed:                 # never two of the same kind
            return
        self._running.add(name)
        self.pool.start(_Task(name, fn, self.bus))

    def _worker_done(self, name: str, res) -> None:
        self._running.discard(name)
        if self._closed:
            return
        if name == "libsize" and hasattr(self, "lib_size"):
            self.lib_size.setText(f"{res / 1e6:.1f} MB" if isinstance(res, (int, float)) else str(res))
        elif name in ("houdini_list", "houdini_install") and hasattr(self, "h_list"):
            if name == "houdini_list":
                _HOUDINI_CACHE.update(t=time.time(), text=str(res))
            else:
                _HOUDINI_CACHE.update(t=0.0, text="")
            self.h_list.setPlainText(str(res))
            for b in getattr(self, "h_buttons", []):
                b.setEnabled(True)

    def _install(self, ver: str) -> None:
        if "houdini_install" in self._running:
            return
        for b in self.h_buttons:
            b.setEnabled(False)
        self.h_list.setPlainText(f"Installing into Houdini {ver}…")
        self._run("houdini_install", lambda: run_installer("--houdini", ver))

    # ---- closing ---------------------------------------------------------------------------------------------------------
    def done(self, r):
        self._closed = True
        bp = getattr(self, "browser_page", None)
        if bp is not None:
            bp.shutdown()
        up = getattr(self, "updates_panel", None)
        if up is not None:
            up.close_panel()
        self.pool.waitForDone(3000)
        super().done(r)

    def _save(self):
        s = self.s
        s.view_mode = self.view_mode.currentData()
        s.thumb_size = self.thumb.value()
        s.max_downloads = self.max_dl.value()
        s.default_resolution = self.def_res.currentData()
        s.auto_import_after_download = self.auto_imp.isChecked()
        s.track_scene_state = self.track_scene.isChecked()
        s.merge_batch = self.merge_batch.isChecked()
        s.colorspace_map = {k: e.text().strip() for k, e in self.cs_edits.items() if e.text().strip()}
        s.scene_units = self.scene_units.currentData() or "m"
        s.path_mode = self.path_mode.currentData() or "absolute"
        s.path_var = (self.path_var.text().strip().lstrip("$") or "QUIXEL_LIB")
        s.delete_archives_after_import = self.del_zip.isChecked()
        s.watch_dir = self.watch.text().strip() or s.watch_dir
        if hasattr(self, "browser_page"):
            s.browser = self.browser_page.selected()
        if hasattr(self, "updates_panel"):
            for k, v in self.updates_panel.values().items():
                setattr(s, k, v)
        try:
            save_settings(s)
        except OSError as exc:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Settings not saved", f"Could not write the settings file:\n{exc}")
            return
        self.saved.emit()
        self.accept()
