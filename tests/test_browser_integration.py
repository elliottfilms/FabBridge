"""Browser integration: Chrome is the default, host registration is verified link by link, nothing falls back to another browser."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fabbridge.backend import browser_integration as bi
from fabbridge.native_host import install as nh
import subprocess
from fabbridge import protocol as P
from fabbridge.backend.houdini_bridge.server import HoudiniBridgeServer
from test_browser_downloads import FrameReaderThread, chrome_frame        # noqa: E402  (framing helpers)


class HostChain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = self.tmp.name
        self.token = P.ensure_token(self.cfg)
        self.got = []

    def server(self):
        s = HoudiniBridgeServer(0, self.token, on_browser=self.got.append)
        P.write_endpoint(s.start_on_any_port(0), self.cfg)
        self.addCleanup(s.stop)
        return s

    def host(self):
        env = dict(os.environ, FABBRIDGE_CONFIG_DIR=self.cfg)
        p = subprocess.Popen([sys.executable, str(ROOT / "src" / "fabbridge" / "native_host" / "host.py")], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p, FrameReaderThread(p.stdout)

    def waitfor(self, cond, secs=10):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.02)
        return cond()



def reg_snapshot():
    return {k: nh.registered(k) for k in (nh.REG_KEY, nh.EDGE_KEY)}


def reg_restore(prev):
    for k, v in prev.items():
        if v:
            os.system(f'reg add "{k}" /ve /t REG_SZ /d "{v}" /f >nul')
        else:
            os.system(f'reg delete "{k}" /f >nul 2>nul')


class ExtensionSources(unittest.TestCase):
    def test_every_extension_script_parses(self):
        import shutil
        deno = shutil.which("deno") or str(Path.home() / ".deno" / "bin" / "deno.exe")
        if not Path(deno).exists() and not shutil.which("deno"):
            self.skipTest("deno not installed")
        for f in sorted((ROOT / "chrome-extension").glob("*.js")):
            r = subprocess.run([deno, "lint", "--rules-exclude=no-unused-vars,no-empty,no-undef,no-var,require-await,no-explicit-any,prefer-const,no-prototype-builtins,no-cond-assign", str(f)],
                               capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertNotIn("SyntaxError", r.stdout + r.stderr, f"{f.name}: {r.stderr[:300]}")

    def test_manifest_references_exist_and_the_extension_id_is_stable(self):
        ext = ROOT / "chrome-extension"
        m = json.loads((ext / "manifest.json").read_text())
        files = [m["background"]["service_worker"], m["action"]["default_popup"], *m["icons"].values(),
                 *[j for c in m["content_scripts"] for j in c["js"]]]
        self.assertEqual([f for f in files if not (ext / f).is_file()], [])
        self.assertEqual(m["manifest_version"], 3)
        for perm in ("nativeMessaging", "downloads", "scripting", "storage", "alarms"):
            self.assertIn(perm, m["permissions"])
        self.assertEqual(m["host_permissions"], ["https://www.fab.com/*"])
        self.assertEqual(nh.extension_id(), "glhpfimgogebmdfebmgpjljjnhoepppn")


class Defaults(unittest.TestCase):
    def test_chrome_is_the_default_browser(self):
        from fabbridge.config import Settings
        self.assertEqual(Settings().browser, "chrome")
        self.assertEqual(bi.Integration().browser, "chrome")

    def test_the_manifest_allows_only_the_fabbridge_extension(self):
        with tempfile.TemporaryDirectory() as d:
            m = nh.write_files(Path(d), python=sys.executable)
            self.assertEqual(json.loads(m.read_text())["allowed_origins"], [f"chrome-extension://{nh.extension_id()}/"])


@unittest.skipUnless(sys.platform == "win32", "Windows registry")
class Registration(unittest.TestCase):
    def setUp(self):
        self.prev = reg_snapshot()
        self.addCleanup(reg_restore, self.prev)
        self.cfg = tempfile.TemporaryDirectory()
        self.addCleanup(self.cfg.cleanup)
        os.environ["FABBRIDGE_CONFIG_DIR"] = self.cfg.name
        self.addCleanup(os.environ.pop, "FABBRIDGE_CONFIG_DIR", None)

    def test_installing_for_chrome_registers_chrome_only_and_verifies_every_link(self):
        nh.remove()
        bi.install_host("chrome")
        self.assertTrue(nh.registered(nh.REG_KEY))
        self.assertIsNone(nh.registered(nh.EDGE_KEY), "Edge must not be registered when Chrome was chosen")
        checks = bi.host_checks("chrome")
        self.assertTrue(all(ok for _, ok, _ in checks), checks)
        names = [n for n, _, _ in checks]
        for need in ("Registry entry", "Manifest file", "Allowed extension id", "Launcher", "Launcher target"):
            self.assertIn(need, names)

    def test_a_wrong_extension_id_or_missing_launcher_is_reported_by_name(self):
        bi.install_host("chrome")
        mp = Path(nh.registered(nh.REG_KEY))
        mf = json.loads(mp.read_text())
        mf["allowed_origins"] = ["chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"]
        mp.write_text(json.dumps(mf))
        bad = [n for n, ok, _ in bi.host_checks("chrome") if not ok]
        self.assertEqual(bad, ["Allowed extension id"])
        Path(mf["path"]).unlink()
        self.assertIn("Launcher", [n for n, ok, _ in bi.host_checks("chrome") if not ok])

    def test_unregistered_host_is_not_installed(self):
        nh.remove()
        c = bi.host_checks("chrome")
        self.assertFalse(c[0][1])


class Profiles(unittest.TestCase):
    def test_extension_found_in_a_profile_preferences_file(self):
        with tempfile.TemporaryDirectory() as d:
            prof = Path(d) / "Profile 2"
            prof.mkdir()
            eid = nh.extension_id()
            (prof / "Preferences").write_text(json.dumps({"extensions": {"settings": {
                eid: {"path": "C:/x/ext", "manifest": {"version": "0.2.0"}}, "other": {}}}}))
            r = bi.extension_in_profiles(eid, "chrome", Path(d))
            self.assertEqual([(e["profile"], e["enabled"], e["version"]) for e in r], [("Profile 2", True, "0.2.0")])
            (prof / "Preferences").write_text(json.dumps({"extensions": {"settings": {eid: {"disable_reasons": 1}}}}))
            self.assertFalse(bi.extension_in_profiles(eid, "chrome", Path(d))[0]["enabled"])

    def test_no_profiles_is_an_empty_answer_not_an_error(self):
        self.assertEqual(bi.extension_in_profiles("x", "chrome", Path("C:/does/not/exist")), [])


class Status(unittest.TestCase):
    def setUp(self):
        self._exe, self._hc = bi.browser_exe, bi.host_checks
        self.addCleanup(lambda: (setattr(bi, "browser_exe", self._exe), setattr(bi, "host_checks", self._hc)))
        bi.host_checks = lambda b="chrome", d=None: [("Registry entry", True, "x"), ("Launcher", True, "y")]

    def test_states(self):
        i = bi.Integration()
        bi.browser_exe = lambda b="chrome": None
        self.assertEqual(i.status([], Path("C:/nope"))["state"], "not_installed")
        bi.browser_exe = lambda b="chrome": "C:/chrome.exe"
        st = i.status([], Path("C:/nope"))
        self.assertEqual(st["state"], "installed")
        self.assertIn("not loaded", st["text"])
        bi.host_checks = lambda b="chrome", d=None: [("Registry entry", True, "x"), ("Launcher", False, "missing")]
        self.assertEqual(i.status([], Path("C:/nope"))["state"], "error")
        bi.host_checks = lambda b="chrome", d=None: [("Registry entry", False, "missing")]
        self.assertEqual(i.status([], Path("C:/nope"))["state"], "installed")

    def test_connected_only_after_the_extension_says_hello_and_only_for_the_selected_browser(self):
        bi.browser_exe = lambda b="chrome": "C:/chrome.exe"
        i = bi.Integration()
        i.on_browser({"type": "hello", "browser": "edge", "extension_version": "0.2.0", "_browser": "edge"})
        st = i.status([{"browser": "edge"}], Path("C:/nope"))
        self.assertFalse(st["connected"], "an Edge link must not count as Chrome")
        self.assertIn("not used", st["text"])
        i.on_browser({"type": "hello", "browser": "chrome", "browser_version": "158", "extension_version": "0.2.0"})
        st = i.status([{"browser": "edge"}, {"browser": "chrome"}], Path("C:/nope"))
        self.assertEqual((st["state"], st["connected"], st["extension_version"]), ("connected", True, "0.2.0"))
        self.assertTrue(st["last_ok"] > 0)
        st = i.status([], Path("C:/nope"))                    # link dropped
        self.assertFalse(st["connected"])

    def test_last_success_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "link.json"
            a = bi.Integration(store=f)
            a.on_browser({"type": "hello", "browser": "chrome"})
            b = bi.Integration(store=f)
            b.load()
            self.assertAlmostEqual(a.last_ok, b.last_ok, 3)

    def test_login_state_is_recorded(self):
        i = bi.Integration()
        i.on_browser({"type": "login_state", "signed_in": True})
        self.assertTrue(i.login)
        self.assertTrue(i.login_checked)


class Routing(HostChain):
    """The real native host and bridge server, with the extension played by this test."""

    def test_hello_identifies_the_browser_and_messages_go_only_to_the_selected_one(self):
        srv = self.server()
        p, out = self.host()                                   # an "Edge" extension
        self.assertIsNotNone(out.wait(lambda m: m["type"] == "app_connected"))
        p.stdin.write(chrome_frame({"type": "hello", "browser": "edge", "extension_version": "0.2.0"}))
        p.stdin.flush()
        self.assertTrue(self.waitfor(lambda: any(m.get("type") == "hello" and m.get("_browser") == "edge" for m in self.got)))
        self.assertTrue(srv.browser_connected("edge"))
        self.assertFalse(srv.browser_connected("chrome"))
        self.assertFalse(srv.send_browser({"type": "open_listing"}, "chrome"), "no silent use of Edge for a Chrome request")
        self.assertTrue(srv.send_browser({"type": "hello_request"}, "edge"))
        self.assertIsNotNone(out.wait(lambda m: m["type"] == "hello_request"))
        p2, out2 = self.host()                                 # now a Chrome one as well
        self.assertIsNotNone(out2.wait(lambda m: m["type"] == "app_connected"))
        p2.stdin.write(chrome_frame({"type": "hello", "browser": "chrome", "extension_version": "0.2.0"}))
        p2.stdin.flush()
        self.assertTrue(self.waitfor(lambda: srv.browser_connected("chrome")))
        self.assertTrue(srv.send_browser({"type": "check_login", "request_id": "x"}, "chrome"))
        self.assertIsNotNone(out2.wait(lambda m: m["type"] == "check_login"))
        self.assertEqual([x["browser"] for x in sorted(srv.browser_links(), key=lambda x: x["browser"])], ["chrome", "edge"])


from PySide6.QtWidgets import QApplication  # noqa: E402
APP = QApplication.instance() or QApplication([])      # module level: a QApplication owned by a test would be destroyed with it


class Page(unittest.TestCase):
    def wait(self, cond, secs=6):
        end = time.time() + secs
        while not cond() and time.time() < end:
            APP.processEvents()
            time.sleep(0.01)
        return cond()

    def test_settings_page_shows_every_link_of_the_chain_as_its_own_status(self):
        from fabbridge.application.browser_page import BrowserApi, BrowserPage
        from fabbridge.config import Settings
        i = bi.Integration()
        page = BrowserPage(BrowserApi(i, lambda m, b=None: False, lambda: []), Settings())
        self.assertEqual(page.selected(), "chrome")
        self.assertEqual(page.choice.itemData(0), "chrome")
        self.assertEqual(set(page.rows), {"browser", "ext", "enabled", "host", "link", "login"})
        self.assertTrue(self.wait(lambda: page.cache is not None))
        for t, b in (("Install Chrome integration", page.b_install), ("Test connection", page.b_test),
                     ("Repair integration", page.b_repair), ("View troubleshooting details", page.b_details)):
            self.assertEqual(b.text(), t)
        i.on_browser({"type": "hello", "browser": "chrome", "extension_version": "0.2.0"})
        page.api.links = lambda: [{"browser": "chrome"}]
        page.probe()
        self.assertTrue(self.wait(lambda: "Working" in page.rows["link"][1].text()))
        page.shutdown()


if __name__ == "__main__":
    unittest.main()
