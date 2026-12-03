"""Linux browser integration (Chrome / Chromium / Edge / Firefox): per-user native-messaging registration, the Firefox flavour of
the extension, and the status checks. Uses a throwaway HOME, so it never touches the real browser configuration.
(The live round trip with real browsers is exercised by hand / the e2e scripts; branded Chrome 137+ cannot be driven unattended.)"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend import browser_integration as bi          # noqa: E402
from fabbridge.native_host import install as nh                   # noqa: E402


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
class LinuxRegistration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME", "FABBRIDGE_CONFIG_DIR")}
        os.environ["HOME"] = self.tmp.name
        os.environ["XDG_CONFIG_HOME"] = str(Path(self.tmp.name) / ".config")
        os.environ.pop("FABBRIDGE_CONFIG_DIR", None)
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_chrome_manifest_allows_only_the_fabbridge_extension(self):
        m = Path(bi.install_host("chrome"))
        self.assertEqual(m, Path(self.tmp.name) / ".config" / "google-chrome" / "NativeMessagingHosts" / "com.fabbridge.host.json")
        d = json.loads(m.read_text())
        self.assertEqual(d["allowed_origins"], [f"chrome-extension://{nh.extension_id()}/"])
        self.assertNotIn("allowed_extensions", d)
        self.assertEqual(d["type"], "stdio")

    def test_firefox_manifest_uses_allowed_extensions_and_its_own_folder(self):
        m = Path(bi.install_host("firefox"))
        self.assertEqual(m, Path(self.tmp.name) / ".mozilla" / "native-messaging-hosts" / "com.fabbridge.host.json")
        d = json.loads(m.read_text())
        self.assertEqual(d["allowed_extensions"], [nh.FIREFOX_ID])
        self.assertNotIn("allowed_origins", d)

    def test_launcher_is_an_executable_script_that_runs_host_py(self):
        bi.install_host("chrome")
        launcher = nh.native_dir() / "fabbridge_host.sh"
        self.assertTrue(os.access(launcher, os.X_OK))
        text = launcher.read_text()
        self.assertTrue(text.startswith("#!/bin/sh\nexec "))
        self.assertIn("host.py", text)
        self.assertIn('"$@"', text)

    def test_installing_one_browser_leaves_the_others_alone(self):
        bi.install_host("chrome")
        self.assertIsNotNone(nh.registered_for("chrome"))
        self.assertIsNone(nh.registered_for("firefox"))
        self.assertIsNone(nh.registered_for("edge"))

    def test_every_check_passes_after_install_and_remove_undoes_it(self):
        for b in ("chrome", "firefox"):
            bi.install_host(b)
            bad = [(n, d) for n, ok, d in bi.host_checks(b) if not ok]
            self.assertEqual(bad, [], b)
            bi.uninstall_host(b)
            self.assertIsNone(nh.registered_for(b))
            self.assertFalse(all(ok for _, ok, _ in bi.host_checks(b)))

    def test_a_broken_launcher_is_reported(self):
        bi.install_host("firefox")
        (nh.native_dir() / "fabbridge_host.sh").unlink()
        failed = [n for n, ok, _ in bi.host_checks("firefox") if not ok]
        self.assertIn("Launcher", failed)

    def test_cli_register_status_remove(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
        run = lambda *a: subprocess.run([sys.executable, "-m", "fabbridge.native_host.install", *a], capture_output=True, text=True, env=env)
        r = run("--browser", "firefox")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(nh.registered_for("firefox"))
        self.assertIn("firefox", run("--status").stdout)
        self.assertEqual(run("--remove", "--browser", "firefox").returncode, 0)
        self.assertIsNone(nh.registered_for("firefox"))


class FirefoxExtension(unittest.TestCase):
    def test_firefox_manifest_has_no_service_worker_and_a_stable_id(self):
        chrome = json.loads((nh.EXTENSION_DIR / "manifest.json").read_text())
        ff = bi.firefox_manifest(chrome)
        self.assertNotIn("service_worker", ff["background"])
        self.assertEqual(ff["background"]["scripts"], ["background.js"])
        self.assertEqual(ff["browser_specific_settings"]["gecko"]["id"], nh.FIREFOX_ID)
        self.assertNotIn("key", ff)
        self.assertIn("nativeMessaging", ff["permissions"])
        self.assertEqual(chrome["background"], {"service_worker": "background.js"}, "the Chrome manifest must stay untouched")

    @unittest.skipUnless("firefox" in bi.BROWSERS, "Firefox is only offered on Linux")
    def test_staging_builds_a_firefox_folder_and_a_valid_xpi(self):
        with tempfile.TemporaryDirectory() as d:
            dest = bi.stage_extension(Path(d) / "firefox-extension", browser="firefox")
            m = json.loads((dest / "manifest.json").read_text())
            self.assertEqual(m["browser_specific_settings"]["gecko"]["id"], nh.FIREFOX_ID)
            with zipfile.ZipFile(Path(d) / "fabbridge-firefox.xpi") as z:
                self.assertIsNone(z.testzip())
                self.assertIn("manifest.json", z.namelist())          # at the archive root, as Firefox requires
                self.assertIn("background.js", z.namelist())
                self.assertEqual(json.loads(z.read("manifest.json"))["browser_specific_settings"]["gecko"]["id"], nh.FIREFOX_ID)

    def test_staging_for_chrome_keeps_the_original_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            dest = bi.stage_extension(Path(d) / "chrome-extension", browser="chrome")
            self.assertEqual((dest / "manifest.json").read_text(encoding="utf-8"), (nh.EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))

    def test_extension_reports_firefox_by_name(self):
        js = (nh.EXTENSION_DIR / "background.js").read_text(encoding="utf-8")
        self.assertIn('return "firefox"', js)


if __name__ == "__main__":
    unittest.main()
