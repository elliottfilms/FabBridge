"""Entry point: ``fabbridge [--demo] [--config-dir DIR] [--library-dir DIR]`` (or ``python -m fabbridge``).

Only one FabBridge runs at a time per mode: launching it again (e.g. from the Houdini shelf) raises the
already-running window instead of opening a second one that would fight over the network ports.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import tempfile
from pathlib import Path

RESOURCES = Path(__file__).parent / "resources"


def _claim_instance(name: str):
    """Return a listening QLocalServer if we are the first instance, or None after asking the running one to show."""
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(400):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(500)
        sock.disconnectFromServer()
        return None
    QLocalServer.removeServer(name)               # clears a stale endpoint left by a crash (no-op on Windows)
    server = QLocalServer()
    server.listen(name)
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fabbridge")
    ap.add_argument("--config-dir")
    ap.add_argument("--library-dir")
    ap.add_argument("--demo", action="store_true",
                    help="use a throwaway library filled with synthetic demo assets (no services started)")
    args = ap.parse_args(argv)
    args.config_dir = args.config_dir or os.environ.get("FABBRIDGE_CONFIG_DIR") or None     # same variable the Houdini side honours
    args.library_dir = args.library_dir or os.environ.get("FABBRIDGE_LIBRARY_DIR") or None

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication
    from .application import demo, theme
    from .application.context import AppContext, setup_logging
    from .application.main_window import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("FabBridge")
    icon = RESOURCES / "fabbridge.ico"
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    # One instance per data folder: the default folder is the normal one-per-user app; a different --config-dir (tests,
    # a second library) is its own instance and never raises or fights with the normal one.
    suffix = "-" + hashlib.sha1(os.path.normcase(os.path.abspath(args.config_dir)).encode()).hexdigest()[:8] if args.config_dir else ""
    server = _claim_instance(("FabBridge-demo" if args.demo else "FabBridge-main") + suffix)
    if server is None:
        print("FabBridge is already running; brought it to the front.")
        return 0

    tmp = None
    if args.demo:
        tmp = tempfile.TemporaryDirectory(prefix="fabbridge_demo_")
        base = Path(tmp.name)
        ctx = AppContext.create(str(base / "config"), str(base / "library"))
    else:
        ctx = AppContext.create(args.config_dir, args.library_dir)
    setup_logging(ctx.settings.config_dir)
    if not args.demo:
        from . import __version__
        from .backend import updates
        root = Path(__file__).resolve().parents[2]
        if updates.maybe_rollback(root, ctx.settings.config_dir, __version__):      # a new version that never started: back to the old one
            updates.restart_detached(root, 1.0)
            return 0

    app.setStyleSheet(theme.STYLESHEET)
    if args.demo:
        app.setApplicationDisplayName("FabBridge (demo data)")
        demo.populate(ctx, Path(tmp.name) / "incoming")
    win = MainWindow(ctx, start_services=not args.demo)
    if args.demo:
        win.sidebar.select({"view": "library"}, emit=True)

    def raise_window():
        conn = server.nextPendingConnection()
        if conn:
            conn.readAll()
            conn.disconnectFromServer()
        win.bring_to_front()
    server.newConnection.connect(raise_window)

    win.show()
    rc = app.exec()
    server.close()
    ctx.db.close()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
