"""Runs INSIDE Houdini (hython). Builds real USD components and inspects what was WRITTEN TO DISK.

    hython tests/hython/test_component.py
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

from pxr import Usd, UsdShade

import hou_assets as H
from fabbridge_houdini import importer

TMP = Path(tempfile.mkdtemp(prefix="fb_comp_"))
FULL = [("Rock_BaseColor.png", "base_color"), ("Rock_Roughness.png", "roughness"), ("Rock_Metallic.png", "metallic"),
        ("Rock_Normal.png", "normal"), ("Rock_Displacement.png", "displacement"), ("Rock_Opacity.png", "opacity"),
        ("Rock_Emissive.png", "emissive")]


def build(name, lods=(0, 1), textures=FULL, options=None, fmt="obj"):
    asset = H.make_asset(TMP, name, lods, textures, fmt)
    r = importer.run_import(asset, {"target": "component", **(options or {})})
    return asset, r


def shaders(stage):
    return {str(p.GetPath()): p for p in stage.Traverse() if p.GetTypeName() == "Shader"}


def shader_id(p):
    a = p.GetAttribute("info:id")
    return str(a.Get()) if a else ""


def mtlx_images(stage):
    return [p for p in shaders(stage).values() if shader_id(p).startswith("ND_image_")]


def connected_name(shader_prim, input_name):
    a = shader_prim.GetAttribute(f"inputs:{input_name}")
    srcs = a.GetConnections() if a else []
    return str(srcs[0].GetPrimPath().name) if srcs else None


def surface(stage):
    return next(p for p in shaders(stage).values() if shader_id(p) == "ND_standard_surface_surfaceshader")


def scene_nodes():
    return {c.path() for n in ("/obj", "/stage") for c in hou.node(n).children()}


def setUpModule():
    pass


class FullComponent(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        hou.hipFile.clear(suppress_save_prompt=True)
        cls.asset, cls.r = build("full")
        assert cls.r["ok"], cls.r["message"]
        cls.usd = cls.r["usd"]
        cls.stage = Usd.Stage.Open(cls.usd)
        cls.root = cls.stage.GetDefaultPrim()

    def test_layout_and_kind(self):
        d = Path(self.usd).parent
        self.assertEqual(Path(self.usd).name, "fab_full.usd")
        self.assertTrue(str(d).endswith(os.path.join("converted", "usd", "fab_full")))
        for f in ("geo.usdc", "mtl.usdc", "payload.usdc"):
            self.assertTrue((d / f).is_file(), f)
        self.assertEqual(Usd.ModelAPI(self.root).GetKind(), "component")
        self.assertEqual(self.root.GetAssetInfo()["name"], "fab_full")
        self.assertEqual(self.root.GetPath().pathString, "/fab_full")

    def test_one_top_level_node_everything_else_inside(self):
        nodes = self.r["nodes"]
        self.assertEqual(nodes, ["/stage/fab_full"])
        box = hou.node(nodes[0])
        self.assertEqual(box.type().name(), "subnet")
        inner = {c.type().name() for c in box.children()}
        self.assertTrue({"componentgeometry", "componentgeometryvariants", "materiallibrary", "componentmaterial",
                         "componentoutput"} <= inner, inner)
        self.assertEqual([c.name() for c in hou.node("/stage").children() if c.name().startswith("fab_full")], ["fab_full"])
        self.assertFalse([c for c in hou.node("/obj").children() if c.name().startswith("fab_full")])   # no stray SOP network

    def test_same_asset_again_replaces_instead_of_piling_up(self):
        a = dict(self.asset)
        first = importer.run_import(a, {"target": "component"})
        again = importer.run_import(a, {"target": "component"})
        self.assertTrue(first["ok"] and again["ok"], again["message"])
        self.assertEqual(again["nodes"], first["nodes"])
        self.assertIn("Rebuilt", again["message"])
        self.assertEqual(len([c for c in hou.node("/stage").children() if c.name().startswith("fab_full")]), 1)

    def test_lod_variants_default_to_best(self):
        vs = self.root.GetVariantSet("lod")
        self.assertEqual(vs.GetVariantNames(), ["lod0", "lod1"])
        self.assertEqual(vs.GetVariantSelection(), "lod0")

    def test_every_lod_is_bound_to_the_material(self):
        for sel in ("lod0", "lod1"):
            self.root.GetVariantSet("lod").SetVariantSelection(sel)
            meshes = [p for p in self.stage.Traverse() if p.GetTypeName() == "Mesh"]
            self.assertEqual(len(meshes), 1, sel)
            bound = UsdShade.MaterialBindingAPI(meshes[0]).ComputeBoundMaterial()[0]
            self.assertTrue(bound and bound.GetPath().pathString == "/fab_full/materials/full", sel)
        self.root.GetVariantSet("lod").SetVariantSelection("lod0")

    def test_lods_are_really_different_geometry(self):
        sizes = {}
        for sel in ("lod0", "lod1"):
            self.root.GetVariantSet("lod").SetVariantSelection(sel)
            mesh = next(p for p in self.stage.Traverse() if p.GetTypeName() == "Mesh")
            pts = mesh.GetAttribute("points").Get()
            sizes[sel] = max(abs(c) for p in pts for c in p)
        self.assertAlmostEqual(sizes["lod0"], 0.01, places=5)          # 2.0 box x the 0.01 cm->m import scale
        self.assertAlmostEqual(sizes["lod1"], 0.005, places=5)         # 1.0 box x 0.01
        self.root.GetVariantSet("lod").SetVariantSelection("lod0")

    def test_materialx_network_shape(self):
        ids = sorted(shader_id(p) for p in shaders(self.stage).values() if shader_id(p).startswith("ND_"))
        self.assertEqual(ids.count("ND_standard_surface_surfaceshader"), 1)
        self.assertEqual(ids.count("ND_image_color3"), 3)              # base colour, opacity, emissive
        self.assertEqual(ids.count("ND_image_float"), 3)               # roughness, metallic, displacement
        self.assertEqual(ids.count("ND_image_vector3"), 1)             # normal
        self.assertEqual(ids.count("ND_normalmap_float"), 1)
        self.assertEqual(ids.count("ND_displacement_float"), 1)
        mat = UsdShade.Material(self.stage.GetPrimAtPath("/fab_full/materials/full"))
        self.assertEqual({o.GetFullName() for o in mat.GetOutputs()},
                         {"outputs:mtlx:surface", "outputs:mtlx:displacement", "outputs:surface"})

    def test_surface_inputs_are_wired_to_the_right_maps(self):
        s = surface(self.stage)
        want = {"base_color": "base_color", "specular_roughness": "roughness", "metalness": "metallic",
                "opacity": "opacity", "emission_color": "emissive", "normal": "normalmap"}
        for inp, tag in want.items():
            self.assertIn(tag, connected_name(s, inp) or "", f"{inp} -> {connected_name(s, inp)}")
        self.assertEqual(s.GetAttribute("inputs:emission").Get(), 1.0)

    def test_colour_spaces_follow_the_role(self):
        cs = {}
        for p in mtlx_images(self.stage):
            f = p.GetAttribute("inputs:file")
            cs[os.path.basename(str(f.Get()).strip("@"))] = f.GetColorSpace()
        self.assertEqual(cs["Rock_BaseColor.png"], "srgb_texture")
        self.assertEqual(cs["Rock_Emissive.png"], "srgb_texture")
        for data in ("Roughness", "Metallic", "Normal", "Displacement", "Opacity"):
            self.assertEqual(cs[f"Rock_{data}.png"], "Raw", data)

    def test_textures_are_relative_and_self_contained(self):
        d = Path(self.usd).parent
        for p in shaders(self.stage).values():
            f = p.GetAttribute("inputs:file")
            if f:
                raw = str(f.Get()).strip("@")
                self.assertTrue(raw.startswith("./textures/"), raw)
                self.assertTrue((d / raw).is_file(), raw)

    def test_displacement_is_centred_and_scaled(self):
        s = shaders(self.stage)
        sub = next(p for p in s.values() if shader_id(p) == "ND_subtract_float")
        self.assertAlmostEqual(sub.GetAttribute("inputs:in2").Get(), 0.5)
        disp = next(p for p in s.values() if shader_id(p) == "ND_displacement_float")
        self.assertAlmostEqual(disp.GetAttribute("inputs:scale").Get(), 0.01)

    def test_reusable_from_a_fresh_stage_and_a_second_session_of_nodes(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        ref = hou.node("/stage").createNode("reference::2.0")
        ref.parm("filepath1").set(self.usd.replace("\\", "/"))
        ref.parm("primpath1").set("/placed")
        ref.cook(force=True)
        self.assertEqual(ref.errors(), ())
        prims = {str(p.GetPath()) for p in ref.stage().Traverse()}
        self.assertTrue(any(p.startswith("/placed/geo") for p in prims))
        self.assertIn("/placed/materials/full", prims)


class Safety(unittest.TestCase):
    def test_source_files_never_modified_and_nothing_added(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        asset = H.make_asset(TMP, "pristine", (0, 1), FULL)
        src = Path(asset["meshes"][0]["file"]).parent
        before = H.tree_hashes(src)
        r = importer.run_import(asset, {"target": "component"})
        self.assertTrue(r["ok"], r["message"])
        self.assertEqual(H.tree_hashes(src), before)                   # byte-identical, no new files in source/
        self.assertTrue(Path(r["usd"]).is_relative_to(Path(asset["converted_dir"])))

    def test_corrupt_lod_fails_cleanly(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        asset = H.make_asset(TMP, "corrupt", (0, 1), FULL, fmt="fbx") if False else H.make_asset(TMP, "corrupt", (0, 1), FULL)
        bad = Path(asset["meshes"][1]["file"])
        bad.write_bytes(b"this is not geometry")
        asset["meshes"][1]["format"] = "fbx"
        bad = bad.rename(bad.with_suffix(".fbx"))
        asset["meshes"][1]["file"] = str(bad)
        before = scene_nodes()
        r = importer.run_import(asset, {"target": "component"})
        self.assertFalse(r["ok"])
        self.assertIn("LOD1", r["message"])
        self.assertIn(".fbx", r["message"])
        self.assertEqual(scene_nodes(), before)                        # every created node removed again
        self.assertFalse((Path(asset["converted_dir"]) / "usd").exists())   # nothing half-written

    def test_missing_converted_dir_is_a_clear_error(self):
        asset = H.make_asset(TMP, "noconv", (0,), FULL)
        asset["converted_dir"] = None
        r = importer.run_import(asset, {"target": "component"})
        self.assertFalse(r["ok"])
        self.assertIn("converted", r["message"])


class Variations(unittest.TestCase):
    def test_single_lod_has_no_lod_variant_set(self):
        _, r = build("onelod", lods=(0,))
        self.assertTrue(r["ok"], r["message"])
        st = Usd.Stage.Open(r["usd"])
        self.assertNotIn("lod", st.GetDefaultPrim().GetVariantSets().GetNames())

    def test_lods_best_option_keeps_only_the_best(self):
        _, r = build("bestonly", lods=(0, 1, 2), options={"lods": "best"})
        st = Usd.Stage.Open(r["usd"])
        self.assertNotIn("lod", st.GetDefaultPrim().GetVariantSets().GetNames())

    def test_three_lods(self):
        _, r = build("threelods", lods=(0, 1, 2), textures=[("Rock_BaseColor.png", "base_color")])
        st = Usd.Stage.Open(r["usd"])
        self.assertEqual(st.GetDefaultPrim().GetVariantSet("lod").GetVariantNames(), ["lod0", "lod1", "lod2"])

    def test_no_textures_means_no_materials_and_says_so(self):
        _, r = build("bare", textures=[])
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("no materials", r["message"])
        st = Usd.Stage.Open(r["usd"])
        self.assertEqual([p for p in st.Traverse() if p.GetTypeName() == "Material"], [])

    def test_displacement_can_be_turned_off(self):
        _, r = build("nodisp", lods=(0,), options={"displacement": False})
        st = Usd.Stage.Open(r["usd"])
        self.assertFalse(any(shader_id(p) == "ND_displacement_float" for p in shaders(st).values()))
        mat = next(p for p in st.Traverse() if p.GetTypeName() == "Material")
        self.assertNotIn("outputs:mtlx:displacement", {o.GetFullName() for o in UsdShade.Material(mat).GetOutputs()})

    def test_resolution_variants_bind_the_matching_files(self):
        tex = [(f"Rock_{t}_{k}.png", role, px) for px, k in ((1024, "1k"), (2048, "2k"), (4096, "4k"))
               for t, role in (("BaseColor", "base_color"), ("Roughness", "roughness"), ("Normal", "normal"))]
        _, r = build("resvars", lods=(0,), textures=tex, options={"max_resolution": 2048})
        self.assertTrue(r["ok"], r["message"])
        st = Usd.Stage.Open(r["usd"])
        root = st.GetDefaultPrim()
        mtl = root.GetVariantSet("mtl")
        self.assertEqual(mtl.GetVariantNames(), ["res_1k", "res_2k", "res_4k"])
        self.assertEqual(mtl.GetVariantSelection(), "res_2k")           # capped default
        for sel, k in (("res_1k", "1k"), ("res_2k", "2k"), ("res_4k", "4k")):
            mtl.SetVariantSelection(sel)
            mesh = next(p for p in st.Traverse() if p.GetTypeName() == "Mesh")
            bound = UsdShade.MaterialBindingAPI(mesh).ComputeBoundMaterial()[0]
            files = {os.path.basename(str(p.GetAttribute("inputs:file").Get()).strip("@"))
                     for p in mtlx_images(st) if str(p.GetPath()).startswith(str(bound.GetPath()) + "/")}
            self.assertEqual(files, {f"Rock_BaseColor_{k}.png", f"Rock_Roughness_{k}.png", f"Rock_Normal_{k}.png"}, sel)

    def test_two_material_sets_bind_the_first_and_report_the_rest(self):
        tex = [("Rock_BaseColor.png", "base_color"), ("Moss_BaseColor.png", "base_color")]
        _, r = build("twosets", lods=(0,), textures=tex)
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("not bound", r["message"])
        st = Usd.Stage.Open(r["usd"])
        self.assertEqual(len([p for p in st.Traverse() if p.GetTypeName() == "Material"]), 2)


class NodeWiring(unittest.TestCase):
    def test_packed_orm_is_split_by_channel(self):
        _, r = build("packed", lods=(0,), textures=[("Rock_BaseColor.png", "base_color"), ("Rock_ORM.png", "packed")])
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("packed map split", r["message"])
        st = Usd.Stage.Open(r["usd"])
        sh = shaders(st)
        sep = next(p for p in sh.values() if shader_id(p) == "ND_separate3_vector3" or "separate3" in shader_id(p))
        s = surface(st)
        rough = s.GetAttribute("inputs:specular_roughness").GetConnections()[0]
        metal = s.GetAttribute("inputs:metalness").GetConnections()[0]
        self.assertEqual((rough.GetPrimPath(), rough.name), (sep.GetPath(), "outputs:outg"))      # G = roughness
        self.assertEqual((metal.GetPrimPath(), metal.name), (sep.GetPath(), "outputs:outb"))      # B = metallic
        self.assertEqual(len(mtlx_images(st)), 2)                       # base colour + ONE packed image, shared
        packed_cs = next(p.GetAttribute("inputs:file").GetColorSpace() for p in mtlx_images(st)
                         if "ORM" in str(p.GetAttribute("inputs:file").Get()))
        self.assertEqual(packed_cs, "Raw")

    def test_gloss_is_inverted_into_roughness(self):
        _, r = build("gloss", lods=(0,), textures=[("Rock_BaseColor.png", "base_color"), ("Rock_Gloss.png", "gloss")])
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("inverting the gloss", r["message"])
        st = Usd.Stage.Open(r["usd"])
        inv = next(p for p in shaders(st).values() if shader_id(p) == "ND_invert_float")
        src = surface(st).GetAttribute("inputs:specular_roughness").GetConnections()[0]
        self.assertEqual(src.GetPrimPath(), inv.GetPath())

    def test_directx_normal_gets_its_green_channel_flipped(self):
        _, r = build("dxnorm", lods=(0,), textures=[("Rock_Normal_DX.png", "normal")])
        self.assertTrue(r["ok"], r["message"])
        st = Usd.Stage.Open(r["usd"])
        ids = [shader_id(p) for p in shaders(st).values()]
        self.assertIn("ND_invert_float", ids)
        self.assertIn("ND_combine3_vector3", ids)
        nm = next(p for p in shaders(st).values() if shader_id(p) == "ND_normalmap_float")
        feeder = nm.GetAttribute("inputs:in").GetConnections()[0].GetPrimPath()
        self.assertEqual(shader_id(st.GetPrimAtPath(feeder)), "ND_combine3_vector3")
        gl = build("glnorm", lods=(0,), textures=[("Rock_Normal_GL.png", "normal")])[1]
        gl_stage = Usd.Stage.Open(gl["usd"])                            # keep the stage alive while iterating
        self.assertNotIn("ND_combine3_vector3", [shader_id(p) for p in shaders(gl_stage).values()])

    def test_unapplied_maps_are_reported_in_the_result(self):
        tex = [("Rock_BaseColor.png", "base_color"), ("Rock_AO.png", "base_color")]
        asset = H.make_asset(TMP, "ao", (0,), [("Rock_BaseColor.png", "base_color")])
        H.write_png(Path(asset["meshes"][0]["file"]).parent / "Rock_AO.png", (200, 200, 200))
        asset["textures"].append({"file": str(Path(asset["meshes"][0]["file"]).parent / "Rock_AO.png"), "role": "ao",
                                  "colorspace": "raw", "resolution": None})
        r = importer.run_import(asset, {"target": "component"})
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("ambient occlusion map not applied", r["message"])


class MaterialOnly(unittest.TestCase):
    """Texture-only assets (Fab 'surface' listings): ready-to-assign MaterialX materials, no invented geometry."""

    def test_surface_becomes_a_material_library_with_both_outputs(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        asset = H.make_asset(TMP, "surf", (), FULL)
        before = H.tree_hashes(Path(asset["textures"][0]["file"]).parent)
        r = importer.run_import(asset, {"target": "component"})
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("No geometry", r["message"])
        self.assertEqual([hou.node(n).type().name() for n in r["nodes"]], ["materiallibrary"])
        self.assertEqual(r["materials"], ["/materials/surf"])
        ml = hou.node(r["nodes"][0])
        ml.cook(force=True)
        st = ml.stage()
        mat = UsdShade.Material(st.GetPrimAtPath("/materials/surf"))
        self.assertEqual({o.GetFullName() for o in mat.GetOutputs()},
                         {"outputs:mtlx:surface", "outputs:mtlx:displacement", "outputs:surface"})
        cs = {os.path.basename(str(p.GetAttribute("inputs:file").Get()).strip("@")): p.GetAttribute("inputs:file").GetColorSpace()
              for p in mtlx_images(st)}
        self.assertEqual(cs["Rock_BaseColor.png"], "srgb_texture")
        self.assertEqual(cs["Rock_Roughness.png"], "Raw")
        self.assertEqual(H.tree_hashes(Path(asset["textures"][0]["file"]).parent), before)   # sources untouched
        self.assertFalse((Path(asset["converted_dir"]) / "usd").exists())     # nothing written for a live material

    def test_assignable_to_geometry_and_visible_in_the_binding(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        r = importer.run_import(H.make_asset(TMP, "assignme", (), [("A_BaseColor.png", "base_color")]), {"target": "component"})
        self.assertTrue(r["ok"], r["message"])
        ml = hou.node(r["nodes"][0])
        stage = hou.node("/stage")
        g = hou.node("/obj").createNode("geo")
        g.createNode("box").setDisplayFlag(True)
        si = stage.createNode("sopimport")
        si.parm("soppath").set(g.path() + "/box1")
        ml.setInput(0, si)
        am = stage.createNode("assignmaterial")
        am.setInput(0, ml)
        am.parm("nummaterials").set(1)
        am.parm("primpattern1").set("/*/*")
        am.parm("matspecpath1").set(r["materials"][0])
        am.cook(force=True)
        meshes = [p for p in am.stage().Traverse() if p.GetTypeName() == "Mesh"]
        self.assertTrue(meshes)
        bound = UsdShade.MaterialBindingAPI(meshes[0]).ComputeBoundMaterial()[0]
        self.assertEqual(bound.GetPath().pathString, r["materials"][0])

    def test_resolutions_build_the_best_one_and_mention_the_rest(self):
        tex = [(f"Rock_{t}_{k}.png", role, px) for px, k in ((1024, "1k"), (4096, "4k"))
               for t, role in (("BaseColor", "base_color"), ("Roughness", "roughness"))]
        asset = H.make_asset(TMP, "surfres", (), tex)
        r = importer.run_import(asset, {"target": "component", "max_resolution": 1024})
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("other texture resolutions available (res_4k); built res_1k", r["message"])
        ml = hou.node(r["nodes"][0])
        ml.cook(force=True)
        files = {os.path.basename(str(p.GetAttribute("inputs:file").Get()).strip("@")) for p in mtlx_images(ml.stage())}
        self.assertEqual(files, {"Rock_BaseColor_1k.png", "Rock_Roughness_1k.png"})
        self.assertEqual(r["materials"], ["/materials/surfres"])           # single material keeps its plain name

    def test_unusable_textures_fail_with_a_clear_message_and_leave_nothing(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        asset = H.make_asset(TMP, "junk", (), [])
        asset["textures"] = [{"file": str(TMP / "x.png"), "role": "unknown", "colorspace": "x", "resolution": None}]
        before = scene_nodes()
        r = importer.run_import(asset, {"target": "component"})
        self.assertFalse(r["ok"])
        self.assertIn("material role", r["message"])
        self.assertEqual(scene_nodes(), before)


class Udim(unittest.TestCase):
    def test_tiled_textures_keep_their_udim_pattern_and_all_tiles_are_copied(self):
        sys.path.insert(0, str(ROOT / "src"))
        from fabbridge.backend.asset_manager.textures import classify_texture
        asset = H.make_asset(TMP, "udim", (0,), [])
        src = Path(asset["meshes"][0]["file"]).parent
        for tile in (1001, 1002):
            name = f"Rock_BaseColor.{tile}.png"
            H.write_png(src / name, (200, 120, 60))
            asset["textures"].append({**classify_texture(name), "file": str(src / name)})
        r = importer.run_import(asset, {"target": "component"})
        self.assertTrue(r["ok"], r["message"])
        d = Path(r["usd"]).parent
        self.assertEqual(sorted(os.listdir(d / "textures")), ["Rock_BaseColor.1001.png", "Rock_BaseColor.1002.png"])
        st = Usd.Stage.Open(r["usd"])
        files = [str(p.GetAttribute("inputs:file").Get()) for p in mtlx_images(st)]
        self.assertEqual(files, ["@./textures/Rock_BaseColor.<UDIM>.png@"])


class GeometryFormats(unittest.TestCase):
    def test_lods_in_different_formats_in_one_component(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        asset = H.make_asset(TMP, "mixed", (0, 1), [("Rock_BaseColor.png", "base_color")])
        # LOD1 as USD instead of OBJ
        usd1 = Path(asset["meshes"][1]["file"]).with_suffix(".usd")
        g = hou.node("/obj").createNode("geo", "mk_usd")
        b = g.createNode("box")
        r_ = g.createNode("rop_geometry")
        r_.setInput(0, b)
        r_.parm("sopoutput").set(usd1.as_posix())
        r_.parm("execute").pressButton()
        g.destroy()
        asset["meshes"][1] = {"file": str(usd1), "format": "usd", "lod": 1}
        r = importer.run_import(asset, {"target": "component"})
        self.assertTrue(r["ok"], r["message"])
        st = Usd.Stage.Open(r["usd"])
        self.assertEqual(st.GetDefaultPrim().GetVariantSet("lod").GetVariantNames(), ["lod0", "lod1"])


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.stdout.flush()
    hou.exit(0 if result.wasSuccessful() else 1)


class ImportScale(unittest.TestCase):
    """Quixel / Fab FBX and OBJ files are in centimetres; the component must come out at real-world metres."""

    @staticmethod
    def extent(usd_path):
        from pxr import UsdGeom
        stage = Usd.Stage.Open(usd_path)
        cache = UsdGeom.BboxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render])
        r = cache.ComputeWorldBound(stage.GetDefaultPrim()).ComputeAlignedRange()
        return max(r.GetMax()[i] - r.GetMin()[i] for i in range(3))

    def test_obj_is_scaled_by_default_and_by_the_users_value(self):
        _, r = build("ScaleDefault", lods=(0,), textures=[])
        self.assertTrue(r["ok"], r["message"])
        self.assertAlmostEqual(self.extent(r["usd"]), 2.0 * 0.01, places=4)          # the test mesh is 2 units across
        _, r2 = build("ScaleCustom", lods=(0,), textures=[], options={"import_scale": 0.011})
        self.assertTrue(r2["ok"], r2["message"])
        self.assertAlmostEqual(self.extent(r2["usd"]), 2.0 * 0.011, places=4)

    def test_helper_leaves_metre_formats_alone(self):
        self.assertEqual(importer.import_scale("a/b.glb"), 1.0)
        self.assertEqual(importer.import_scale("a/b.usdc", {"import_scale": 0.5}), 1.0)
        self.assertEqual(importer.import_scale("a/b.FBX"), 0.01)
        self.assertEqual(importer.import_scale("a/b.fbx", {"import_scale": "junk"}), 0.01)
