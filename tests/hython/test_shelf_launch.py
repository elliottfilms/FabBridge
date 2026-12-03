"""Runs INSIDE Houdini (hython): the shelf tool's real behaviour against the REAL desktop app, in an isolated data folder.

    hython tests/hython/test_shelf_launch.py

Starts FabBridge (its own throw-away config + library, so the user's real app and library are untouched), checks that
``launcher.open_app`` launches it, that this Houdini session connects automatically and is marked active, that a second
click raises the running app instead of starting another, and that closing the app does not hurt Houdini.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(tempfile.mkdtemp(prefix="fb_shelf_"))
os.environ["FABBRIDGE_CONFIG_DIR"] = str(TMP / "cfg")
os.environ["FABBRIDGE_LIBRARY_DIR"] = str(TMP / "lib")
os.environ["FABBRIDGE_APP"] = str(ROOT / "FabBridge.pyw")
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge_houdini import launcher, protocol as P, session


def wait_for(cond, secs=40):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return cond()


class ShelfLaunch(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        session.disconnect()
        ep = P.read_endpoint(str(TMP / "cfg"))
        if ep and P.pid_alive(ep["pid"]):
            import subprocess
            subprocess.run(["taskkill", "/PID", str(ep["pid"]), "/T", "/F"], capture_output=True)

    def test_01_click_launches_and_connects_without_any_further_step(self):
        cfg = str(TMP / "cfg")
        self.assertIsNone(launcher.app_running(cfg))
        # the token does not exist yet on a first run: the app creates it, the client keeps waiting for it
        what = launcher.open_app(token_dir=cfg)
        self.assertEqual(what, "launched")
        self.assertTrue(wait_for(lambda: session.status()[0] == "connected"), session.status())
        ep = launcher.app_running(cfg)
        self.assertIsNotNone(ep)
        print("app pid", ep["pid"], "port", ep["port"], "status", session.status())

    def test_02_second_click_raises_instead_of_starting_another(self):
        cfg = str(TMP / "cfg")
        before = P.read_endpoint(cfg)["pid"]
        self.assertEqual(launcher.open_app(token_dir=cfg), "raised")
        time.sleep(1.0)
        self.assertEqual(P.read_endpoint(cfg)["pid"], before)
        self.assertEqual(session.status()[0], "connected")

    def test_03_closing_the_app_leaves_houdini_fine_and_it_reconnects_to_a_new_one(self):
        import subprocess
        cfg = str(TMP / "cfg")
        pid = P.read_endpoint(cfg)["pid"]
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        self.assertTrue(wait_for(lambda: session.status()[0] != "connected", 20))
        hou.node("/obj").createNode("geo").destroy()                 # Houdini is perfectly alive
        self.assertIsNone(launcher.app_running(cfg))                 # the stale bridge.json is recognised as stale
        self.assertEqual(launcher.open_app(token_dir=cfg), "launched")
        self.assertTrue(wait_for(lambda: session.status()[0] == "connected"), session.status())


if __name__ == "__main__":
    unittest.main(verbosity=2)
