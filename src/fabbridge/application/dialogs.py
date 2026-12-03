"""Account, Settings and Diagnostics windows."""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QSlider, QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from ..backend.auth.epic import AuthError, EpicAuth
from ..config import save_settings
from . import theme

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[3]
INSTALLER = ROOT / "houdini" / "package" / "install_package.py"


def _open(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


# ------------------------------------------------------------------------------------------- Epic account
class _Connect(QThread):
    ok = Signal(object)
    fail = Signal(str)

    def __init__(self, auth: EpicAuth, parent=None):
        super().__init__(parent)
        self.auth = auth

    def run(self):
        try:
            self.ok.emit(self.auth.connect())
        except AuthError as exc:
            self.fail.emit(str(exc))
        except Exception as exc:
            log.exception("Epic sign-in crashed")
            self.fail.emit(f"Unexpected error: {exc}")


class AccountDialog(QDialog):
    changed = Signal()

    def __init__(self, auth: EpicAuth, parent=None, open_settings=None):
        super().__init__(parent)
        self.auth, self._open_settings = auth, open_settings
        self.setWindowTitle("Epic Games account")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(QLabel("Epic Games account", objectName="h1"))
        self.state = QLabel(wordWrap=True)
        lay.addWidget(self.state)
        self.detail = QLabel(objectName="muted", wordWrap=True)
        lay.addWidget(self.detail)
        # Separate capabilities, each with its OWN verified state: signing in to Epic proves identity and nothing else.
        self.caps = QLabel(wordWrap=True)
        self.caps.setTextFormat(Qt.RichText)
        lay.addWidget(self.caps)
        honest = QLabel(
            "Signing in uses Epic's own page in your browser: FabBridge never sees your password or MFA, and the token is "
            "kept in Windows Credential Manager only. Epic publishes no API that lets other apps read a Fab library or "
            "download Fab assets, so those stay off. For Fab assets FabBridge opens the listing, you download or export "
            "through Fab, and FabBridge picks the files up and links them.", wordWrap=True)
        honest.setObjectName("muted")
        lay.addWidget(honest)
        self.err = QLabel(wordWrap=True)
        self.err.setStyleSheet(f"color:{theme.BAD};")
        lay.addWidget(self.err)
        row = QHBoxLayout()
        self.connect_btn = QPushButton("Connect", objectName="primary")
        self.connect_btn.clicked.connect(self._connect)
        self.disconnect_btn = QPushButton("Disconnect")
        self.disconnect_btn.clicked.connect(self._disconnect)
        self.settings_btn = QPushButton("Developer: set client id…")
        self.settings_btn.clicked.connect(self._to_settings)
        self.fab_btn = QPushButton("Open Fab in browser")
        self.fab_btn.setToolTip("Sign in on fab.com in your own browser to download assets there (FabBridge cannot see that session)")
        self.fab_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://www.fab.com")))
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(self.fab_btn)
        for b in (self.connect_btn, self.disconnect_btn, self.settings_btn):
            row.addWidget(b)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
        self._worker: _Connect | None = None
        self.refresh()

    def refresh(self) -> None:
        st = self.auth.status()
        store = self.auth.store.name
        if st.state == "connected":
            who = st.display_name or st.account_id or "your account"
            self.state.setText(f"<span style='color:{theme.OK}'>●</span> Connected as <b>{who}</b>")
            self.detail.setText(f"Token stored in {store}.")
        elif st.state == "expired":
            self.state.setText(f"<span style='color:{theme.WARN}'>●</span> Session expired")
            self.detail.setText(st.detail)
        elif st.state == "not_configured":
            self.state.setText(f"<span style='color:{theme.MUTED}'>●</span> Epic sign-in is not enabled in this build")
            self.detail.setText("FabBridge has not been registered with Epic yet. That is a one-time step for the app's developer "
                                "(Epic Developer Portal, one OAuth client for FabBridge); users never enter tokens. Until then "
                                "nothing here can sign in, and nothing pretends to.")
        else:
            self.state.setText(f"<span style='color:{theme.MUTED}'>●</span> Not connected")
            self.detail.setText(f"Tokens would be stored in {store}.")
        ok = lambda good: f"<span style='color:{theme.OK if good else theme.MUTED}'>●</span>"
        self.caps.setText(
            f"{ok(st.state == 'connected')}&nbsp;<b>Epic account</b>: "
            + (f"signed in as {st.display_name or st.account_id or 'your account'} (verified by Epic)" if st.state == "connected"
               else "not signed in") + "<br>"
            f"{ok(False)}&nbsp;<b>Fab account access</b>: not available (no Epic API for third-party apps)<br>"
            f"{ok(False)}&nbsp;<b>Fab library</b>: not available<br>"
            f"{ok(False)}&nbsp;<b>Fab downloads</b>: not available here; download on Fab, FabBridge imports the file")
        busy = bool(self._worker and self._worker.isRunning()) if hasattr(self, "_worker") else False
        self.connect_btn.setEnabled(st.state != "not_configured" and not busy)
        self.connect_btn.setText("Waiting for browser…" if busy else ("Reconnect" if st.state in ("connected", "expired") else "Connect"))
        self.disconnect_btn.setEnabled(st.state in ("connected", "expired"))
        self.settings_btn.setVisible(st.state == "not_configured" and self._open_settings is not None)

    def _connect(self) -> None:
        self.err.setText("")
        self._worker = _Connect(self.auth, self)
        self._worker.ok.connect(lambda _: (self.refresh(), self.changed.emit()))
        self._worker.fail.connect(lambda m: (self.err.setText(m), self.refresh()))
        self._worker.start()
        self.refresh()

    def _disconnect(self) -> None:
        self.auth.disconnect()
        self.refresh()
        self.changed.emit()

    def _to_settings(self) -> None:
        self.accept()
        if self._open_settings:
            self._open_settings("Providers")

    def done(self, r):
        if self._worker and self._worker.isRunning():
            self._worker.wait(200)
        super().done(r)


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
