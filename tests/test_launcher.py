import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge_houdini import launcher


class CleanEnvironment(unittest.TestCase):
    """Runs on every OS: the Linux scenario uses POSIX data, the Windows one only runs on Windows."""

    @unittest.skipUnless(sys.platform == "win32", "Windows path semantics")
    def test_windows_houdini_python_qt_and_path_are_stripped(self):
        hfs = "C:\Program Files\Side Effects Software\Houdini 21.0.596"
        env = {"PYTHONHOME": hfs + "\python311", "PYTHONPATH": "x", "QT_PLUGIN_PATH": hfs + "\bin", "HFS": hfs,
               "HH": hfs + "\houdini", "HOUDINI_PATH": "a", "OCIO": "C:/OCIO/x.ocio", "TEMP": "C:\Temp",
               "Path": os.pathsep.join([hfs + "\bin", "C:\Windows\system32", hfs + "\python311",
                                        "C:\Program Files\Side Effects Software\Houdini 22.0.466\bin",
                                        "C:\Tools\ffmpeg\bin", ""])}
        out = launcher.clean_environment(env)
        for gone in ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "HFS", "HH", "HOUDINI_PATH"):
            self.assertNotIn(gone, out, gone)
        self.assertEqual(out["Path"].split(os.pathsep), ["C:\Windows\system32", "C:\Tools\ffmpeg\bin"])
        self.assertEqual((out["OCIO"], out["TEMP"]), ("C:/OCIO/x.ocio", "C:\Temp"))

    def linux_env(self, **extra):
        env = {"HFS": "/opt/hfs21.0.596", "HH": "/opt/hfs21.0.596/houdini", "HOUDINI_PATH": "a",
               "PYTHONHOME": "/opt/hfs21.0.596/python", "PYTHONPATH": "p", "QT_PLUGIN_PATH": "/opt/hfs21.0.596/qt",
               "QT_QPA_PLATFORM": "offscreen",
               "PATH": os.pathsep.join(["/opt/hfs21.0.596/bin", "/usr/bin", "/opt/hfs21.0.596/python/bin",
                                        "/home/me/houdini-tools/bin", "/usr/local/bin"]),
               "LD_LIBRARY_PATH": "/opt/hfs21.0.596/dsolib:/usr/lib64/custom",
               "HOME": "/home/me", "DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": "/run/user/1000",
               "OCIO": "/studio/config.ocio"}
        env.update(extra)
        return env

    def test_linux_library_path_is_cleaned_not_just_path(self):
        out = launcher.clean_environment(self.linux_env())
        self.assertEqual(out["LD_LIBRARY_PATH"], "/usr/lib64/custom")           # Houdini's dsolib gone, user's kept
        self.assertEqual(out["PATH"].split(os.pathsep), ["/usr/bin", "/home/me/houdini-tools/bin", "/usr/local/bin"])
        for gone in ("HFS", "HH", "HOUDINI_PATH", "PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM"):
            self.assertNotIn(gone, out, gone)

    def test_linux_session_variables_survive(self):
        out = launcher.clean_environment(self.linux_env())
        for keep in ("HOME", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "OCIO"):
            self.assertEqual(out[keep], self.linux_env()[keep], keep)        # the GUI needs the display session

    def test_emptied_preload_and_library_vars_are_removed(self):
        out = launcher.clean_environment(self.linux_env(LD_LIBRARY_PATH="/opt/hfs21.0.596/dsolib",
                                                        LD_PRELOAD="/opt/hfs21.0.596/dsolib/libx.so",
                                                        DYLD_LIBRARY_PATH="/opt/hfs21.0.596/dsolib"))
        for gone in ("LD_LIBRARY_PATH", "LD_PRELOAD", "DYLD_LIBRARY_PATH"):
            self.assertNotIn(gone, out, gone)

    def test_standard_install_location_is_recognised_even_without_hfs(self):
        env = self.linux_env(LD_LIBRARY_PATH="/opt/hfs21.0.596/dsolib:/usr/lib64/custom")
        del env["HFS"]
        self.assertEqual(launcher.clean_environment(env)["LD_LIBRARY_PATH"], "/usr/lib64/custom")

    def test_input_is_not_mutated_and_hfs_can_be_given(self):
        env = {"PATH": "/opt/hfs21/bin" + os.pathsep + "/usr/bin", "HOME": "/home/x"}
        out = launcher.clean_environment(env, hfs="/opt/hfs21")
        self.assertEqual(out["PATH"], "/usr/bin")
        self.assertEqual(env["PATH"], "/opt/hfs21/bin" + os.pathsep + "/usr/bin")


class FindCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self._saved = {k: os.environ.get(k) for k in ("FABBRIDGE_APP", "FABBRIDGE_HOUDINI")}
        for k in self._saved:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v
        self.tmp.cleanup()

    def venv_python(self, root: Path) -> Path:
        d = root / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
        d.mkdir(parents=True)
        py = d / ("pythonw.exe" if sys.platform == "win32" else "python")
        py.write_bytes(b"")
        return py

    def test_pyw_uses_the_venv_next_to_it(self):
        (self.t / "FabBridge.pyw").write_text("x")
        py = self.venv_python(self.t)
        os.environ["FABBRIDGE_APP"] = str(self.t / "FabBridge.pyw")
        self.assertEqual(launcher.find_command(), [str(py), str(self.t / "FabBridge.pyw")])

    def test_found_from_the_package_location(self):
        (self.t / "FabBridge.pyw").write_text("x")
        (self.t / "houdini").mkdir()
        py = self.venv_python(self.t)
        os.environ["FABBRIDGE_HOUDINI"] = str(self.t / "houdini")
        self.assertEqual(launcher.find_command()[0], str(py))

    def test_built_executable_is_used_directly(self):
        exe = self.t / "FabBridge.exe"
        exe.write_bytes(b"")
        os.environ["FABBRIDGE_APP"] = str(exe)
        self.assertEqual(launcher.find_command(), [str(exe)])

    def test_errors_say_what_to_do(self):
        os.environ["FABBRIDGE_APP"] = str(self.t / "nope.pyw")
        with self.assertRaisesRegex(launcher.LauncherError, "FABBRIDGE_APP"):
            launcher.find_command()
        (self.t / "FabBridge.pyw").write_text("x")
        os.environ["FABBRIDGE_APP"] = str(self.t / "FabBridge.pyw")        # launcher present, no venv
        with self.assertRaisesRegex(launcher.LauncherError, "Python environment was not found"):
            launcher.find_command()

    def test_launch_reports_a_command_that_cannot_start(self):
        with self.assertRaisesRegex(launcher.LauncherError, "Could not start"):
            launcher.launch(command=[str(self.t / "does-not-exist.exe")])

    def test_launch_is_detached_with_a_clean_environment(self):
        marker = self.t / "env.json"
        stub = self.t / "stub.py"
        stub.write_text("import json,os,sys\njson.dump(dict(os.environ), open(sys.argv[1], 'w'))\n")
        env = {**os.environ, "PYTHONPATH": "poison", "QT_PLUGIN_PATH": "poison", "HFS": "C:/hfs"}
        proc = launcher.launch(command=[sys.executable, str(stub), str(marker)], env=env)
        proc.wait(timeout=20)
        import json
        got = json.loads(marker.read_text())
        for gone in ("PYTHONPATH", "QT_PLUGIN_PATH", "HFS"):
            self.assertNotIn(gone, got)


if __name__ == "__main__":
    unittest.main()
