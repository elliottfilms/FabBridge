"""Runs INSIDE Houdini (hython). Collect / localise: the scene keeps working after the library is gone.

    hython tests/hython/test_collect.py
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(Path(__file__).parent))

import hou_assets as H
from fabbridge_houdini import collect, importer

TEX = [("Rock_BaseColor.png", "base_color"), ("Rock_Roughness.png", "roughness")]


class PlanTests(unittest.TestCase):
    def test_plan_value(self):
        d = Path(tempfile.mkdtemp())
        (d / "lib" / "A" / "source").mkdir(parents=True)
        (d / "lib" / "A" / "source" / "t_1001.png").write_bytes(b"1")
        (d / "lib" / "A" / "source" / "t_1002.png").write_bytes(b"2")
        root, dest = str(d / "lib"), str(d / "hip" / "fabbridge_assets")
        self.assertIsNone(collect.plan_value("D:/elsewhere/x.png", root, dest))
        copies, new = collect.plan_value(str(d / "lib" / "A" / "source" / "t_<UDIM>.png").replace(chr(92), "/").replace("<UDIM>", "<UDIM>"), root, dest)
        self.assertEqual(new, "$HIP/fabbridge_assets/A/source/t_<UDIM>.png")
        self.assertEqual(sorted(os.path.basename(c[1]) for c in copies), ["t_1001.png", "t_1002.png"])


class CollectTests(unittest.TestCase):
    def test_scene_survives_losing_the_library(self):
        tmp = Path(tempfile.mkdtemp(prefix="fb_collect_"))
        lib = tmp / "library"
        hip = tmp / "shots" / "s010.hip"
        hip.parent.mkdir()
        hou.hipFile.clear(suppress_save_prompt=True)
        a = H.make_asset(lib, "Rock", (0,), TEX, "obj")
        a["uid"] = "fab:rock-collect"
        res = importer.run_import(a, {"target": "component", "library_root": str(lib)})
        self.assertTrue(res["ok"], res)
        hou.hipFile.save(str(hip))
        dry = collect.collect(dry_run=True)
        self.assertTrue(dry["ok"] and dry["files"] >= 2 and dry["parms"] >= 2, dry)
        self.assertFalse((hip.parent / "fabbridge_assets").exists())               # a dry run copies nothing
        out = collect.collect()
        self.assertTrue(out["ok"], out)
        self.assertTrue((hip.parent / "fabbridge_assets").is_dir())
        shutil.move(str(lib), str(tmp / "library_gone"))                           # the library disappears
        node = hou.node(res["nodes"][0])
        raws = [n.parm("file").unexpandedString() for n in node.recursiveGlob("*") if n.type().name() == "mtlximage"]
        self.assertTrue(raws and all(r.startswith("$HIP/fabbridge_assets/") for r in raws), raws)
        self.assertTrue(all(os.path.isfile(n.parm("file").eval()) for n in node.recursiveGlob("*") if n.type().name() == "mtlximage"))
        again = collect.collect()                                                   # idempotent: nothing left to repath
        self.assertEqual(again["parms"], 0)

    def test_unsaved_scene_is_refused(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.assertFalse(collect.collect()["ok"])


if __name__ == "__main__":
    unittest.main()
