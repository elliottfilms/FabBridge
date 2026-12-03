"""Runs INSIDE Houdini (hython). Real-world scale: a centimetre USD must not arrive 100x too big.

    hython tests/hython/test_units.py
"""
import sys
import tempfile
import unittest
from pathlib import Path

import hou
from pxr import Usd, UsdGeom

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge_houdini import importer, units

TMP = Path(tempfile.mkdtemp(prefix="fb_units_"))


def usd(name, mpu, size):
    p = TMP / f"{name}.usda"
    st = Usd.Stage.CreateNew(str(p))
    UsdGeom.SetStageMetersPerUnit(st, mpu)
    x = UsdGeom.Xform.Define(st, "/a")
    st.SetDefaultPrim(x.GetPrim())
    UsdGeom.Cube.Define(st, "/a/c").GetSizeAttr().Set(size)
    st.Save()
    return str(p)


class UnitTests(unittest.TestCase):
    def test_factor(self):
        self.assertAlmostEqual(units.factor(usd("cm", 0.01, 100.0), {}), 0.01)
        self.assertAlmostEqual(units.factor(usd("m", 1.0, 1.0), {}), 1.0)
        self.assertAlmostEqual(units.factor(usd("cm2", 0.01, 100.0), {"scene_meters_per_unit": 0.01}), 1.0)   # cm scene: no scaling
        self.assertAlmostEqual(units.factor("x.fbx", {}), 0.01)
        self.assertAlmostEqual(units.factor("x.fbx", {"scene_meters_per_unit": 0.01}), 1.0)
        self.assertAlmostEqual(units.factor("x.glb", {}), 1.0)
        self.assertAlmostEqual(units.factor("x.usd", {}), 1.0)                      # unreadable: left alone

    def test_import_scale_keeps_user_override(self):
        self.assertAlmostEqual(importer.import_scale("a.fbx", {"import_scale": 0.5}), 0.5)
        self.assertAlmostEqual(importer.import_scale("a.fbx", {}), 0.01)

    def test_reference_import_is_the_right_size(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        p = usd("tree_cm", 0.01, 200.0)                      # a 2 m cube authored in centimetres
        asset = {"uid": "u1", "name": "Tree", "meshes": [{"file": p, "format": "usd", "lod": None}], "textures": []}
        res = importer.run_import(asset, {"target": "stage"})
        self.assertTrue(res["ok"], res)
        self.assertIn("scaled", res["message"])
        top = hou.node(res["nodes"][-1])
        top.cook(force=True)
        bb = UsdGeom.BBoxCache(0, ["default"]).ComputeWorldBound(top.stage().GetDefaultPrim() or top.stage().GetPseudoRoot()).ComputeAlignedRange()
        self.assertAlmostEqual(bb.GetSize()[0], 2.0, places=3)

    def test_metre_scene_option_in_centimetre_scene_keeps_size(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        p = usd("tree_cm2", 0.01, 200.0)
        asset = {"uid": "u2", "name": "Tree2", "meshes": [{"file": p, "format": "usd", "lod": None}], "textures": []}
        res = importer.run_import(asset, {"target": "stage", "scene_meters_per_unit": 0.01})
        self.assertTrue(res["ok"], res)
        self.assertNotIn("scaled", res["message"])


if __name__ == "__main__":
    unittest.main()
