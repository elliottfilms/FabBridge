"""Activity queue: every import into the library and every Houdini job, with state, detail and retry.

Fab downloads themselves cannot be automated (no verified authenticated download path), so this is the real
"queue": things FabBridge is actually doing, what happened to each, and a one-click retry for failures.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import theme

STATES = ("queued", "running", "done", "failed")
COLORS = {"queued": theme.MUTED, "running": theme.ACCENT, "done": theme.OK, "failed": theme.BAD}


class ActivityPanel(QWidget):
    changed = Signal()                       # entry added or updated (the window shows the dock on first activity)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: dict[str, QTreeWidgetItem] = {}
        self._retry: dict[str, Callable[[], None]] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        self.tree = QTreeWidget(columnCount=3, rootIsDecorated=False, uniformRowHeights=True)
        self.tree.setHeaderLabels(["Task", "State", "Detail"])
        self.tree.setColumnWidth(0, 320)
        self.tree.setColumnWidth(1, 90)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        self.summary = QLabel("", objectName="muted")
        self.retry_btn = QPushButton("Retry failed")
        self.retry_btn.clicked.connect(self.retry_failed)
        self.clear_btn = QPushButton("Clear finished")
        self.clear_btn.clicked.connect(self.clear_finished)
        row.addWidget(self.summary, 1)
        row.addWidget(self.retry_btn)
        row.addWidget(self.clear_btn)
        lay.addLayout(row)
        self._refresh_summary()

    # -- API ------------------------------------------------------------
    def upsert(self, key: str, label: str, state: str, detail: str = "", retry: Callable[[], None] | None = None) -> None:
        assert state in STATES, state
        it = self.items.get(key)
        if it is None:
            it = QTreeWidgetItem([label, "", ""])
            self.items[key] = it
            self.tree.addTopLevelItem(it)
        it.setText(0, label)
        it.setText(1, state)
        it.setText(2, detail.replace("\n", " "))
        it.setToolTip(2, detail)
        it.setForeground(1, QBrush(QColor(COLORS[state])))
        it.setData(0, Qt.UserRole, state)
        if retry is not None:
            self._retry[key] = retry
        if state == "done":
            self._retry.pop(key, None)                 # nothing left to retry
        self.tree.scrollToItem(it)
        self._refresh_summary()
        self.changed.emit()

    def state_of(self, key: str) -> str | None:
        it = self.items.get(key)
        return it.data(0, Qt.UserRole) if it else None

    def counts(self) -> dict[str, int]:
        out = {s: 0 for s in STATES}
        for it in self.items.values():
            out[it.data(0, Qt.UserRole)] += 1
        return out

    def failed_keys(self) -> list[str]:
        return [k for k, it in self.items.items() if it.data(0, Qt.UserRole) == "failed" and k in self._retry]

    def retry_failed(self) -> int:
        keys = self.failed_keys()
        for k in keys:
            fn = self._retry.pop(k)
            self.remove(k)                    # the retry creates a fresh entry; keep the list honest
            fn()
        return len(keys)

    def clear_finished(self) -> None:
        for k in [k for k, it in self.items.items() if it.data(0, Qt.UserRole) == "done"]:
            self.remove(k)
        self._refresh_summary()

    def remove(self, key: str) -> None:
        it = self.items.pop(key, None)
        self._retry.pop(key, None)
        if it is not None:
            self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        c = self.counts() if hasattr(self, "items") else {s: 0 for s in STATES}
        self.summary.setText(f"{c['running'] + c['queued']} in progress · {c['done']} done · {c['failed']} failed")
        self.retry_btn.setEnabled(bool(self.failed_keys()))
        self.clear_btn.setEnabled(c["done"] > 0)
