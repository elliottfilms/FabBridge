"""Collapsible bottom panel: the download manager (live progress, controls) and the activity queue."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar, QPushButton, QScrollArea,
                               QTabWidget, QToolButton, QVBoxLayout, QWidget)

from ..backend.downloads.manager import CANCELLED, DONE, FAILED, PAUSED, QUEUED, RUNNING, TaskView
from . import icons, theme
from .activity import ActivityPanel
from .info_panel import fmt_size

STATE_TEXT = {QUEUED: "Queued", RUNNING: "Downloading", PAUSED: "Paused", DONE: "Completed", FAILED: "Failed", CANCELLED: "Cancelled"}


def fmt_eta(s: float | None) -> str:
    if s is None:
        return ""
    s = int(s)
    if s < 60:
        return f"{s}s left"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s left"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m left"


class DownloadRow(QWidget):
    action = Signal(str, str)                    # task id, action name

    def __init__(self, view: TaskView):
        super().__init__()
        self.tid = view.id
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 12, 8)
        lay.setSpacing(12)
        self.thumb = QLabel(alignment=Qt.AlignCenter)
        self.thumb.setFixedSize(44, 44)
        self.thumb.setStyleSheet(f"background:{theme.BG2};border-radius:6px;")
        lay.addWidget(self.thumb)
        mid = QVBoxLayout()
        mid.setSpacing(5)
        top = QHBoxLayout()
        self.name = QLabel(objectName="h2")
        self.state = QLabel()
        top.addWidget(self.name, 1)
        top.addWidget(self.state)
        mid.addLayout(top)
        self.bar = QProgressBar(textVisible=False, maximum=1000)
        mid.addWidget(self.bar)
        self.info = QLabel(objectName="muted")
        mid.addWidget(self.info)
        lay.addLayout(mid, 1)
        self.buttons: dict[str, QToolButton] = {}
        for key, ic, tip in (("focus", "external", "Show the Fab tab in Chrome"), ("pause", "pause", "Pause"), ("resume", "play", "Resume"), ("retry", "retry", "Retry"),
                             ("cancel", "close", "Cancel"), ("reveal", "folder_open", "Show files"), ("remove", "trash", "Remove from list")):
            b = QToolButton(toolTip=tip, iconSize=QSize(16, 16))
            b.setIcon(icons.icon(ic))
            b.clicked.connect(lambda _=False, k=key: self.action.emit(self.tid, k))
            self.buttons[key] = b
            lay.addWidget(b)
        self.update_view(view)

    def set_thumb(self, pm) -> None:
        if pm is not None and not pm.isNull():
            self.thumb.setPixmap(pm.scaled(44, 44, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation).copy(0, 0, 44, 44))

    def update_view(self, v: TaskView) -> None:
        self.name.setText(v.label)
        col = {RUNNING: theme.ACCENT, DONE: theme.OK, FAILED: theme.BAD, PAUSED: theme.WARN}.get(v.state, theme.MUTED)
        needs = "needs_user" in (v.notes or [])
        label = "Action needed in Chrome" if needs else STATE_TEXT.get(v.state, v.state)
        self.state.setText(f"<span style='color:{col}'>●</span> {label}")
        busy = v.state == RUNNING and not v.total_bytes            # e.g. waiting on Chrome / Fab: no byte count yet
        self.bar.setMaximum(0 if busy else 1000)
        self.bar.setValue(0 if busy else int(v.fraction * 1000))
        self.bar.setProperty("state", {DONE: "done", FAILED: "failed", PAUSED: "paused"}.get(v.state, ""))
        self.bar.style().unpolish(self.bar)
        self.bar.style().polish(self.bar)
        bits = []
        if v.state == FAILED:
            bits.append(v.error or "failed")
        else:
            total = fmt_size(v.total_bytes) if v.total_bytes else "?"
            bits.append(f"{fmt_size(v.done_bytes)} of {total}")
            if v.files_total > 1:
                bits.append(f"file {min(v.files_done + 1, v.files_total)}/{v.files_total}")
            if v.state == RUNNING:
                if v.speed:
                    bits.append(f"{fmt_size(v.speed)}/s")
                eta = fmt_eta(v.eta)
                if eta:
                    bits.append(eta)
        self.info.setText("  ·  ".join(bits))
        self.info.setToolTip(v.error or v.current or "")
        if v.state == RUNNING and not v.total_bytes and v.current:
            self.info.setText(v.current)
        elif needs and v.current:
            self.info.setText(v.current)
        s = v.state
        browser = "browser" in (v.notes or [])
        vis = {"focus": browser and s in (RUNNING, PAUSED) and (needs or s == RUNNING), "pause": (s == RUNNING or s == QUEUED) and not browser, "resume": s == PAUSED and not browser, "retry": s in (FAILED, CANCELLED),
               "cancel": s in (RUNNING, QUEUED, PAUSED), "reveal": s == DONE, "remove": s in (DONE, FAILED, CANCELLED)}
        for k, b in self.buttons.items():
            b.setVisible(vis[k])


class DownloadsList(QWidget):
    action = Signal(str, str)
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget(frameShape=QListWidget.NoFrame, selectionMode=QListWidget.NoSelection)
        self.list.setStyleSheet("QListWidget{border:none;background:transparent;}"
                                f"QListWidget::item{{border-bottom:1px solid {theme.BORDER};}}")
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        lay.addWidget(self.list)
        self.empty = QLabel("No downloads yet. Pick an asset and press Download.", objectName="empty", alignment=Qt.AlignCenter)
        lay.addWidget(self.empty)
        self.rows: dict[str, tuple[QListWidgetItem, DownloadRow]] = {}
        self.views: dict[str, TaskView] = {}
        self._sync()

    def update_task(self, v: TaskView) -> None:
        self.views[v.id] = v
        if v.id in self.rows:
            self.rows[v.id][1].update_view(v)
        else:
            row = DownloadRow(v)
            row.action.connect(self.action.emit)
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 74))
            self.list.insertItem(0, it)
            self.list.setItemWidget(it, row)
            self.rows[v.id] = (it, row)
        self._sync()
        self.changed.emit()

    def set_thumb(self, tid: str, pm) -> None:
        pair = self.rows.get(tid)
        if pair:
            pair[1].set_thumb(pm)

    def overall(self) -> float | None:
        """Combined progress of everything still downloading (None when nothing is active)."""
        act = [v for v in self.views.values() if v.state in (RUNNING, QUEUED)]
        total = sum(v.total_bytes for v in act)
        return None if not act or not total else min(1.0, sum(v.done_bytes for v in act) / total)

    def remove_task(self, tid: str) -> None:
        pair = self.rows.pop(tid, None)
        self.views.pop(tid, None)
        if pair:
            self.list.takeItem(self.list.row(pair[0]))
        self._sync()
        self.changed.emit()

    def _sync(self) -> None:
        self.empty.setVisible(not self.rows)
        self.list.setVisible(bool(self.rows))

    def counts(self) -> dict:
        c = {"active": 0, "queued": 0, "paused": 0, "done": 0, "failed": 0}
        for v in self.views.values():
            if v.state == RUNNING:
                c["active"] += 1
            elif v.state == QUEUED:
                c["queued"] += 1
            elif v.state == PAUSED:
                c["paused"] += 1
            elif v.state == DONE:
                c["done"] += 1
            elif v.state in (FAILED, CANCELLED):
                c["failed"] += 1
        return c

    def speed(self) -> float:
        return sum(v.speed for v in self.views.values() if v.state == RUNNING)

    def summary(self) -> str:
        c = self.counts()
        if c["active"] + c["queued"]:
            sp = self.speed()
            return f"{c['active']} downloading" + (f" · {c['queued']} queued" if c["queued"] else "") + (f" · {fmt_size(sp)}/s" if sp else "")
        if c["paused"]:
            return f"{c['paused']} paused"
        return "Downloads idle" if not c["failed"] else f"{c['failed']} failed"


class BottomPanel(QWidget):
    """Header bar (always visible, click to expand) over a tab area (Downloads / Activity)."""
    toggled = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("bottomPanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.header = QWidget(objectName="bottomHeader")
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(14, 4, 10, 4)
        self.toggle = QPushButton(objectName="flat")
        self.toggle.setIcon(icons.icon("chevron_up"))
        self.toggle.clicked.connect(lambda: self.set_expanded(not self.expanded))
        self.title = QLabel("Downloads", objectName="h2")
        self.summary = QLabel("Downloads idle", objectName="muted")
        self.overall = QProgressBar(textVisible=False, maximum=1000, fixedWidth=120, fixedHeight=6)
        self.overall.hide()
        self.failed_badge = QLabel(objectName="chip")
        self.failed_badge.setStyleSheet(f"color:{theme.BAD};")
        self.failed_badge.hide()
        self.tab_dl = QPushButton("Downloads", objectName="flat")
        self.tab_act = QPushButton("Activity", objectName="flat")
        self.tab_dl.clicked.connect(lambda: self.show_tab(0))
        self.tab_act.clicked.connect(lambda: self.show_tab(1))
        self.clear_btn = QPushButton("Clear finished", objectName="flat")
        hl.addWidget(self.toggle)
        hl.addWidget(self.tab_dl)
        hl.addWidget(self.tab_act)
        hl.addSpacing(12)
        hl.addWidget(self.summary, 1)
        hl.addWidget(self.failed_badge)
        hl.addWidget(self.overall)
        hl.addWidget(self.clear_btn)
        lay.addWidget(self.header)
        self.body = QTabWidget()
        self.body.tabBar().hide()
        self.downloads = DownloadsList()
        self.activity = ActivityPanel()
        self.body.addTab(self.downloads, "Downloads")
        self.body.addTab(self.activity, "Activity")
        self.body.setFixedHeight(210)
        lay.addWidget(self.body)
        self.expanded = False
        self.body.hide()
        self.downloads.changed.connect(self.refresh_summary)
        self.activity.changed.connect(self.refresh_summary)
        self.clear_btn.clicked.connect(self._clear)
        self.show_tab(0)

    def _clear(self) -> None:
        if self.body.currentIndex() == 0:
            for tid in [t for t, v in self.downloads.views.items() if v.state in (DONE, FAILED, CANCELLED)]:
                self.downloads.action.emit(tid, "remove")
        else:
            self.activity.clear_finished()

    def show_tab(self, i: int, expand: bool = False) -> None:
        self.body.setCurrentIndex(i)
        for b, on in ((self.tab_dl, i == 0), (self.tab_act, i == 1)):
            b.setStyleSheet(f"color:{theme.TEXT if on else theme.MUTED};font-weight:{600 if on else 400};")
        if expand:
            self.set_expanded(True)

    def set_expanded(self, on: bool) -> None:
        self.expanded = on
        self.body.setVisible(on)
        self.toggle.setIcon(icons.icon("chevron_down" if on else "chevron_up"))
        self.toggled.emit(on)

    def refresh_summary(self) -> None:
        d = self.downloads.summary()
        c = self.activity.counts()
        busy = c["running"] + c["queued"]
        extra = f"  ·  Activity: {busy} in progress" + (f", {c['failed']} failed" if c["failed"] else "") if (busy or c["failed"]) else ""
        self.summary.setText(d + extra)
        f = self.downloads.counts()["failed"]
        self.failed_badge.setVisible(bool(f))
        self.failed_badge.setText(f"{f} failed")
        o = self.downloads.overall()
        self.overall.setVisible(o is not None)
        if o is not None:
            self.overall.setValue(int(o * 1000))
