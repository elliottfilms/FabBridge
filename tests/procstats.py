"""CPU, memory and OS-thread counts of a process (default: this one) with ctypes only. Windows."""
import ctypes
import os
from ctypes import wintypes

_k = ctypes.WinDLL("kernel32", use_last_error=True)
_p = ctypes.WinDLL("psapi", use_last_error=True)
_k.OpenProcess.restype = wintypes.HANDLE
_k.GetCurrentProcess.restype = wintypes.HANDLE
_k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
_p.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]


class _PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]


def _handle(pid):
    return _k.GetCurrentProcess() if pid in (None, os.getpid()) else _k.OpenProcess(0x1000 | 0x0400, False, pid)


def rss_mb(pid=None) -> float:
    pmc = _PMC()
    pmc.cb = ctypes.sizeof(pmc)
    _p.GetProcessMemoryInfo(_handle(pid), ctypes.byref(pmc), pmc.cb)
    return pmc.WorkingSetSize / 1e6


def cpu_seconds(pid=None) -> float:
    c, e, k, u = (wintypes.FILETIME() for _ in range(4))
    _k.GetProcessTimes(_handle(pid), ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u))
    ft = lambda f: ((f.dwHighDateTime << 32) | f.dwLowDateTime) / 1e7
    return ft(k) + ft(u)


def os_threads(pid=None) -> int:
    pid = pid or os.getpid()

    class TE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long), ("dwFlags", wintypes.DWORD)]
    _k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = _k.CreateToolhelp32Snapshot(4, 0)
    te = TE()
    te.dwSize = ctypes.sizeof(te)
    n, ok = 0, _k.Thread32First(snap, ctypes.byref(te))
    while ok:
        n += te.th32OwnerProcessID == pid
        ok = _k.Thread32Next(snap, ctypes.byref(te))
    _k.CloseHandle(snap)
    return n
