"""One dialog for a whole batch of downloads: pick the quality once, optionally override single assets."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHeaderView, QLabel, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from ..backend.batch import BEST, DEFAULT_QUALITY, TIERS


def quality_items() -> list[tuple[str, str]]:
    return [("Best available", BEST)] + [(label, name) for label, _v, name in reversed(TIERS)]


class BatchDialog(QDialog):
    """``exec()`` then read ``default_quality`` and ``overrides`` ({card key: quality}); only changed rows are overrides."""

    def __init__(self, cards: list, last_quality: str = DEFAULT_QUALITY, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Download {len(cards)} assets")
        self.setMinimumWidth(560)
        self.cards = cards
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(QLabel(f"<b>Download {len(cards)} assets</b>"))
        self.default = QComboBox()
        for label, val in quality_items():
            self.default.addItem(label, val)
        self.default.setCurrentIndex(max(0, self.default.findData(last_quality)))
        row = QLabel("Quality for all assets (asked once). If an asset does not offer it, the nearest lower quality is used and "
                     "the summary says so.")
        row.setWordWrap(True)
        row.setObjectName("muted")
        lay.addWidget(row)
        lay.addWidget(self.default)
        self.table = QTableWidget(len(cards), 3)
        self.table.setHorizontalHeaderLabels(["Asset", "Source", "Quality"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.combos: list[QComboBox] = []
        for i, c in enumerate(cards):
            self.table.setItem(i, 0, QTableWidgetItem(c.title))
            self.table.setItem(i, 1, QTableWidgetItem(c.provider))
            cb = QComboBox()
            cb.addItem("Same as above", "")
            for label, val in quality_items():
                cb.addItem(label, val)
            self.table.setCellWidget(i, 2, cb)
            self.combos.append(cb)
        self.table.setMinimumHeight(min(320, 40 + 32 * len(cards)))
        lay.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Download")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    @property
    def default_quality(self) -> str:
        return self.default.currentData() or DEFAULT_QUALITY

    @property
    def overrides(self) -> dict[str, str]:
        return {c.key: cb.currentData() for c, cb in zip(self.cards, self.combos) if cb.currentData()}
