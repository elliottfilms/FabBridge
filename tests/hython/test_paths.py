"""Runs INSIDE Houdini (hython). Farm-portable paths: nodes carry $VAR/... instead of absolute local paths.

    hython tests/hython/test_paths.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(Path(__file__).parent))

import hou_assets as H
from fabbridge_houdini import importer, paths

LIB = Path(tempfile.mkdtemp(prefix="fb_lib_"))
TEX = [("Rock_BaseColor.png", "base_color"), ("Rock_Roughness.png", "roughness")]


class PurePaths(unittest.TestCase):
    def test_modes(self):
        root = "C:/lib"
        win = "C:" + chr(92) + "lib" + chr(92) + "a" + chr(92) + "b.png"                      # a Windows path with backslashes
        self.assertEqual(paths.portable_path(win, "absolute", root), "C:/lib/a/b.png")
        self.assertEqual(paths.portable_path(win, "env", root, "QUIXEL_LIB"), "$QUIXEL_LIB/a/b.png")
        self.assertEqual(paths.portable_path("C:/LIB/a/b.png", "env", root, "$Q"), "$Q/a/b.png")          # case-insensitive, $ tolerated
        self.assertEqual(paths.portable_path("D:/other/b.png", "env", root), "D:/other/b.png")            # outside the library
        self.assertEqual(paths.portable_path("C:/lib/a/b.png", "hip", root, base="C:/lib/scenes"), "$HIP/../a/b.png")
        self.assertEqual(paths.portable_path("C:/lib/a/b.png", "job", root, base="C:/lib"), "$JOB/a/b.png")
        self.assertEqual(paths.portable_path("C:/lib/a/b.png", "hip", root, base=""), "C:/lib/a/b.png")
        self.assertEqual(paths.portable_path("C:/lib/a/b.png", "env", ""), "C:/lib/a/b.png")


class InHoudini(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_component_import_writes_the_variable_and_still_cooks(self):
        a = H.make_asset(LIB, "Rock", (0,), TEX, "obj")
        a["uid"] = "fab:rock-1"
        res = importer.run_import(a, {"target": "component", "path_mode": "env", "path_var": "QUIXEL_LIB", "library_root": str(LIB)})
        self.assertTrue(res["ok"], res)
        self.assertEqual(hou.getenv("QUIXEL_LIB").replace("\\", "/"), str(LIB).replace("\\", "/"))
        files = [n.parm("file").eval() for n in hou.node(res["nodes"][0]).recursiveGlob("*") if n.type().name() == "mtlximage"]
        raw = [n.parm("file").unexpandedString() for n in hou.node(res["nodes"][0]).recursiveGlob("*") if n.type().name() == "mtlximage"]
        self.assertTrue(raw and all(r.startswith("$QUIXEL_LIB/") for r in raw), raw)
        self.assertTrue(all(os.path.isfile(f) for f in files), files)             # the variable expands to a real file

    def test_absolute_mode_is_unchanged(self):
        a = H.make_asset(LIB, "Rock2", (0,), TEX, "obj")
        a["uid"] = "fab:rock-2"
        res = importer.run_import(a, {"target": "component"})
        self.assertTrue(res["ok"], res)
        raw = [n.parm("file").unexpandedString() for n in hou.node(res["nodes"][0]).recursiveGlob("*") if n.type().name() == "mtlximage"]
        self.assertTrue(raw and not any(r.startswith("$") for r in raw), raw)


if __name__ == "__main__":
    unittest.main()
