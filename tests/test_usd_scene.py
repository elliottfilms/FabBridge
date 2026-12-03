"""Authored USD scenes (Quixel / Megaplants trees: point-instanced leaves + authored materials) must not be flattened.

Needs ``pxr``, which only Houdini's Python ships, so these tests skip in the app's venv. Run them with hython:
    hython tests/test_usd_scene.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

try:
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade
    HAVE_PXR = True
except ImportError:
    HAVE_PXR = False

from fabbridge_houdini.usd.component import plan_component, scene_features, variant_names      # noqa: E402


def make_scene(path: str, instancer: bool, material: bool, roots: int = 1, default: bool = True) -> None:
    st = Usd.Stage.CreateNew(path)
    names = ["Tree"] + [f"Extra{i}" for i in range(roots - 1)]
    for n in names:
        UsdGeom.Xform.Define(st, f"/{n}")
    if default:
        st.SetDefaultPrim(st.GetPrimAtPath("/Tree"))
    mesh = UsdGeom.Mesh.Define(st, "/Tree/Trunk")
    mesh.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0)])
    mesh.CreateFaceVertexCountsAttr([3])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
    if material:
        UsdShade.Material.Define(st, "/Tree/Materials/Bark")
    if instancer:
        pi = UsdGeom.PointInstancer.Define(st, "/Tree/Leaves")
        proto = UsdGeom.Xform.Define(st, "/Tree/Leaves/Prototypes/Leaf")
        pi.CreatePrototypesRel().SetTargets([proto.GetPath()])
        pi.CreateProtoIndicesAttr([0, 0])
        pi.CreatePositionsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 1, 1)])
    st.GetRootLayer().Save()


@unittest.skipUnless(HAVE_PXR, "needs pxr (run with hython)")
class SceneFeatures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def f(self, name):
        return os.path.join(self.tmp.name, name)

    def test_instanced_tree_is_native(self):
        make_scene(self.f("a.usda"), instancer=True, material=True)
        r = scene_features(self.f("a.usda"))
        self.assertEqual((r["root"], r["instancers"], r["materials"], r["native"]), ("Tree", 1, 1, True))

    def test_authored_material_alone_is_native(self):
        make_scene(self.f("b.usda"), instancer=False, material=True)
        self.assertTrue(scene_features(self.f("b.usda"))["native"])

    def test_plain_mesh_is_not_native_so_the_polygon_route_still_applies(self):
        make_scene(self.f("c.usda"), instancer=False, material=False)
        self.assertFalse(scene_features(self.f("c.usda"))["native"])

    def test_without_a_default_prim_the_single_root_is_used(self):
        make_scene(self.f("d.usda"), instancer=True, material=False, default=False)
        self.assertEqual(scene_features(self.f("d.usda"))["root"], "Tree")

    def test_several_roots_and_no_default_prim_falls_back(self):
        make_scene(self.f("e.usda"), instancer=True, material=True, roots=2, default=False)
        self.assertIsNone(scene_features(self.f("e.usda")))

    def test_unreadable_file_falls_back(self):
        Path(self.f("bad.usd")).write_text("not usd")
        self.assertIsNone(scene_features(self.f("bad.usd")))


class VariantPlanning(unittest.TestCase):
    """Pure Python: runs in the app's venv as well as under hython."""

    def test_names_drop_the_common_prefix_at_a_word_boundary(self):
        files = [f"/x/Tree_Black_Alder_01_{c}.usd" for c in "ABCD"] + ["/x/Tree_Black_Alder_Branches.usd"]
        self.assertEqual(variant_names(files), ["01_A", "01_B", "01_C", "01_D", "Branches"])

    def test_single_file_keeps_its_name_and_names_are_unique_identifiers(self):
        self.assertEqual(variant_names(["/x/My Tree.usd"]), ["My_Tree"])
        self.assertEqual(variant_names(["/a/Rock.usd", "/b/Rock.usd"]), ["Rock", "Rock_2"])

    def test_plan_keeps_the_other_usd_files_as_alternatives(self):
        with tempfile.TemporaryDirectory() as d:
            names = ["Tree_A.usd", "Tree_B.usd", "Tree_C.usdc", "Tree_D.fbx"]
            for n in names:
                (Path(d) / n).write_bytes(b"x")
            asset = {"name": "Tree", "converted_dir": d,
                     "meshes": [{"file": str(Path(d) / n), "format": n.rsplit(".", 1)[1], "lod": None} for n in names]}
            lod = plan_component(asset).lods[0]
            self.assertEqual(Path(lod.file).name, "Tree_A.usd")
            self.assertEqual([Path(a.file).name for a in lod.alts], ["Tree_B.usd", "Tree_C.usdc"])     # the FBX is not a USD variant

    def test_non_usd_best_choice_has_no_alternatives(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("a.fbx", "b.fbx"):
                (Path(d) / n).write_bytes(b"x")
            asset = {"name": "Rock", "converted_dir": d,
                     "meshes": [{"file": str(Path(d) / n), "format": "fbx", "lod": None} for n in ("a.fbx", "b.fbx")]}
            self.assertEqual(plan_component(asset).lods[0].alts, [])


if __name__ == "__main__":
    unittest.main()
