"""Linux-first checks that can run on any OS: static audit for Windows-only code, Houdini-prefs discovery logic,
and the Linux installer script (syntax + dry-run + generated files, using a throwaway HOME)."""
import configparser
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "package"))

import install_package

def _find_shell():
    found = shutil.which("bash") or shutil.which("sh")
    if found:
        return found
    for cand in (r"C:\Program Files\Gitinash.exe", r"C:\Program Files (x86)\Gitinash.exe"):
        if os.path.exists(cand):                 # Git for Windows' bash: lets Windows run the Linux script tests
            return cand
    return None


SH = _find_shell()


class NoWindowsOnlyCode(unittest.TestCase):
    """Anything Windows-specific in shipped code must be behind an explicit sys.platform branch."""
    FORBIDDEN = re.compile(r"os\.startfile|\bwinreg\b|\bmsvcrt\b|ctypes\.windll|\bwindll\b|WScript|win32api|pywin32")

    def shipped_python(self):
        for base in (ROOT / "src", ROOT / "houdini" / "scripts", ROOT / "houdini" / "package", ROOT / "houdini" / "tools"):
            yield from base.rglob("*.py")

    def test_no_windows_only_apis(self):
        bad = [f"{p.relative_to(ROOT)}:{i}: {line.strip()}" for p in self.shipped_python() if p.name not in ("registry.py", "winstyle.py")   # the guarded homes of winreg / DWM (both return at once off Windows)
               for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if self.FORBIDDEN.search(line)]
        self.assertEqual(bad, [])

    def test_every_platform_branch_has_a_non_windows_alternative(self):
        for rel in ("src/fabbridge/config.py", "src/fabbridge/protocol.py",
                    "houdini/scripts/python/fabbridge_houdini/launcher.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn('sys.platform == "win32"', text, rel)
            self.assertRegex(text, r'(darwin|XDG_CONFIG_HOME|\.venv.{0,6}"bin")', rel + " has no POSIX path")

    def test_no_hardcoded_drive_letters_or_user_dirs_outside_docs(self):
        pat = re.compile(r"""["'][A-Za-z]:[\\/]""")
        offenders = []
        for p in self.shipped_python():
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#")[0]
                if pat.search(code) and "Documents" not in code and "Users" not in code:
                    offenders.append(f"{p.relative_to(ROOT)}:{i}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_settings_default_directories_are_xdg_on_linux(self):
        import fabbridge.config as cfg
        saved = cfg.sys.platform
        env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME")}
        try:
            cfg.sys.platform = "linux"
            os.environ["XDG_CONFIG_HOME"] = "/xdg/config"
            os.environ["XDG_CACHE_HOME"] = "/xdg/cache"
            self.assertEqual(cfg._default_config_dir().as_posix(), "/xdg/config/FabBridge")
            self.assertEqual(cfg._default_cache_dir().as_posix(), "/xdg/cache/FabBridge")
            del os.environ["XDG_CONFIG_HOME"]
            self.assertEqual(cfg._default_config_dir(), Path.home() / ".config" / "FabBridge")
        finally:
            cfg.sys.platform = saved
            for k, v in env.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v

    def test_app_and_houdini_agree_on_the_config_dir(self):
        """The Houdini side reads the shared token from the same place the app writes it."""
        import fabbridge.config as cfg
        import fabbridge.protocol as proto
        for plat in ("linux", "darwin", "win32"):
            cfg.sys.platform = proto.sys.platform = plat
            try:
                if plat == "win32" and sys.platform != "win32":
                    continue                       # Path flavour differs; covered natively on Windows
                self.assertEqual(cfg._default_config_dir(), proto.config_dir(), plat)
            finally:
                cfg.sys.platform = proto.sys.platform = sys.platform


class HoudiniPrefsDiscovery(unittest.TestCase):
    def test_per_platform_locations(self):
        home = Path("/home/me")
        self.assertEqual(install_package.prefs_candidates("21.0", home, "linux", {}), [home / "houdini21.0"])
        self.assertEqual(install_package.prefs_candidates("21.0", home, "darwin", {}),
                         [home / "Library" / "Preferences" / "houdini" / "21.0"])
        self.assertEqual(install_package.prefs_candidates("21.0", home, "win32", {}),
                         [home / "Documents" / "houdini21.0"])

    def test_houdini_user_pref_dir_override_wins_and_expands_hver(self):
        got = install_package.prefs_candidates("21.0", Path("/h"), "linux", {"HOUDINI_USER_PREF_DIR": "/data/houdini__HVER__"})
        self.assertEqual(got[0].as_posix(), "/data/houdini21.0")
        self.assertEqual(got[1], Path("/h/houdini21.0"))

    def test_find_prefs_and_cli(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            self.assertIsNone(install_package.find_prefs("21.0", home=home, platform="linux", env={}))
            (home / "houdini21.0").mkdir()
            self.assertEqual(install_package.find_prefs("21.0", home=home, platform="linux", env={}), home / "houdini21.0")
            self.assertEqual(install_package.main([str(home / "houdini21.0")]), 0)
            self.assertTrue((home / "houdini21.0" / "packages" / "fabbridge.json").is_file())
            self.assertEqual(install_package.main([]), 2)                        # needs a folder or --houdini
            self.assertEqual(install_package.main(["--houdini", "99.9"]), 2)     # clear failure, not a crash


@unittest.skipUnless(SH, "needs a POSIX shell (bash/sh)")
class LinuxInstaller(unittest.TestCase):
    SCRIPT = ROOT / "packaging" / "linux" / "install.sh"

    def sh(self, *args, home=None):
        env = {**os.environ, "HOME": str(home or tempfile.gettempdir()), "XDG_DATA_HOME": str(Path(home) / "share") if home else ""}
        if not home:
            env.pop("XDG_DATA_HOME")
        return subprocess.run([SH, self.SCRIPT.as_posix(), *args], capture_output=True, text=True, env=env, timeout=60)

    def test_syntax_is_valid_posix_sh(self):
        r = subprocess.run([SH, "-n", self.SCRIPT.as_posix()], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.SCRIPT.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#!/bin/sh"))
        self.assertNotIn("\r\n", text, "CRLF line endings break shell scripts on Linux")
        for bashism in ("[[ ", "function ", "source ", "local "):
            self.assertNotIn(bashism, text, f"bashism {bashism!r} in a #!/bin/sh script")

    def test_dry_run_changes_nothing_and_shows_the_plan(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.sh("--dry-run", "--houdini", "21.0", "--python", "python3", home=d)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout
            self.assertIn("-m venv", out)
            self.assertRegex(out, r"pip install (--no-index .*)?-r")      # offline form when wheels/ exists
            self.assertIn("install_package.py --houdini 21.0", out)
            self.assertIn("fabbridge.desktop", out)
            self.assertEqual(list(Path(d).rglob("*")), [], "dry run must not create anything")

    def test_generated_launcher_and_desktop_entry(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.sh("--no-venv", home=d)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
            wrapper = Path(d) / ".local" / "bin" / "fabbridge"
            desktop = Path(d) / "share" / "applications" / "fabbridge.desktop"
            self.assertTrue(wrapper.is_file() and desktop.is_file())
            body = wrapper.read_text()
            self.assertTrue(body.startswith("#!/bin/sh\nexec "))
            self.assertIn("FabBridge.pyw", body)
            self.assertIn('"$@"', body)                                         # arguments are passed through
            cp = configparser.ConfigParser(interpolation=None)
            cp.optionxform = str
            cp.read_string(desktop.read_text())
            e = cp["Desktop Entry"]
            self.assertEqual((e["Type"], e["Name"], e["Terminal"]), ("Application", "FabBridge", "false"))
            self.assertTrue(e["Exec"].endswith("fabbridge"))
            self.assertTrue(e["Icon"].endswith("src/fabbridge/resources/fabbridge.png"))
            self.assertTrue((ROOT / "src" / "fabbridge" / "resources" / "fabbridge.png").is_file())
            if os.name == "posix":
                self.assertTrue(os.access(wrapper, os.X_OK))

    def test_uninstall_removes_only_what_it_installed(self):
        with tempfile.TemporaryDirectory() as d:
            self.sh("--no-venv", home=d)
            keep = Path(d) / "FabBridge" / "Library"
            keep.mkdir(parents=True)
            (keep / "asset.json").write_text("{}")
            r = self.sh("--uninstall", home=d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((Path(d) / ".local" / "bin" / "fabbridge").exists())
            self.assertFalse((Path(d) / "share" / "applications" / "fabbridge.desktop").exists())
            self.assertTrue((keep / "asset.json").exists())                      # the library is never touched

    def test_bad_options_fail_clearly(self):
        r = self.sh("--bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option", r.stderr)


if __name__ == "__main__":
    unittest.main()
