"""The ONLY place FabBridge touches the Windows registry (per-user HKCU, plus read-only HKLM lookups). Done in-process instead of
through reg.exe: a subprocess from a GUI program without a console opens a visible console window each time, which is what made
repeated checks flash terminals. On other platforms every function reports "nothing there" or refuses to write."""
from __future__ import annotations

import sys

WIN = sys.platform == "win32"


def read(path: str, name: str = "", hive: str = "HKCU") -> str | None:
    """Value `name` ('' = the default value) of `path` under HKCU/HKLM, or None."""
    if not WIN:
        return None
    import winreg
    h = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(h, path) as k:
            v = winreg.QueryValueEx(k, name)[0]
            return str(v) if v not in (None, "") else None
    except OSError:
        return None


def write_default(path: str, value: str) -> None:
    if not WIN:
        raise OSError("the Windows registry is not available on this platform")
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, value)


def delete(path: str) -> None:
    if not WIN:
        return
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except OSError:
        pass
