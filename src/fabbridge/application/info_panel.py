"""Right-hand info panel. Adapts to the selected asset: catalogue entry, downloaded library asset or both.

It only shows what is actually known: empty fields are hidden, type-specific sections (models / materials / HDRIs)
appear only for that type, and download / import controls appear only when the action is real.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from ..backend.houdini_bridge.payload import importable
from . import icons, states, theme
from ..backend.providers.formats import FormatChoice, choose_format, houdini_readable
from .cards import PROVIDER_NAME, TYPE_LABEL, Card

ROLE_NAMES = {"base_color": "Base colour", "roughness": "Roughness", "metallic": "Metallic", "normal": "Normal",
              "displacement": "Displacement", "ao": "AO", "opacity": "Opacity", "emissive": "Emissive",
              "specular": "Specular", "packed": "Packed (ORM/ARM)", "unknown": "Unclassified"}


def fmt_size(n: int | float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def res_label(r: str) -> str:
    return r.upper() if r else r


class NoteLabel(QLabel):
    """A status line that can never take over the panel: long messages are cut to a few lines and the full text is the tooltip."""
    LIMIT = 190

    def setText(self, text: str) -> None:
        text = text or ""
        super().setText(text if len(text) <= self.LIMIT else text[: self.LIMIT - 1].rstrip() + "…")
        self.setToolTip(text if len(text) > self.LIMIT else "")


class InfoPanel(QWidget):
    download_requested = Signal(object, dict)           # Card, choice {resolution, format}
    open_source_requested = Signal(object)
    favourite_toggled = Signal(object)
    import_requested = Signal(int, str, dict)           # library asset id, Houdini session id, options
    advanced_requested = Signal()
    delete_requested = Signal(int)
    link_requested = Signal(int)
    tags_changed = Signal(int, str)
    collection_requested = Signal(int, str)
    reveal_requested = Signal(object)
    mark_owned_requested = Signal(object)
    publisher_requested = Signal(object)
    auto_import_toggled = Signal(bool)
    browser_download_requested = Signal(object)
    browser_manual_requested = Signal(object)
    browser_cancel_requested = Signal(str)
    browser_option_selected = Signal(str, str, str)          # card key, "format" | "option", value

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("infoPanel")
        self.setMinimumWidth(360)
        self.setMaximumWidth(440)
        self._card: Card | None = None
        self._asset: dict | None = None
        self._variants: list[dict] = []
        self._sessions: list[dict] = []
        self._extras: dict = {}
        self._active_seen = 0.0
        self._user_picked = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        body = QWidget(objectName="infoBody")
        self.scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        self.empty = QLabel("Select an asset to see its details.", objectName="empty", alignment=Qt.AlignCenter, wordWrap=True)
        outer.addWidget(self.empty)

        self.preview = QLabel(alignment=Qt.AlignCenter)
        self.preview.setMinimumHeight(200)
        self.preview.setMaximumHeight(280)
        self.preview.setStyleSheet(f"background:{theme.BG2};border-radius:10px;color:{theme.MUTED};")
        lay.addWidget(self.preview)
        head = QHBoxLayout()
        self.title = QLabel(wordWrap=True, objectName="h1")
        self.fav = QPushButton(objectName="flat", toolTip="Favourite")
        self.fav.setFixedSize(34, 34)
        self.fav.clicked.connect(lambda: self._card and self.favourite_toggled.emit(self._card))
        head.addWidget(self.title, 1)
        head.addWidget(self.fav, 0, Qt.AlignTop)
        lay.addLayout(head)
        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.chip_provider = QLabel(objectName="chip")
        self.chip_type = QLabel(objectName="chip")
        self.chip_status = QLabel(objectName="chip")
        for c in (self.chip_provider, self.chip_type, self.chip_status):
            chips.addWidget(c)
        chips.addStretch(1)
        lay.addLayout(chips)

        # ---- download / source section
        self.dl_box = QWidget()
        d = QVBoxLayout(self.dl_box)
        d.setContentsMargins(0, 0, 0, 0)
        d.setSpacing(8)
        row = QHBoxLayout()
        self.res_dl = QComboBox()
        self.fmt_dl = QComboBox()
        self.res_dl.currentIndexChanged.connect(self._res_changed)
        self.fmt_dl.currentIndexChanged.connect(self._update_size)
        row.addWidget(self.res_dl, 1)
        row.addWidget(self.fmt_dl, 1)
        d.addLayout(row)
        self.fmt_note = NoteLabel(objectName="muted", wordWrap=True)           # which format FabBridge picked for Houdini, and why
        d.addWidget(self.fmt_note)
        self.fmt_all = QCheckBox("Choose the format myself (show all formats)")
        self.fmt_all.toggled.connect(self._res_changed)
        d.addWidget(self.fmt_all)
        self.dl_size = QLabel(objectName="muted")
        d.addWidget(self.dl_size)
        self.download_btn = QPushButton("Download", objectName="primary")
        self.download_btn.setIcon(icons.icon("download", "#0b1a2b", "#0b1a2b"))
        self.download_btn.clicked.connect(self._emit_download)
        d.addWidget(self.download_btn)
        self.dl_progress = QProgressBar(textVisible=False, maximum=1000)
        self.dl_progress.hide()
        d.addWidget(self.dl_progress)
        self.auto_import = QCheckBox("Import into Houdini when the download finishes")
        self.auto_import.setToolTip("Off by default. When on, a finished download is sent to the selected Houdini session at once.")
        self.auto_import.toggled.connect(self.auto_import_toggled.emit)
        d.addWidget(self.auto_import)
        self.dl_note = NoteLabel(objectName="muted", wordWrap=True)
        d.addWidget(self.dl_note)
        self.done_label = QLabel("<span style='color:%s'>✓</span>&nbsp;In your library and ready to import" % theme.OK)
        self.done_label.hide()
        lay.addWidget(self.done_label)
        self.more_btn = QPushButton("Download another size or format…", objectName="flat")
        self.more_btn.clicked.connect(lambda: (self.dl_box.show(), self.more_btn.hide()))
        lay.addWidget(self.more_btn)
        self.more_btn.hide()
        lay.addWidget(self.dl_box)
        # ---- Fab: download through the user's own Chrome (extension + native host); no credentials involved
        self.browser_box = QWidget()
        bx = QVBoxLayout(self.browser_box)
        bx.setContentsMargins(0, 0, 0, 0)
        bx.setSpacing(8)
        self.browser_btn = QPushButton("Download in Chrome", objectName="primary")
        self.browser_btn.setIcon(icons.icon("download", "#0b1a2b", "#0b1a2b"))
        self.browser_btn.setToolTip("FabBridge opens this listing in Chrome, picks the best Houdini format and downloads it "
                                    "through Fab's own page, in your signed-in browser.")
        self.browser_btn.clicked.connect(lambda: self._card and self.browser_download_requested.emit(self._card))
        # the options Fab's panel offered, read by the extension: the user chooses here, never in Chrome
        self.opt_box = QFrame(objectName="card")
        ob = QVBoxLayout(self.opt_box)
        ob.setContentsMargins(12, 10, 12, 10)
        ob.setSpacing(6)
        self.opt_hint = QLabel(objectName="muted", wordWrap=True)
        ob.addWidget(self.opt_hint)
        ob.addWidget(QLabel("Format", objectName="sectionTitle"))
        self.opt_format = QComboBox()
        self.opt_format.activated.connect(lambda _i: self._card and self.browser_option_selected.emit(self._card.key, "format", self.opt_format.currentData()))
        ob.addWidget(self.opt_format)
        ob.addWidget(QLabel("Quality", objectName="sectionTitle"))
        self.opt_quality = QComboBox()
        self.opt_quality.activated.connect(lambda _i: self._card and self.browser_option_selected.emit(self._card.key, "option", self.opt_quality.currentData()))
        ob.addWidget(self.opt_quality)
        self.opt_summary = QLabel(objectName="secondary", wordWrap=True)
        ob.addWidget(self.opt_summary)
        self.opt_box.hide()
        bx.addWidget(self.opt_box)
        bx.addWidget(self.browser_btn)
        self.browser_bar = QProgressBar(textVisible=False, maximum=1000)
        self.browser_bar.hide()
        bx.addWidget(self.browser_bar)
        self.browser_status = NoteLabel(objectName="muted", wordWrap=True)
        bx.addWidget(self.browser_status)
        brow = QHBoxLayout()
        self.browser_manual = QPushButton("Choose downloaded file…")
        self.browser_manual.setToolTip("If the automatic download did not work: download on Fab yourself, then point FabBridge at the file.")
        self.browser_manual.clicked.connect(lambda: self._card and self.browser_manual_requested.emit(self._card))
        self.browser_cancel = QPushButton("Cancel", objectName="flat")
        self.browser_cancel.clicked.connect(lambda: self._card and self.browser_cancel_requested.emit(self._card.key))
        brow.addWidget(self.browser_manual, 1)
        brow.addWidget(self.browser_cancel)
        bx.addLayout(brow)
        self.browser_box.hide()
        lay.addWidget(self.browser_box)
        self.source_btn = QPushButton("Open source listing")
        self.source_btn.setIcon(icons.icon("external"))
        self.source_btn.clicked.connect(lambda: self._card and self.open_source_requested.emit(self._card))
        self.owned_btn = QPushButton("I have this in my Fab library")
        self.owned_btn.setToolTip("Mark this listing as owned. This is your own note: FabBridge cannot read your Fab library.")
        self.owned_btn.clicked.connect(lambda: self._card and self.mark_owned_requested.emit(self._card))
        self.publisher_btn = QPushButton("More from this publisher")
        self.publisher_btn.clicked.connect(lambda: self._card and self.publisher_requested.emit(self._card))
        lay.addWidget(self.source_btn)
        lay.addWidget(self.publisher_btn)
        lay.addWidget(self.owned_btn)

        # ---- facts
        self.desc = QLabel(wordWrap=True)
        self.desc.setStyleSheet(f"color:{theme.TEXT2};")
        lay.addWidget(self.desc)
        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignLeft)
        self.form.setHorizontalSpacing(14)
        self.form.setVerticalSpacing(7)
        self.rows: dict[str, tuple[QLabel, QLabel]] = {}
        for key, label in (("author", "Author"), ("houdini", "Houdini"), ("category", "Category"), ("license", "Licence"), ("published", "Published"),
                           ("polycount", "Polycount"), ("dimensions", "Dimensions"), ("formats", "Formats"),
                           ("resolutions", "Resolutions"), ("textures", "Textures"), ("hdri", "Environment"),
                           ("lods", "LODs"), ("tags", "Tags"), ("size", "Size on disk"), ("state", "Download"),
                           ("component", "USD component"), ("collections", "Collections"), ("path", "Location")):
            k = QLabel(label, objectName="muted")
            k.setAlignment(Qt.AlignTop)
            v = QLabel(wordWrap=True, textInteractionFlags=Qt.TextBrowserInteraction, openExternalLinks=True)
            self.form.addRow(k, v)
            self.rows[key] = (k, v)
        lay.addLayout(self.form)
        self.attribution = QLabel(objectName="muted", wordWrap=True, openExternalLinks=True)
        lay.addWidget(self.attribution)

        # ---- library organisation
        self.org = QWidget()
        o = QVBoxLayout(self.org)
        o.setContentsMargins(0, 0, 0, 0)
        o.setSpacing(8)
        self.tags = QLineEdit(placeholderText="Tags (comma separated), Enter to save")
        self.tags.returnPressed.connect(lambda: self._asset and self.tags_changed.emit(self._asset["id"], self.tags.text()))
        o.addWidget(self.tags)
        crow = QHBoxLayout()
        self.coll = QComboBox(editable=True)
        self.coll.lineEdit().setPlaceholderText("Add to collection…")
        add = QPushButton("Add")
        add.clicked.connect(lambda: self._asset and self.coll.currentText().strip()
                            and self.collection_requested.emit(self._asset["id"], self.coll.currentText().strip()))
        crow.addWidget(self.coll, 1)
        crow.addWidget(add)
        o.addLayout(crow)
        lay.addWidget(self.org)

        # ---- Houdini import (local assets only)
        self.houdini_box = QWidget()
        h = QVBoxLayout(self.houdini_box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(QLabel("HOUDINI", objectName="sectionTitle"))
        self.session_combo = QComboBox()
        self.target_combo = QComboBox()
        self.target_combo.addItem("Solaris component (USD + MaterialX)", "component")
        self.target_combo.addItem("Solaris geometry only", "stage")
        self.target_combo.addItem("Geometry in /obj", "obj")
        self.res_combo = QComboBox()
        self.res_combo.addItem("Best textures", None)
        for label, px in (("Up to 4K", 4096), ("Up to 2K", 2048), ("Up to 1K", 1024)):
            self.res_combo.addItem(label, px)
        self.disp_check = QCheckBox("Displacement", checked=True)
        self.disp_check.setToolTip("Include the displacement map. Karma XPU has limited displacement support.")
        h.addWidget(self.session_combo)
        self.opts_box = QWidget()
        ob = QVBoxLayout(self.opts_box)
        ob.setContentsMargins(0, 0, 0, 0)
        ob.setSpacing(8)
        ob.addWidget(self.target_combo)
        orow = QHBoxLayout()
        orow.addWidget(self.res_combo, 1)
        orow.addWidget(self.disp_check)
        self.opt_row = QWidget()
        self.opt_row.setLayout(orow)
        orow.setContentsMargins(0, 0, 0, 0)
        ob.addWidget(self.opt_row)
        self.hdri_note = QLabel("Becomes an environment light (dome) in Solaris with exposure, rotation and intensity controls.",
                                objectName="muted", wordWrap=True)
        ob.addWidget(self.hdri_note)
        self.target_combo.currentIndexChanged.connect(self._sync_options)
        self.session_combo.activated.connect(lambda _: setattr(self, "_user_picked", True))   # a real click, not code
        self.session_combo.currentIndexChanged.connect(lambda _: self._update_import())
        self.import_btn = QPushButton("Import into Houdini", objectName="primary")
        self.import_btn.clicked.connect(self._emit_import)
        adv = QPushButton("Options…", toolTip="LODs, material variants, displacement scale, Asset Gallery…")
        adv.clicked.connect(self.advanced_requested.emit)
        irow = QHBoxLayout()
        irow.addWidget(self.import_btn, 1)
        irow.addWidget(adv)
        h.insertLayout(1, irow)                              # session, then the Import button; options stay folded away
        self.opts_btn = QPushButton("Import options", objectName="flat")
        self.opts_btn.setIcon(icons.icon("chevron_right"))
        self.opts_btn.clicked.connect(lambda: (self.opts_box.setVisible(not self.opts_box.isVisible()),
                                               self.opts_btn.setIcon(icons.icon("chevron_down" if self.opts_box.isVisible() else "chevron_right"))))
        h.addWidget(self.opts_btn)
        h.addWidget(self.opts_box)
        self.opts_box.hide()
        lay.insertWidget(lay.indexOf(self.done_label) + 1, self.houdini_box)    # right under the status, not at the bottom

        # ---- housekeeping actions
        self.tools = QWidget()
        t = QHBoxLayout(self.tools)
        t.setContentsMargins(0, 0, 0, 0)
        self.reveal_btn = QPushButton("Show in folder")
        self.reveal_btn.clicked.connect(lambda: self._asset and self.reveal_requested.emit(self._asset))
        self.link_btn = QPushButton("Link Fab listing…")
        self.link_btn.clicked.connect(lambda: self._asset and self.link_requested.emit(self._asset["id"]))
        self.delete_btn = QPushButton("Delete…", objectName="danger")
        self.delete_btn.clicked.connect(lambda: self._asset and self.delete_requested.emit(self._asset["id"]))
        for b in (self.reveal_btn, self.link_btn, self.delete_btn):
            t.addWidget(b)
        lay.addWidget(self.tools)
        lay.addStretch(1)
        self.clear()

    # ------------------------------------------------------------------ helpers
    def _row(self, key: str, value: str | None, tooltip: str = "") -> None:
        k, v = self.rows[key]
        show = bool(value)
        k.setVisible(show)
        v.setVisible(show)
        if show:
            v.setText(value)
            v.setToolTip(tooltip)

    def clear(self) -> None:
        self._card = self._asset = None
        self.scroll.hide()
        self.empty.show()

    # ------------------------------------------------------------------ Houdini controls (kept API)
    def set_sessions(self, sessions: list[dict]) -> None:
        keep = self.session_combo.currentData()
        self._sessions = sessions
        self.session_combo.blockSignals(True)
        self.session_combo.clear()
        for s in sessions:
            self.session_combo.addItem(s["name"], s["id"])
        i = self.session_combo.findData(keep)
        # With several Houdinis open, the one whose shelf tool was clicked last is the target, unless the user picked
        # another one in the list since.
        recent = max(sessions, key=lambda s: s.get("active_at") or 0, default=None)
        if recent and (recent.get("active_at") or 0) > self._active_seen and not self._user_picked:
            i = self.session_combo.findData(recent["id"])
        self._active_seen = max([self._active_seen] + [s.get("active_at") or 0 for s in sessions])
        self.session_combo.setCurrentIndex(i if i >= 0 else 0)
        self.session_combo.blockSignals(False)
        self._update_import()

    def _inv(self) -> dict:
        return ((self._asset or {}).get("meta") or {}).get("inventory", {})

    def _has_meshes(self) -> bool:
        return bool(self._inv().get("meshes"))

    def _is_hdri_only(self) -> bool:
        inv = self._inv()
        return bool(inv.get("hdris")) and not inv.get("meshes") and not inv.get("textures")

    def _sync_options(self) -> None:
        if not self._asset:
            return
        hdri = self._is_hdri_only()
        mesh = self._has_meshes()
        self.target_combo.setVisible(mesh)
        comp = (not mesh) or self.target_combo.currentData() == "component"
        self.opt_row.setVisible(not hdri)
        self.res_combo.setEnabled(comp)
        self.disp_check.setEnabled(comp)
        self.hdri_note.setVisible(hdri)

    def apply_defaults(self, d: dict) -> None:
        self.target_combo.setCurrentIndex(max(0, self.target_combo.findData(d.get("target", "component"))))
        self.res_combo.setCurrentIndex(max(0, self.res_combo.findData(d.get("max_resolution"))))
        self.disp_check.setChecked(bool(d.get("displacement", True)))
        self._extras = {k: d[k] for k in ("lods", "material_variants", "displacement_scale", "import_scale", "gallery") if k in d}

    def import_options(self) -> dict:
        opts = {"target": self.target_combo.currentData()}
        if self._asset and not self._has_meshes():
            opts["target"] = "hdri" if self._is_hdri_only() else "component"
        if opts["target"] == "component":
            x = self._extras
            if x.get("lods") == "best":
                opts["lods"] = "best"
            if x.get("material_variants") is False:
                opts["material_variants"] = False
            if x.get("displacement_scale") not in (None, 0.01):
                opts["displacement_scale"] = x["displacement_scale"]
            if x.get("import_scale") not in (None, 0.01):
                opts["import_scale"] = x["import_scale"]
            if x.get("gallery"):
                opts["gallery"] = True
            if self.res_combo.currentData():
                opts["max_resolution"] = self.res_combo.currentData()
            opts["displacement"] = self.disp_check.isChecked()
        return opts

    def _update_import(self) -> None:
        if not self._sessions:
            self.session_combo.setPlaceholderText("No Houdini connected")
            self.import_btn.setEnabled(False)
            self.import_btn.setToolTip("Open Houdini and press Connect on the FabBridge shelf")
            return
        ok, why = importable(self._asset) if self._asset else (False, "Select an asset first")
        self.import_btn.setEnabled(ok)
        self.import_btn.setToolTip(why or "Send this asset to the selected Houdini session")

    def _emit_import(self) -> None:
        if self._asset and self.session_combo.currentData():
            self.import_requested.emit(self._asset["id"], self.session_combo.currentData(), self.import_options())

    def set_collections(self, names: list[str]) -> None:
        cur = self.coll.currentText()
        self.coll.clear()
        self.coll.addItems(names)
        self.coll.setEditText(cur)

    # ------------------------------------------------------------------ download choices
    def set_variants(self, key: str, variants: list[dict] | None, error: str = "", preferred: str = "2k") -> None:
        """Real download choices from the provider; ignored if the selection moved on while they were loading."""
        if not self._card or self._card.key != key:
            return
        self._variants = variants or []
        self.res_dl.blockSignals(True)
        self.res_dl.clear()
        seen = []
        for v in self._variants:
            if v["resolution"] not in seen:
                seen.append(v["resolution"])
        for r in seen:
            self.res_dl.addItem(res_label(r), r)
        pref = self.res_dl.findData(preferred)
        self.res_dl.setCurrentIndex(pref if pref >= 0 else max(0, self.res_dl.count() - 1))
        self.res_dl.blockSignals(False)
        self._res_changed()
        self.dl_note.setText(error)
        self.dl_note.setVisible(bool(error))
        if not self._variants:
            self.download_btn.setEnabled(False)            # otherwise _res_changed decided (no usable format = disabled)
        self.res_dl.setVisible(bool(self._variants))

    def _res_changed(self, *_):
        res = self.res_dl.currentData()
        fmts = []
        for v in self._variants:
            if v["resolution"] == res and v.get("format") and v["format"] not in fmts:
                fmts.append(v["format"])
        geometry = bool(self._card and self._card.asset_type == "model")      # EXR/JPG/PNG are not 'geometry formats'
        choice = choose_format(fmts) if geometry else FormatChoice(fmts[0] if fmts else None, "the only kind of file for this asset",
                                                                   list(fmts))
        manual = self.fmt_all.isChecked() and geometry
        self.fmt_dl.blockSignals(True)
        self.fmt_dl.clear()
        if manual:                                         # every format, with the unusable ones marked as such
            for f in sorted(fmts, key=lambda f: (f not in choice.candidates, f)):
                tag = "" if houdini_readable(f) else "  (not importable into Houdini)"
                self.fmt_dl.addItem(f.upper() + ("  (recommended)" if f == choice.format else tag), f)
            self.fmt_note.setText("Manual choice: FabBridge will download exactly the format you pick.")
        else:                                              # automatic: only formats Houdini can read, best first
            for f in choice.candidates:
                self.fmt_dl.addItem(f.upper() + ("  (selected for Houdini)" if f == choice.format else ""), f)
            self.fmt_note.setText(("Selected for Houdini: " + choice.explain()) if choice.ok else choice.explain()) if fmts else None
        self.fmt_dl.setVisible(len(fmts) > 0)
        self.fmt_all.setVisible(len(fmts) > 0 and geometry)
        self.fmt_note.setVisible(len(fmts) > 0 and geometry)
        self.fmt_dl.blockSignals(False)
        if fmts and not manual and not choice.ok:
            self.download_btn.setEnabled(False)            # never download an unusable format silently
        elif self._variants:
            self.download_btn.setEnabled(True)
        self._update_size()

    def _update_size(self, *_):
        res, fmt = self.res_dl.currentData(), self.fmt_dl.currentData()
        size = next((v["size"] for v in self._variants if v["resolution"] == res and (fmt is None or v.get("format") == fmt)), 0)
        self.dl_size.setText(f"Download size ≈ {fmt_size(size)}" if size else "")

    def _emit_download(self) -> None:
        if self._card:
            choice = {}
            if self.res_dl.currentData():
                choice["resolution"] = self.res_dl.currentData()
            if self.fmt_dl.currentData():
                choice["format"] = self.fmt_dl.currentData()
            self.download_requested.emit(self._card, choice)

    def set_downloading(self, key: str, text: str | None) -> None:
        if self._card and self._card.key == key:
            self.download_btn.setEnabled(text is None and bool(self._variants))
            self.download_btn.setText(text or ("Download another size" if self._asset else "Download"))
            if text is None:
                self.dl_progress.hide()

    def set_browser(self, key: str, req) -> None:
        """Live state of a Fab download that goes through Chrome."""
        if not self._card or self._card.key != key:
            return
        busy = req.state in ("waiting_browser", "listing", "plan_sent", "downloading", "verifying", "registering")
        self.opt_box.setVisible(req.state == "choose")
        sel = None
        if req.state == "choose":
            sel = self._fill_options(req)
        self.browser_btn.setEnabled((not busy and req.state != "needs_user") and (req.state != "choose" or bool(sel and sel.get("usable"))))
        self.browser_btn.setText({"downloading": "Downloading…", "verifying": "Verifying…", "registering": "Adding to library…",
                                  "failed": "Try again in Chrome", "done": "Download in Chrome"}.get(req.state,
                                  "Working in Chrome…" if busy or req.state == "needs_user" else "Download in Chrome"))
        if req.state == "choose":
            self.browser_btn.setText(f"Download {sel['format']} · {sel['quality']} ({sel['size']})".replace(" ()", "").replace(" · )", ")") if sel else "Download")
        self.browser_bar.setVisible(req.state == "downloading" and req.fraction is not None)
        if req.fraction is not None:
            self.browser_bar.setValue(int(req.fraction * 1000))
        tone = {"failed": theme.BAD, "needs_user": theme.WARN, "done": theme.OK}.get(req.state, theme.TEXT2)
        self.browser_status.setText(f"<span style='color:{tone}'>{req.message}</span>")
        self.browser_cancel.setVisible(req.active)

    def _fill_options(self, req):
        """Show Fab's real options: formats (FBX recommended when offered), the qualities of the chosen format, sizes, filenames."""
        from ..backend.providers import fab_meta
        opts = req.options
        sel = next((o for o in opts if o["key"] == req.sel_key), None)
        fmts = fab_meta.formats_of(opts)
        best = fab_meta.default_format(opts)
        cur = sel["format"] if sel else (best or fmts[0])
        for w in (self.opt_format, self.opt_quality):
            w.blockSignals(True)
            w.clear()
        for f in fmts:
            usable = any(o["format"] == f and o["usable"] for o in opts)
            self.opt_format.addItem(f + (" · recommended for Houdini" if f == best else "" if usable else " · not for Houdini"), f)
            self.opt_format.model().item(self.opt_format.count() - 1).setEnabled(usable)
        self.opt_format.setCurrentIndex(max(0, self.opt_format.findData(cur)))
        for o in (x for x in opts if x["format"] == cur):
            label = (o["quality"] or "Download") + (" (original)" if o.get("original") else "") + "   ·   " + (o["size"] or "size unknown")
            if not o["usable"]:
                label += "   ·   " + (o["reason"] or "unavailable")
            self.opt_quality.addItem(label, o["key"])
            item = self.opt_quality.model().item(self.opt_quality.count() - 1)
            item.setEnabled(o["usable"])
            item.setToolTip(o.get("filename") or "")
        self.opt_quality.setCurrentIndex(max(0, self.opt_quality.findData(req.sel_key)))
        for w in (self.opt_format, self.opt_quality):
            w.blockSignals(False)
        self.opt_hint.setText(f"Fab offers {len(opts)} downloads in {len(fmts)} format{'s' if len(fmts) != 1 else ''}. "
                              + (f"{best} is preselected for Houdini; " if best else "") + "choose the quality, then press Download.")
        self.opt_summary.setText(("Selected: " + fab_meta.describe(sel)) if sel else "")
        return sel

    def set_progress(self, key: str, state: str, view=None) -> None:
        """Live state of this asset's download: queued / downloading / paused / processing / failed."""
        if not self._card or self._card.key != key:
            return
        self.dl_box.show()
        busy = state in ("queued", "downloading", "paused", "processing")
        self.dl_progress.setVisible(busy)
        if view is not None and state == "downloading":
            self.dl_progress.setValue(int(view.fraction * 1000))
        text = {"queued": "Queued…", "paused": "Paused", "processing": "Verifying and adding to the library…",
                "failed": "Retry download"}.get(state)
        if state == "downloading" and view is not None:
            text = f"Downloading {int(view.fraction * 100)}%" + (f" · {fmt_size(view.speed)}/s" if view.speed else "")
        self.download_btn.setText(text or "Download")
        self.download_btn.setEnabled(state == "failed" and bool(self._variants))
        if state == "failed" and view is not None:
            self.dl_note.setText(view.error or "The download failed.")
            self.dl_note.setVisible(True)
        chip = states.LABEL.get(state, state)
        self.chip_status.setText(f"<span style='color:{states.COLOR.get(state, theme.MUTED)}'>●</span>&nbsp;{chip}")

    # ------------------------------------------------------------------ show
    def show_card(self, card: Card, asset: dict | None = None, tags: list[str] | None = None,
                  pixmap: QPixmap | None = None, can_download: bool = False, attribution: str = "",
                  fab_state: str = "") -> None:
        """card: the selection; asset: the library row when downloaded; can_download: provider offers direct download."""
        self._card, self._asset = card, asset
        self.empty.hide()
        self.scroll.show()
        pa = card.provider_asset
        self.set_preview(pixmap)
        self.title.setText(card.title)
        self.fav.setIcon(icons.icon("heart_fill" if card.favourite else "heart", "#ff6b8b" if card.favourite else theme.TEXT2,
                                    "#ff6b8b" if card.favourite else theme.TEXT))
        pcol = theme.PROVIDER_COLORS.get(card.provider, theme.MUTED)
        self.chip_provider.setText(f"<span style='color:{pcol}'>●</span>&nbsp;{card.provider_name}")
        self.chip_type.setText(card.type_label)
        st = "ready" if (card.status == "downloaded" and self._sessions and asset is not None) else card.status
        scol = states.COLOR.get(st, theme.MUTED)
        label = states.LABEL.get(st, st) if st in states.IN_FLIGHT or st in ("failed", "import_failed", "missing", "ready") \
            else (fab_state or states.LABEL.get(st, st))
        self.chip_status.setText(f"<span style='color:{scol}'>●</span>&nbsp;{label}")

        downloaded = asset is not None
        # -- download / source controls
        fab_chrome = bool(card.provider == "fab" and pa is not None and not downloaded
                          and pa.extra.get("houdini") != "incompatible")
        self.browser_box.setVisible(fab_chrome)
        self.browser_btn.setEnabled(True)
        self.browser_btn.setText("Download in Chrome")
        self.browser_bar.hide()
        self.browser_status.setText("")
        self.browser_cancel.hide()
        self.dl_box.setVisible(can_download and pa is not None and not downloaded)
        self.more_btn.setVisible(can_download and pa is not None and downloaded)
        self.done_label.setVisible(downloaded)
        self.dl_progress.hide()
        self._variants = []
        self.fmt_all.blockSignals(True)
        self.fmt_all.setChecked(False)
        self.fmt_all.blockSignals(False)
        self.res_dl.clear()
        self.fmt_dl.clear()
        self.dl_size.setText("")
        self.dl_note.setText("Loading available sizes…" if self.dl_box.isVisible() else "")
        self.dl_note.setVisible(self.dl_box.isVisible())
        self.download_btn.setEnabled(False)
        self.download_btn.setText("Download another size" if downloaded else "Download")
        url = (getattr(pa, "source_url", "") if pa else "") or (asset or {}).get("listing_url") or ""
        self.source_btn.setVisible(bool(url))
        self.source_btn.setText("Open on Fab" if card.provider == "fab" else "Open source listing")
        self.owned_btn.setVisible(card.provider == "fab" and not downloaded)

        # -- facts
        inv = (asset or {}).get("meta", {}).get("inventory", {}) if asset else {}
        meta = (asset or {}).get("meta") or {}
        pm = meta.get("provider_meta") or {}
        desc = (pa.description if pa else "") or pm.get("description") or ""
        self.desc.setText(desc)
        self.desc.setVisible(bool(desc))
        author = (pa.author if pa else "") or (asset or {}).get("publisher") or pm.get("author") or ""
        quixel = bool(pa and pa.extra.get("quixel"))
        self._row("author", author + ("  ·  Quixel Megascans" if quixel and "quixel" not in author.lower() else ""))
        self.publisher_btn.setVisible(bool(pa and pa.extra.get("seller_id")))
        rel, why = (pa.extra.get("houdini"), pa.extra.get("houdini_why")) if pa and pa.provider == "fab" else (None, "")
        lead = {"houdini": "Ready: ", "textures": "Texture set: ", "incompatible": "Not importable: ", "unknown": "Unknown: "}.get(rel)
        self._row("houdini", (lead + (why or "")) if lead else "")
        self._row("category", card.category.title() if card.category else "")
        self._row("license", (pa.license if pa else "") or (asset or {}).get("license") or pm.get("license") or "")
        pub = pa.date_published if pa else None
        self._row("published", time.strftime("%d %b %Y", time.gmtime(pub)) if pub else "")
        poly = (pa.polycount if pa else None) or pm.get("polycount")
        is_model = card.asset_type == "model"
        self._row("polycount", f"{poly:,}" if (poly and is_model) else "")
        dims = (pa.dimensions if pa else None) or pm.get("dimensions")
        self._row("dimensions", " × ".join(f"{d / 1000:.2f}" for d in dims) + " m" if (dims and is_model) else "")
        formats = (pa.formats if pa else None) or pm.get("formats") or inv.get("formats") or []
        self._row("formats", ", ".join(x.upper() for x in formats))
        ress = (pa.resolutions if pa else None) or pm.get("resolutions") or []
        self._row("resolutions", ", ".join(res_label(r) for r in ress))
        roles: dict[str, list[dict]] = {}
        for t in inv.get("textures", []):
            roles.setdefault(t["role"], []).append(t)
        if roles and card.asset_type in ("surface", "model", "decal", "plant", "other"):
            lines = []
            for role, items in roles.items():
                rs = sorted({t["resolution"] for t in items if t.get("resolution")})
                lines.append(f"<b>{ROLE_NAMES.get(role, role)}</b> · {items[0]['colorspace']}"
                             + (f" · {'/'.join(str(r) for r in rs)} px" if rs else ""))
            self._row("textures", "<br>".join(lines))
        else:
            self._row("textures", "")
        hd = inv.get("hdris") or []
        hnames = [Path(h["file"] if isinstance(h, dict) else h) for h in hd[:2]]
        self._row("hdri", ", ".join(p.suffix.lstrip(".").upper() + " · " + p.name for p in hnames))
        self._row("lods", ", ".join(f"LOD{n}" for n in inv.get("lods", [])) if inv.get("lods") else "")
        tl = tags if tags is not None else (pa.tags if pa else [])
        self._row("tags", ", ".join(tl[:14]))
        self._row("size", fmt_size((asset or {}).get("size_bytes") or 0) if downloaded else "")
        if downloaded:
            st = (asset["state"] or "").capitalize() + (f" · import: {asset['import_status']}" if asset["import_status"] != "none" else "")
        else:
            st = ""
        self._row("state", st)
        comps = meta.get("components") or []
        self._row("component", Path(comps[-1]).parent.name if comps else "", "\n".join(comps))
        self._row("collections", ", ".join((asset or {}).get("collections") or []))
        full = (asset or {}).get("local_path") or ""
        self._row("path", self.rows["path"][1].fontMetrics().elidedText(full, Qt.ElideMiddle, 190) if full else "", full)
        self.attribution.setText(attribution)
        self.attribution.setVisible(bool(attribution))

        # -- library / Houdini
        self.org.setVisible(downloaded)
        self.houdini_box.setVisible(downloaded)
        self.tools.setVisible(downloaded)
        self.link_btn.setVisible(downloaded and card.provider in ("fab", "local"))
        if downloaded:
            self.tags.setText(", ".join(tags or []))
            self._sync_options()
            self._update_import()

    def set_preview(self, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            ic = icons.pixmap(self._card.asset_type if self._card and self._card.asset_type in icons.SHAPES else "model", theme.MUTED, 48)
            self.preview.setPixmap(ic)
            return
        w = max(200, self.width() - 36)
        self.preview.setPixmap(pixmap.scaled(w, 300, Qt.KeepAspectRatio, Qt.SmoothTransformation))
