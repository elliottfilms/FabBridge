"""Start the FabBridge desktop app from inside Houdini (shelf tool). Standard library only.

The two non-obvious parts, both important:

* **Clean environment.** A process started from Houdini inherits Houdini's PYTHONHOME/PYTHONPATH, its Qt
  plugin paths and a PATH full of Houdini DLLs. FabBridge has its own Python and PySide6, and mixing the two
  makes Qt fail to load. So Houdini-specific variables are stripped before launching.
* **Detached.** The app must keep running if Houdini is closed, so it is started in its own process group
  with no inherited handles.

Launching while the app is already running is harmless: FabBridge raises its existing window instead.
``open_app`` is what the shelf tool calls: it checks whether the app is already running (published endpoint +
live process + a real handshake greeting), raises its window if so, otherwise starts it, and in both cases connects
this Houdini session and marks it as the one the user is working in.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

from . import protocol as P


class LauncherError(Exception):
    """FabBridge could not be started; the message says why and what to do."""


_STRIP_PREFIXES = ("PYTHON", "QT_", "QML", "HOUDINI_")
_STRIP_EXACT = {"HFS", "HH", "HB", "HDSO", "HHP", "HSITE", "HOUDINI_TEMP_DIR", "JAVA_HOME"}
# Search-path variables whose Houdini entries must go but whose other entries are the user's own.
# LD_LIBRARY_PATH matters most on Linux: Houdini puts $HFS/dsolib there, and a child that inherits it loads
# Houdini's Qt/libstdc++ instead of its own and fails (or crashes) at start-up.
_PATHLIKE = {"PATH", "LD_LIBRARY_PATH", "LD_PRELOAD", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH"}


def _is_houdini_entry(part: str, hfs: str) -> bool:
    norm = part.replace("\\", "/").rstrip("/").lower()
    # HFS (when set) is the reliable test; the other two are fallbacks for a standard install location
    # (Windows "Side Effects Software", Linux /opt/hfs21.x).
    return bool((hfs and norm.startswith(hfs)) or "/side effects software/" in norm + "/" or "/hfs2" in norm + "/")


def clean_environment(env: dict[str, str], hfs: str | None = None) -> dict[str, str]:
    """Copy of ``env`` without Houdini's Python/Qt/Houdini variables and without Houdini entries on the
    executable and library search paths (PATH, LD_LIBRARY_PATH, LD_PRELOAD, DYLD_*)."""
    hfs = (hfs or env.get("HFS") or "").replace("\\", "/").rstrip("/").lower()
    out = {k: v for k, v in env.items()
           if k not in _STRIP_EXACT and not k.upper().startswith(_STRIP_PREFIXES)}
    for key in [k for k in out if k.upper() in _PATHLIKE]:
        sep = os.pathsep if key.upper() == "PATH" else ":"        # the LD_*/DYLD_* variables are POSIX-only
        keep = [p for p in out[key].split(sep) if p and not _is_houdini_entry(p, hfs)]
        if keep or key.upper() == "PATH":
            out[key] = sep.join(keep)
        else:
            del out[key]                       # an emptied LD_LIBRARY_PATH/PRELOAD is better absent than blank
    return out


def app_root() -> Path | None:
    """The FabBridge project folder, found from the package location (houdini/ lives inside it)."""
    pkg = os.environ.get("FABBRIDGE_HOUDINI")
    if pkg:
        return Path(pkg).resolve().parent
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "FabBridge.pyw").exists():
            return parent
    return None


def find_command() -> list[str]:
    """The command that starts the app. ``FABBRIDGE_APP`` may name an executable or a .pyw/.py launcher."""
    explicit = os.environ.get("FABBRIDGE_APP")
    root = app_root()
    target = Path(explicit) if explicit else (root / "FabBridge.pyw" if root else None)
    if target is None or not target.exists():
        raise LauncherError(
            "Could not find FabBridge. Set the FABBRIDGE_APP environment variable to the FabBridge launcher "
            "(FabBridge.pyw or a built executable), or reinstall the Houdini package from the FabBridge folder.")
    if target.suffix.lower() not in (".pyw", ".py"):
        return [str(target)]
    base = target.resolve().parent
    candidates = ([base / ".venv" / "Scripts" / "pythonw.exe", base / ".venv" / "Scripts" / "python.exe"]
                  if sys.platform == "win32" else [base / ".venv" / "bin" / "python"])
    for py in candidates:
        if py.exists():
            return [str(py), str(target)]
    raise LauncherError(f"FabBridge's Python environment was not found next to {target.name} "
                        f"(expected {candidates[0]}). Create it with: python -m venv .venv  and install PySide6.")


def launch(command: list[str] | None = None, env: dict[str, str] | None = None) -> subprocess.Popen:
    """Start FabBridge detached with a clean environment. Returns the Popen (it may exit at once if the app was
    already running and merely raised its window)."""
    cmd = command or find_command()
    clean = clean_environment(env if env is not None else dict(os.environ))
    kwargs: dict = {"env": clean, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL, "close_fds": True}
    cwd = Path(cmd[-1]).resolve().parent
    if cwd.is_dir():
        kwargs["cwd"] = str(cwd)
    if sys.platform == "win32":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(cmd, **kwargs)
    except OSError as exc:
        raise LauncherError(f"Could not start FabBridge ({cmd[0]}): {exc}") from exc


def _probe(ep: dict, timeout: float = 0.6) -> bool:
    """Is a FabBridge bridge really listening there? (It greets every connection with a challenge frame.)"""
    try:
        with socket.create_connection((ep.get("host") or "127.0.0.1", ep["port"]), timeout=timeout) as s:
            s.settimeout(timeout)
            data = s.recv(4096)
        return b'"challenge"' in data
    except OSError:
        return False


def app_running(token_dir: str | None = None) -> dict | None:
    """The running app's endpoint, or None. A stale bridge.json from a crashed app is detected and ignored."""
    ep = P.read_endpoint(token_dir)
    if ep and P.pid_alive(ep.get("pid", 0)) and _probe(ep):
        return ep
    return None


def allow_foreground(pid: int) -> None:
    """Windows only lets the process that has the user's focus (Houdini, right after the click) hand the foreground to
    another one. Grant it to the app so its window really comes to the front instead of just flashing the taskbar."""
    if sys.platform == "win32" and pid:
        try:
            import ctypes
            ctypes.WinDLL("user32").AllowSetForegroundWindow(int(pid))
        except Exception:
            pass


def open_app(token_dir: str | None = None) -> str:
    """Shelf-tool entry point. Never blocks Houdini: connecting happens on the client thread, launching is detached.
    Returns "raised" (app was running) or "launched"."""
    from . import session
    session.connect(token_dir=token_dir, backoff=(0.4, 3.0))          # keeps retrying until the app is up
    ep = app_running(token_dir)
    if ep:
        allow_foreground(ep.get("pid", 0))
        session.activate(raise_window=True)
        return "raised"
    session.activate()                                                 # sent the moment the connection is established
    launch()
    return "launched"
