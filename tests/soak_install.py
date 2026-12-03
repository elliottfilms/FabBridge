"""Manual: press 'Install Chrome integration' ONCE in the real Settings page (real registry, real Chrome) and watch for console
windows and child processes for 15 s.   .venv\Scripts\python.exe tests\soak_install.py"""
import ctypes
import os
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src")); sys.path.insert(0, str(ROOT / "tests"))
from soak_settings import children
from PySide6.QtWidgets import QApplication
from fabbridge.application import theme
from fabbridge.application.browser_page import BrowserApi, BrowserPage
from fabbridge.backend import browser_integration as bi
from fabbridge.config import Settings

u = ctypes.WinDLL("user32")
u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


def console_windows():
    out = []
    cb = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(lambda h, _: (
        out.append(int(h)) if u.IsWindowVisible(h) and (lambda b: (u.GetClassNameW(h, b, 64), b.value)[1])(ctypes.create_unicode_buffer(64)) == "ConsoleWindowClass" else None, True)[1])
    u.EnumWindows(cb, 0)
    return out


app = QApplication(sys.argv[:1])
app.setStyleSheet(theme.STYLESHEET)
page = BrowserPage(BrowserApi(bi.Integration(), lambda m, b=None: False, lambda: []), Settings())
page.show()
seen, cons0, installs = {}, set(console_windows()), []
orig = bi.install_host
bi.install_host = lambda b="chrome": (installs.append(time.time()), orig(b))[1]
end = time.time() + 3
while time.time() < end:
    app.processEvents(); time.sleep(0.01)
page.install()
page.install(); page.install()                      # a nervous user double/triple-clicking
end = time.time() + 15
cons = set()
while time.time() < end:
    app.processEvents()
    for pid, exe in children(os.getpid()):
        seen[pid] = exe
    cons |= set(console_windows()) - cons0
    time.sleep(0.02)
print("installation runs:", len(installs))
print("child processes:", sorted(set(seen.values())), "(count %d)" % len(seen))
print("new console windows:", len(cons))
print("progress text:", page.progress.text()[:140])
print("rows:", {k: v[1].text()[:60] for k, v in page.rows.items()})
page.shutdown()
