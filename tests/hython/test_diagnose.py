"""Runs INSIDE Houdini (hython). Issue 4: the USD diagnostic finds why an asset would render flat.

    hython tests/hython/test_diagnose.py
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade

from fabbridge_houdini.usd import diagnose as D

TMP = Path(tempfile.mkdtemp(prefix="fb_diag_"))


def build(name, mat_inside=True, purpose="", tex="tex/base.png", make_tex=True, set_default=True):
    d = TMP / name
    (d / "tex").mkdir(parents=True)
    if make_tex:
        (d / "tex" / "base.png").write_bytes(b"x")
    stage = Usd.Stage.CreateNew(str(d / "asset.usd"))
    root = UsdGeom.Xform.Define(stage, "/plant")
    if set_default:
        stage.SetDefaultPrim(root.GetPrim())
    mesh = UsdGeom.Mesh.Define(stage, "/plant/geo/leaf")
    mpath = "/plant/mtl/leaf" if mat_inside else "/materials/leaf"
    mat = UsdShade.Material.Define(stage, mpath)
    surf = UsdShade.Shader.Define(stage, mpath + "/surf")
    surf.CreateIdAttr("UsdPreviewSurface")
    tx = UsdShade.Shader.Define(stage, mpath + "/base")
    tx.CreateIdAttr("UsdUVTexture")
    tx.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(tex))
    surf.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(tx.CreateOutput("rgb", Sdf.ValueTypeNames.Float3))
    surf.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(0.5)
    mat.CreateSurfaceOutput().ConnectToSource(surf.CreateOutput("surface", Sdf.ValueTypeNames.Token))
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat, UsdShade.Tokens.weakerThanDescendants, purpose) \
        if purpose else UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    stage.GetRootLayer().Save()
    return str(d / "asset.usd")


class DiagnoseTests(unittest.TestCase):
    def test_good_asset_has_no_problem(self):
        d = D.diagnose(build("good"))
        self.assertTrue(d["ok"], d["problems"])
        self.assertEqual(d["default_prim"], "/plant")
        self.assertEqual(d["textures"][0]["exists"], True)
        self.assertTrue(d["materials"][0]["opacity"])
        self.assertEqual(d["materials"][0]["surface"], "UsdPreviewSurface")

    def test_material_outside_the_default_prim(self):
        d = D.diagnose(build("outside", mat_inside=False))
        self.assertTrue(any("outside the defaultPrim" in p for p in d["problems"]), d["problems"])
        self.assertFalse(d["bindings"][0]["target_inside_default_prim"])

    def test_missing_texture_reports_authored_and_resolved(self):
        d = D.diagnose(build("notex", make_tex=False))
        self.assertFalse(d["textures"][0]["exists"])
        self.assertTrue(any("texture not found" in p for p in d["problems"]))
        self.assertTrue(d["textures"][0]["resolved"].endswith("tex/base.png"))

    def test_purpose_only_binding_is_flagged(self):
        d = D.diagnose(build("purpose", purpose="full"))
        self.assertEqual(d["bindings"][0]["purpose"], "full")
        self.assertTrue(any("all-purpose" in p for p in d["problems"]), d["problems"])

    def test_no_default_prim(self):
        d = D.diagnose(build("nodefault", set_default=False))
        self.assertTrue(any("no defaultPrim" in p for p in d["problems"]))

    def test_missing_file_and_report_text(self):
        d = D.diagnose(str(TMP / "nope.usd"))
        self.assertFalse(d["ok"])
        text = D.format_report(D.diagnose(build("txt", mat_inside=False)))
        self.assertIn("RESULT: ", text)
        self.assertIn("bindings", text)

    def test_import_message_note(self):
        from fabbridge_houdini.usd.component import _validation_note
        self.assertEqual(_validation_note(build("fine")), "")
        note = _validation_note(build("flat", mat_inside=False, make_tex=False))
        self.assertIn("render flat", note)
        self.assertIn("Validate asset", note)


if __name__ == "__main__":
    unittest.main()
