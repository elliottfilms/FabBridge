"""Manual soak (not part of the unit suite): the REAL main window with its real services, Settings opened/closed repeatedly and
every category visited, while measuring event-loop stalls, CPU, memory, OS threads and child processes.

    .venv\Scripts\python.exe tests\soak_settings.py [cycles]          (uses the real 'windows' Qt platform)
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
import ctypes
from ctypes import wintypes
import procstats
from PySide6.QtCore import QCoreApplication, QElapsedTimer, QEvent, QTimer
from PySide6.QtWidgets import QApplication

from fabbridge import perf
from fabbridge.application import theme
from fabbridge.application.context import AppContext
from fabbridge.application.main_window import MainWindow

CYCLES = int(sys.argv[1]) if len(sys.argv) > 1 else 15


def children(pid):
    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
    k = ctypes.WinDLL("kernel32")
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k.CreateToolhelp32Snapshot(2, 0)
    pe = PE(); pe.dwSize = ctypes.sizeof(PE)
    out, ok = [], k.Process32FirstW(snap, ctypes.byref(pe))
    while ok:
        if pe.th32ParentProcessID == pid:
            out.append((pe.th32ProcessID, pe.szExeFile))
        ok = k.Process32NextW(snap, ctypes.byref(pe))
    k.CloseHandle(snap)
    return out


def main():
    app = QApplication(sys.argv[:1])
    app.setStyleSheet(theme.STYLESHEET)
    tmp = tempfile.mkdtemp(prefix="fb_soak_")
    ctx = AppContext.create(os.path.join(tmp, "config"), os.path.join(tmp, "library"))
    win = MainWindow(ctx, start_services=True)
    win.show()
    # heartbeat: how late does a 10 ms timer fire? (a stall of the UI thread shows up as lateness)
    stalls, clock = [], QElapsedTimer()
    clock.start()
    last = [clock.elapsed()]

    def beat():
        now = clock.elapsed()
        stalls.append(now - last[0] - 10)
        last[0] = now
    hb = QTimer()
    hb.setInterval(10)
    hb.timeout.connect(beat)
    hb.start()
    seen: dict[int, str] = {}

    def watch_children():
        for pid, exe in children(os.getpid()):
            seen[pid] = exe
    wt = QTimer()
    wt.setInterval(50)
    wt.timeout.connect(watch_children)
    wt.start()

    def pump(secs):
        end = time.time() + secs
        while time.time() < end:
            app.processEvents()
            time.sleep(0.003)
    pump(4)                                              # let the main window finish starting
    stalls.clear(); perf.clear(); seen.clear()
    cpu0, rss0, thr0, t0 = procstats.cpu_seconds(), procstats.rss_mb(), procstats.os_threads(), time.time()
    open_ms = []
    for n in range(CYCLES):
        t = time.perf_counter()
        win._open_settings_nonmodal() if hasattr(win, "_open_settings_nonmodal") else None
        from fabbridge.application.settings_dialog import SettingsDialog
        from fabbridge.application.browser_page import BrowserApi
        api = BrowserApi(win.integration, win._send_to_browser, lambda: win.houdini.browser_links() if win.houdini else [], win._start_browser)
        dlg = SettingsDialog(ctx, win, houdini_info=win._houdini_info, browser_api=api)
        dlg.show()
        open_ms.append((time.perf_counter() - t) * 1000)
        for name in dlg.tab_names():
            dlg.show_tab(name)
            pump(0.12)
        pump(0.4)
        dlg.close()
        dlg.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)       # what the real event loop does after exec() returns
        pump(0.15)
        if n % 5 == 4:
            import gc; gc.collect()
            from PySide6.QtWidgets import QDialog, QWidget
            import gc as _g
            print(f"  dialogs alive (python): {sum(isinstance(o, SettingsDialog) for o in _g.get_objects())}, child dialogs: {len(win.findChildren(QDialog))}, widgets: {len(QApplication.allWidgets())}")
            print(f"  after {n+1} cycles: rss {procstats.rss_mb():.0f} MB, threads {procstats.os_threads()}")
    pump(1.5 if CYCLES else 20)                          # 0 cycles = idle baseline of the main window itself
    dt = time.time() - t0
    cpu = procstats.cpu_seconds() - cpu0
    s = sorted(x for x in stalls if x > 0)
    print(f"cycles: {CYCLES}   wall: {dt:.1f} s")
    if open_ms:
        print(f"Settings construct+show: median {sorted(open_ms)[len(open_ms)//2]:.0f} ms, max {max(open_ms):.0f} ms")
    print(f"event-loop lateness (10 ms heartbeat): p50 {s[len(s)//2] if s else 0} ms, p99 {s[int(len(s)*0.99)] if s else 0} ms, max {max(s) if s else 0} ms")
    print(f"CPU: {cpu:.2f} s over {dt:.1f} s = {cpu/dt*100:.1f}% of one core")
    print(f"memory: {rss0:.0f} MB -> {procstats.rss_mb():.0f} MB   OS threads: {thr0} -> {procstats.os_threads()}")
    print(f"child processes started during the soak: {len(seen)} {sorted(set(seen.values()))}")
    print("slowest UI-thread blocks:", [(n, round(ms)) for n, ms, main in perf.report(6) if main])
    win.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    sys.exit(main())
