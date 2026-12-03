"""Double-click / shortcut launcher for FabBridge (runs windowless under the venv's pythonw.exe).

Nothing to install: it puts ./src on the path and starts the app. Launching it again just raises the
running window. Logs and crash reports go to <config dir>/fabbridge.log (there is no console).
"""
import os
import sys
from pathlib import Path

if sys.stdout is None:                      # pythonw has no console streams
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from fabbridge.__main__ import main      # noqa: E402

raise SystemExit(main())
