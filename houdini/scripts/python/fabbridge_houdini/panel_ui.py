"""PySide6 widget for the FabBridge Python Panel (Houdini ships PySide6)."""
from __future__ import annotations

import time

from PySide6 import QtCore, QtWidgets

from . import session

COLORS = {"connected": "#4cc38a", "connecting": "#e5a23b", "disconnected": "#8b8f98",
          "auth_failed": "#e5604f", "no_token": "#e5a23b"}


class FabBridgePanel(QtWidgets.QWidget):
    _changed = QtCore.Signal()      # session callbacks arrive on other threads; marshal to the GUI thread

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        self.dot = QtWidgets.QLabel()
        self.dot.setWordWrap(True)
        self.btn = QtWidgets.QPushButton()
        self.btn.clicked.connect(self._toggle)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.log = QtWidgets.QListWidget()
        for w in (self.dot, self.btn, self.info, QtWidgets.QLabel("Recent imports"), self.log):
            lay.addWidget(w)
        self._changed.connect(self.refresh)
        session.add_listener(self._changed.emit)
        self.refresh()

    def closeEvent(self, e):
        session.remove_listener(self._changed.emit)
        super().closeEvent(e)

    def _toggle(self):
        st, _ = session.status()
        if st == "disconnected" and session._client is None:
            session.connect()
        else:
            session.disconnect()
        self.refresh()

    def refresh(self):
        st, msg = session.status()
        self.dot.setText(f"<span style='color:{COLORS.get(st, '#888')}'>●</span> {msg}")
        self.btn.setText("Disconnect" if session._client is not None else "Connect to FabBridge")
        self.info.setText("Pick this session in FabBridge (“Houdini session”) and press Import into Houdini."
                          if st == "connected" else "Start FabBridge, then connect.")
        self.log.clear()
        for ts, ok, m in list(session.history):
            self.log.addItem(f"{'✔' if ok else '✘'} {time.strftime('%H:%M:%S', time.localtime(ts))}  {m}")
