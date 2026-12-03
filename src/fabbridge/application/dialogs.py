"""Settings and Diagnostics windows."""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QSlider, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from ..config import save_settings
from . import theme

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]
INSTALLER = ROOT / "houdini" / "package" / "install_package.py"


def _open(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


from .settings_dialog import SettingsDialog  # noqa: E402,F401  (moved to its own module)


# ---------------------------------------------------------------------------------------------- Diagnostics
class DiagnosticsDialog(QDialog):
    """Technical detail kept out of the main window: ports, paths, provider state and the tail of the log."""

    def __init__(self, collect, log_path: str, parent=None, extra=None):
        super().__init__(parent)
        self.collect, self.log_path, self.extra = collect, Path(log_path), extra or (lambda: "")
        self.setWindowTitle("FabBridge diagnostics")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setStyleSheet("font-family: Consolas, 'Cascadia Mono', monospace; font-size: 12px;")
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: self.text.selectAll() or self.text.copy())
        logb = QPushButton("Open log folder")
        logb.clicked.connect(lambda: _open(str(self.log_path.parent)))
        for b in (refresh, copy, logb):
            row.addWidget(b)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self.refresh()

    def refresh(self) -> None:
        lines = [f"{k:<22}{v}" for k, v in self.collect().items()]
        tail = ""
        try:
            tail = "\n".join(self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-120:])
        except OSError:
            tail = "(no log file yet)"
        self.text.setPlainText("\n".join(lines) + "\n\n" + self.extra() + "\n\n--- fabbridge.log (last lines) ---\n" + tail)
        self.text.verticalScrollBar().setValue(0)
