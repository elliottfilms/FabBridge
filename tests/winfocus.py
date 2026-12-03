"""Which program owns the Windows foreground? Used to prove a browser never steals it. Windows only, ctypes, no dependencies."""
import ctypes
import sys
import threading
import time
from ctypes import wintypes

if sys.platform == "win32":
    _u = ctypes.WinDLL("user32", use_last_error=True)
    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _u.GetForegroundWindow.restype = wintypes.HWND
    _u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def foreground() -> dict:
    """{'hwnd', 'pid', 'title', 'cls'} of the foreground window (empty dict when there is none)."""
    h = _u.GetForegroundWindow()
    if not h:
        return {}
    pid = wintypes.DWORD()
    _u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    title, cls = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(128)
    _u.GetWindowTextW(h, title, 256)
    _u.GetClassNameW(h, cls, 128)
    return {"hwnd": int(h), "pid": int(pid.value), "title": title.value, "cls": cls.value}


class ForegroundWatch:
    """Samples the foreground window every 40 ms and remembers every distinct owner seen."""

    def __init__(self, interval: float = 0.04):
        self.seen: list[dict] = []
        self.interval = interval
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            f = foreground()
            if f and (not self.seen or self.seen[-1]["hwnd"] != f["hwnd"]):
                self.seen.append(dict(f, t=time.time()))
            time.sleep(self.interval)

    def __enter__(self):
        self.seen.append(dict(foreground() or {"hwnd": 0, "pid": 0, "title": "", "cls": ""}, t=time.time()))
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._t.join(2)

    def pids(self) -> set[int]:
        return {f["pid"] for f in self.seen}


def process_tree(root_pid: int) -> set[int]:
    """root_pid and all its descendants (Chromium runs many processes), via the toolhelp snapshot."""
    TH32CS_SNAPPROCESS = 2

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]
    _k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = _k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    kids: dict[int, list[int]] = {}
    pe = PE()
    pe.dwSize = ctypes.sizeof(PE)
    ok = _k.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        kids.setdefault(pe.th32ParentProcessID, []).append(pe.th32ProcessID)
        ok = _k.Process32NextW(snap, ctypes.byref(pe))
    _k.CloseHandle(snap)
    out, todo = {root_pid}, [root_pid]
    while todo:
        for c in kids.get(todo.pop(), []):
            if c not in out:
                out.add(c)
                todo.append(c)
    return out


def windows_of(pids: set[int]) -> list[int]:
    """Top-level windows owned by any of the given processes (visible or not)."""
    out: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(h, _):
        pid = wintypes.DWORD()
        _u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and _u.IsWindowVisible(h):
            out.append(int(h))
        return True
    _u.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def minimize(hwnds: list[int]) -> None:
    for h in hwnds:
        _u.ShowWindow(wintypes.HWND(h), 6)               # SW_MINIMIZE


def settle_background(root_pid: int, wait: float = 4.0) -> dict:
    """Minimise every window of the browser tree and return the foreground afterwards (it must not be the browser)."""
    time.sleep(wait)
    for _ in range(3):
        minimize(windows_of(process_tree(root_pid)))
        time.sleep(1.0)
    return foreground()
