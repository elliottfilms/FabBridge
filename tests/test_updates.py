import hashlib
import io
import json
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend import updates as U  # noqa: E402


def package(version: str, marker: str = "new", extra: dict | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("src/fabbridge/__init__.py", f'__version__ = "{version}"\n')
        z.writestr("src/fabbridge/marker.txt", marker)
        z.writestr("FabBridge.pyw", "# launcher\n")
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return buf.getvalue()


def manifest(version, data, channel="stable", min_supported="0.0.0", url="https://x.test/p.zip", sha=None):
    return {"schema": 1, "channels": {channel: {"version": version, "date": "2026-12-03", "notes": "notes here",
            "min_supported": min_supported, "packages": {"any": {"url": url, "sha256": sha or hashlib.sha256(data).hexdigest(), "size": len(data)}}}}}


class Env:
    def __init__(self, current="0.2.0", pkg=None, man=None, channel="stable"):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.app, self.data = Path(self.tmp.name) / "app", Path(self.tmp.name) / "data"
        (self.app / "src" / "fabbridge").mkdir(parents=True)
        (self.app / "src" / "fabbridge" / "marker.txt").write_text("old")
        (self.app / "FabBridge.pyw").write_text("# old launcher\n")
        self.lib = Path(self.tmp.name) / "library"                       # must survive everything
        self.lib.mkdir()
        (self.lib / "asset.bin").write_text("precious")
        self.pkg = pkg if pkg is not None else package("0.3.0")
        self.man = man or manifest("0.3.0", self.pkg)
        self.served = {"https://x.test/m.json": json.dumps(self.man).encode(), "https://x.test/p.zip": self.pkg}
        self.mgr = U.UpdateManager(self.app, self.data, current, "https://x.test/m.json", channel,
                                   get=lambda url, limit: self.served[url], plat="windows-x86_64")

    def close(self):
        self.tmp.cleanup()


class VersionAndPlatform(unittest.TestCase):
    def test_ordering(self):
        v = U.parse_version
        self.assertLess(v("0.2.0"), v("0.10.0"))
        self.assertLess(v("1.0.0-beta.2"), v("1.0.0"))
        self.assertLess(v("1.0.0-beta.1"), v("1.0.0-beta.2"))
        self.assertEqual(v("v1.2"), v("1.2.0"))

    def test_platform_keys(self):
        self.assertEqual(U.platform_key("Windows", "AMD64"), "windows-x86_64")
        self.assertEqual(U.platform_key("Linux", "x86_64"), "linux-x86_64")
        self.assertEqual(U.platform_key("Linux", "aarch64"), "linux-arm64")


class GitHubSource(unittest.TestCase):
    def test_repository_shortcuts_become_the_releases_api_url(self):
        api = "https://api.github.com/repos/me/fabbridge/releases"
        for src in ("me/fabbridge", "https://github.com/me/fabbridge", "https://github.com/me/fabbridge.git", "https://github.com/me/fabbridge/releases"):
            self.assertEqual(U.normalize_source(src), api, src)
        self.assertEqual(U.normalize_source("https://x.test/manifest.json"), "https://x.test/manifest.json")
        self.assertEqual(U.normalize_source(""), "")

    def test_github_release_end_to_end_with_a_digest(self):
        pkg = package("0.3.0")
        sha = hashlib.sha256(pkg).hexdigest()
        rel = [{"tag_name": "v0.3.0", "prerelease": False, "published_at": "2026-12-03T10:00:00Z", "body": "Notes",
                "assets": [{"name": "fabbridge-0.3.0-any.zip", "browser_download_url": "https://x.test/p.zip", "size": len(pkg), "digest": "sha256:" + sha}]}]
        e = Env()
        e.mgr.source = U.normalize_source("me/fabbridge")
        e.served["https://api.github.com/repos/me/fabbridge/releases"] = json.dumps(rel).encode()
        info = e.mgr.check()
        self.assertTrue(info.available)
        e.mgr.apply(e.mgr.download(info.release), info.release)
        self.assertEqual((e.app / "src" / "fabbridge" / "marker.txt").read_text(), "new")
        e.close()


class Check(unittest.TestCase):
    def test_available_up_to_date_and_mandatory(self):
        e = Env()
        i = e.mgr.check()
        self.assertTrue(i.available)
        self.assertEqual((i.release.version, i.release.notes, i.release.date), ("0.3.0", "notes here", "2026-12-03"))
        self.assertFalse(i.mandatory)
        e.mgr.current = "0.3.0"
        self.assertEqual(e.mgr.check().state, "up_to_date")
        e2 = Env(man=manifest("0.5.0", package("0.5.0"), min_supported="0.4.0"), pkg=package("0.5.0"))
        self.assertTrue(e2.mgr.check().mandatory)
        e.close(); e2.close()

    def test_not_configured_unsupported_platform_and_bad_source(self):
        e = Env()
        e.mgr.source = ""
        self.assertEqual(e.mgr.check().state, "not_configured")
        e.mgr.source = "https://x.test/m.json"
        e.mgr.plat = "linux-arm64"
        e.served["https://x.test/m.json"] = json.dumps({"schema": 1, "channels": {"stable": {"version": "9.0.0", "packages": {
            "windows-x86_64": {"url": "https://x.test/w.zip", "sha256": "00"}}}}}).encode()
        self.assertEqual(e.mgr.check().state, "unsupported_platform")
        e.served["https://x.test/m.json"] = b"not json"
        self.assertEqual(e.mgr.check().state, "error")
        e.close()

    def test_channels_are_separate_and_snooze_works(self):
        e = Env(channel="beta")
        self.assertEqual(e.mgr.check().state, "unsupported_platform")      # only stable is published
        e.mgr.channel = "stable"
        e.mgr.remind_later(1)
        self.assertEqual(e.mgr.check().state, "up_to_date")                # snoozed
        self.assertTrue(e.mgr.check(force=True).available)
        e.close()

    def test_github_releases_format(self):
        data = [{"tag_name": "v0.4.0-beta.1", "prerelease": True, "published_at": "2026-12-05T00:00:00Z", "body": "beta",
                 "assets": [{"name": "fabbridge-0.4.0-any.zip", "browser_download_url": "https://x/b.zip", "size": 1, "digest": "sha256:" + "ab" * 32}]},
                {"tag_name": "v0.3.0", "prerelease": False, "published_at": "2026-12-03T00:00:00Z", "body": "stable\nmin_supported: 0.2.0",
                 "assets": [{"name": "fabbridge-0.3.0-any.zip", "browser_download_url": "https://x/s.zip", "size": 2, "digest": "sha256:" + "cd" * 32}]}]
        s = U.parse_github_releases(data, "stable", "linux-x86_64")
        b = U.parse_github_releases(data, "beta", "linux-x86_64")
        self.assertEqual((s.version, s.min_supported, s.url), ("0.3.0", "0.2.0", "https://x/s.zip"))
        self.assertEqual(b.version, "0.4.0-beta.1")


class DownloadAndApply(unittest.TestCase):
    def test_full_update_then_confirm_keeps_settings_and_library(self):
        e = Env()
        rel = e.mgr.check().release
        tree = e.mgr.download(rel)
        e.mgr.apply(tree, rel)
        self.assertEqual((e.app / "src" / "fabbridge" / "marker.txt").read_text(), "new")
        self.assertEqual((e.lib / "asset.bin").read_text(), "precious")
        self.assertEqual(e.mgr.state.get("pending"), "0.3.0")
        U.UpdateManager(e.app, e.data, "0.3.0").confirm_started()
        self.assertIsNone(U.UpdateState(e.data / "update_state.json").get("pending"))
        e.close()

    def test_tampered_or_unverifiable_packages_are_refused(self):
        e = Env()
        rel = e.mgr.check().release
        e.served["https://x.test/p.zip"] = e.pkg + b"x"
        with self.assertRaisesRegex(OSError, "SHA-256|bytes"):
            e.mgr.download(rel)
        rel.sha256 = ""
        with self.assertRaisesRegex(OSError, "no SHA-256"):
            e.mgr.download(rel)
        self.assertEqual((e.app / "src" / "fabbridge" / "marker.txt").read_text(), "old")
        e.close()

    def test_zip_slip_is_refused(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("../evil.txt", "x")
        pkg = buf.getvalue()
        e = Env(pkg=pkg)
        with self.assertRaisesRegex(OSError, "unsafe path"):
            e.mgr.download(e.mgr.check().release)
        self.assertFalse((e.app.parent / "evil.txt").exists())
        e.close()

    def test_manual_rollback_restores_the_previous_version(self):
        e = Env()
        rel = e.mgr.check().release
        e.mgr.apply(e.mgr.download(rel), rel)
        self.assertTrue(e.mgr.rollback())
        self.assertEqual((e.app / "src" / "fabbridge" / "marker.txt").read_text(), "old")
        self.assertEqual((e.app / "FabBridge.pyw").read_text(), "# old launcher\n")
        self.assertEqual((e.lib / "asset.bin").read_text(), "precious")
        e.close()

    def test_a_version_that_never_confirms_is_rolled_back_automatically(self):
        e = Env()
        rel = e.mgr.check().release
        e.mgr.apply(e.mgr.download(rel), rel)
        self.assertFalse(U.maybe_rollback(e.app, e.data, "0.3.0"))         # first launch of the new version
        self.assertFalse(U.maybe_rollback(e.app, e.data, "0.3.0"))         # second
        self.assertTrue(U.maybe_rollback(e.app, e.data, "0.3.0"))          # third, still unconfirmed: back to 0.2.0
        self.assertEqual((e.app / "src" / "fabbridge" / "marker.txt").read_text(), "old")
        e.close()

    def test_confirmed_version_is_never_rolled_back(self):
        e = Env()
        rel = e.mgr.check().release
        e.mgr.apply(e.mgr.download(rel), rel)
        U.maybe_rollback(e.app, e.data, "0.3.0")
        U.UpdateManager(e.app, e.data, "0.3.0").confirm_started()
        for _ in range(5):
            self.assertFalse(U.maybe_rollback(e.app, e.data, "0.3.0"))
        self.assertEqual((e.app / "src" / "fabbridge" / "marker.txt").read_text(), "new")
        e.close()

    def test_release_tool_builds_a_package_the_manager_accepts(self):
        import subprocess
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            r = subprocess.run([sys.executable, str(ROOT / "tools" / "make_release.py"), "--out", d, "--base-url", "https://x.test", "--notes", "hi"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            man = json.loads((Path(d) / "manifest.json").read_text())
            rel = U.parse_manifest(man, "stable", "linux-x86_64")
            pkg = next(Path(d).glob("fabbridge-*-any.zip"))
            self.assertEqual(rel.sha256, hashlib.sha256(pkg.read_bytes()).hexdigest())
            with zipfile.ZipFile(pkg) as z:
                names = z.namelist()
            self.assertIn("src/fabbridge/__init__.py", names)
            self.assertFalse([n for n in names if "__pycache__" in n or n.startswith(("tests/", ".venv"))])


if __name__ == "__main__":
    unittest.main()
