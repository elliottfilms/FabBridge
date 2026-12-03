"""Settings must open immediately, stay responsive, spawn no processes on the UI thread, and the installer must run exactly once."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(ROOT / "tests"))
import procstats
from PySide6.QtWidgets import QApplication
from fabbridge import perf
from fabbridge.application import browser_page as bp
from fabbridge.application.settings_dialog import SettingsDialog
from fabbridge.backend import browser_integration as bi
from fabbridge.config import Settings

APP = QApplication.instance() or QApplication([])


class Ctx:
    def __init__(self):
        self.settings = Settings(config_dir=tempfile.mkdtemp())
        outer = self

        class DB:
            def storage_usage(self):
                time.sleep(0.3)                  # a slow query must not delay opening
                return 123456
        self.db = DB()


def pump(secs=0.0, until=None):
    end = time.time() + secs
    while time.time() < end or (until and not until() and time.time() < end + 8):
        APP.processEvents()
        time.sleep(0.005)
        if until and until():
            break


class SpawnCounter:
    def __enter__(self):
        self.n = []
        self._orig = subprocess.Popen.__init__
        counter = self.n

        def patched(this, args, *a, **k):
            if threading.current_thread() is threading.main_thread():
                counter.append(str(args))
            self._orig(this, args, *a, **k)
        subprocess.Popen.__init__ = patched
        return self

    def __exit__(self, *a):
        subprocess.Popen.__init__ = self._orig


def make_dialog():
    api = bp.BrowserApi(bi.Integration(), lambda m, b=None: False, lambda: [])
    return SettingsDialog(Ctx(), None, browser_api=api)


class Responsive(unittest.TestCase):
    def test_opening_is_fast_and_slow_work_happens_elsewhere(self):
        perf.clear()
        with SpawnCounter() as sp:
            t = time.perf_counter()
            d = make_dialog()
            d.show()
            first = (time.perf_counter() - t) * 1000
            self.assertLess(first, 400, f"Settings took {first:.0f} ms to open")
            for name in d.tab_names():                           # visit every page, including the lazy ones
                d.show_tab(name)
                pump(0.05)
            pump(1.0)
            d.done(0)
        self.assertEqual(sp.n, [], f"the UI thread started processes: {sp.n}")
        blocked = [(n, ms) for n, ms, main in perf.report(50) if main and ms > 100 and not n.startswith("settings.worker")]
        self.assertEqual(blocked, [], f"UI thread blocked: {blocked}")

    def test_open_and_close_repeatedly_does_not_accumulate_threads(self):
        def cycle():
            d = make_dialog()
            d.show()
            d.show_tab("Browser Integration")
            d.show_tab("Houdini")
            pump(0.05)
            d.done(0)
        for _ in range(4):                                      # warm-up: Qt and Python create their steady-state threads
            cycle()
        pump(1.0)
        before = procstats.os_threads()
        for _ in range(20):
            cycle()
        pump(1.0)
        after = procstats.os_threads()
        self.assertLessEqual(after, before + 3, f"OS threads {before} -> {after} over 20 further open/close cycles")

    def test_pages_are_built_lazily(self):
        d = make_dialog()
        self.assertNotIn("Browser Integration", d._built)
        self.assertNotIn("Houdini", d._built)
        d.show_tab("Browser Integration")
        self.assertIn("Browser Integration", d._built)
        d.done(0)

    def test_library_size_arrives_later_without_blocking(self):
        d = make_dialog()
        self.assertEqual(d.lib_size.text(), "Calculating…")
        pump(until=lambda: d.lib_size.text() != "Calculating…")
        self.assertIn("MB", d.lib_size.text())
        d.done(0)

    def test_a_late_result_after_closing_is_ignored(self):
        d = make_dialog()
        d.done(0)
        d._worker_done("libsize", 5)                              # must not raise


class Probe(unittest.TestCase):
    def test_probes_are_single_flight_and_coalesced(self):
        calls = []
        i = bi.Integration()
        orig = i.status
        i.status = lambda *a, **k: (calls.append(1), time.sleep(0.3), orig(*a, **k))[2]
        page = bp.BrowserPage(bp.BrowserApi(i, lambda m, b=None: False, lambda: []), Settings())
        for _ in range(30):                                      # a burst of requests
            page.probe()
        pump(until=lambda: len(calls) >= 2 and not page.probing, secs=1.5)
        self.assertLessEqual(len(calls), 2, f"{len(calls)} probes for one burst")
        page.shutdown()

    def test_status_is_computed_off_the_ui_thread(self):
        threads = []
        i = bi.Integration()
        orig = i.status
        i.status = lambda *a, **k: (threads.append(threading.current_thread() is threading.main_thread()), orig(*a, **k))[1]
        page = bp.BrowserPage(bp.BrowserApi(i, lambda m, b=None: False, lambda: []), Settings())
        pump(until=lambda: bool(threads))
        self.assertEqual(threads, [False])
        page.shutdown()


class Installer(unittest.TestCase):
    def setUp(self):
        self.runs = []
        self._i, self._o, self._s, self._h = bi.install_host, bi.open_extensions_page, bi.stage_extension, bi.host_checks
        gate = self.gate = threading.Event()

        def slow_install(browser="chrome"):
            self.runs.append(browser)
            gate.wait(5)
            return Path("x")
        bi.install_host = slow_install
        bi.stage_extension = lambda *a, **k: Path("C:/ext")
        bi.host_checks = lambda b="chrome", d=None: [("Registry entry", True, "x")]
        self.opened = []
        bi.open_extensions_page = lambda b="chrome": self.opened.append(b) or True
        self._exe = bi.browser_exe
        bi.browser_exe = lambda b="chrome": "C:/chrome.exe"
        self.addCleanup(lambda: (setattr(bi, "install_host", self._i), setattr(bi, "open_extensions_page", self._o),
                                 setattr(bi, "stage_extension", self._s), setattr(bi, "host_checks", self._h),
                                 setattr(bi, "browser_exe", self._exe)))

    def page(self):
        return bp.BrowserPage(bp.BrowserApi(bi.Integration(), lambda m, b=None: False, lambda: []), Settings())

    def test_many_clicks_start_exactly_one_installation_and_open_the_extensions_page_once(self):
        if sys.platform != "win32":
            self.skipTest("Windows only")
        p = self.page()
        for _ in range(25):
            p.install()
        p2 = self.page()                                       # a second window cannot start another one either
        p2.install()
        self.gate.set()
        pump(until=lambda: not p.installing)
        pump(0.5)
        self.assertEqual(self.runs, ["chrome"])
        self.assertEqual(self.opened, ["chrome"])
        p.install()                                            # and a manual retry afterwards works
        pump(until=lambda: not p.installing)
        self.assertEqual(len(self.runs), 2)
        p.shutdown(); p2.shutdown()

    def test_a_failure_is_reported_and_does_not_retry_by_itself(self):
        if sys.platform != "win32":
            self.skipTest("Windows only")
        def boom(browser="chrome"):
            self.runs.append(1)
            raise OSError("access denied")
        bi.install_host = boom
        p = self.page()
        p.install()
        pump(until=lambda: not p.installing)
        pump(1.5)
        self.assertEqual(len(self.runs), 1)
        self.assertIn("access denied", p.progress.text())
        self.assertEqual(self.opened, [])
        p.shutdown()


if __name__ == "__main__":
    unittest.main()
