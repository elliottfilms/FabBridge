import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge.backend.asset_manager.textures import classify_texture
from fabbridge.backend.houdini_bridge.payload import build_import_payload
from fabbridge_houdini.importer import ImportPlanError
from fabbridge_houdini.materials.spec import build_specs, pick, safe_name, set_key
from fabbridge_houdini.usd.component import plan_component, plan_material_variants


def T(name, role, res=None, udim=None, **kw):
    return {"file": "/lib/" + name, "role": role, "colorspace": "x", "resolution": res, "udim": udim, **kw}


def classified(*names):
    """Textures as the app would classify them from real file names."""
    out = []
    for n in names:
        c = classify_texture(n)
        out.append({**c, "file": "/lib/" + n})
    return out


class SetGrouping(unittest.TestCase):
    def test_one_asset_one_set_regardless_of_naming_style(self):
        for names in (["Rock_BaseColor_2k.png", "Rock_Roughness_2k.png", "Rock_Normal_2k.png"],
                      ["rock_albedo.png", "rock_rough.png", "rock_nrm.png"],
                      ["RockBaseColor.png", "RockRoughness.png", "RockNormal.png"],
                      ["Rock_Base_Color.png", "Rock_Ambient_Occlusion.png", "Rock_Normal_GL.png"]):
            self.assertEqual(len({set_key(n) for n in names}), 1, names)

    def test_distinct_sets_stay_distinct(self):
        self.assertNotEqual(set_key("Moss_BaseColor.png"), set_key("Rock_BaseColor.png"))
        specs = build_specs(classified("Moss_BaseColor.png", "Moss_Roughness.png", "Rock_BaseColor.png"), "Pile")
        self.assertEqual(sorted(s.name for s in specs), ["moss", "rock"])

    def test_single_set_takes_the_asset_name(self):
        specs = build_specs(classified("Rock_BaseColor.png"), "Rock Pile!")
        self.assertEqual(specs[0].name, "Rock_Pile")
        self.assertEqual(safe_name("3D Wall"), "_3D_Wall")


class RolesAndColour(unittest.TestCase):
    def spec(self, *names, **opts):
        s = build_specs(classified(*names), "A", opts)
        self.assertEqual(len(s), 1)
        return s[0]

    def test_colour_vs_data_colourspaces(self):
        s = self.spec("a_basecolor.png", "a_roughness.png", "a_metallic.png", "a_normal.png", "a_displacement.png",
                      "a_opacity.png", "a_emissive.png")
        cs = {r: c.colorspace for r, c in s.channels.items()}
        self.assertEqual(cs, {"base_color": "srgb_texture", "emissive": "srgb_texture", "roughness": "Raw",
                              "metallic": "Raw", "normal": "Raw", "displacement": "Raw", "opacity": "Raw"})
        sig = {r: c.signature for r, c in s.channels.items()}
        self.assertEqual(sig["normal"], "vector3")
        self.assertEqual(sig["roughness"], "float")
        self.assertEqual(sig["base_color"], "color3")

    def test_absent_maps_are_absent(self):
        s = self.spec("a_basecolor.png")
        self.assertEqual(set(s.channels), {"base_color"})

    def test_exr_colour_is_assumed_linear_and_says_so(self):
        s = self.spec("a_basecolor.exr", "a_roughness.exr")
        self.assertEqual(s.channels["base_color"].colorspace, "lin_rec709")
        self.assertEqual(s.channels["roughness"].colorspace, "Raw")
        self.assertTrue(any("assumed scene-linear" in n for n in s.notes))

    def test_gloss_becomes_inverted_roughness_only_when_needed(self):
        s = self.spec("a_basecolor.png", "a_gloss.png")
        ch = s.channels["roughness"]
        self.assertTrue(ch.invert)
        self.assertEqual(ch.source_role, "gloss")
        s2 = self.spec("a_roughness.png", "a_gloss.png")
        self.assertFalse(s2.channels["roughness"].invert)
        self.assertTrue(any("gloss ignored" in u for u in s2.unused))

    def test_packed_orm_splits_channels_without_overriding_real_maps(self):
        s = self.spec("a_basecolor.png", "a_ORM.png")
        self.assertEqual((s.channels["roughness"].channel, s.channels["metallic"].channel), (1, 2))
        self.assertEqual(s.channels["roughness"].source_role, "packed")
        self.assertTrue(any("AO channel not applied" in u for u in s.unused))
        s2 = self.spec("a_roughness.png", "a_ORM.png")
        self.assertEqual(s2.channels["roughness"].source_role, None)       # the real roughness map wins
        self.assertEqual(s2.channels["metallic"].channel, 2)
        s3 = self.spec("a_RMA.png")
        self.assertEqual((s3.channels["roughness"].channel, s3.channels["metallic"].channel), (0, 1))

    def test_directx_normal_detected(self):
        self.assertEqual(self.spec("a_normal_dx.png").normal_convention, "dx")
        self.assertEqual(self.spec("a_normalDX.png").normal_convention, "dx")
        self.assertEqual(self.spec("a_normal_gl.png").normal_convention, "gl")
        self.assertEqual(self.spec("a_normal.png").normal_convention, "gl")

    def test_unapplied_maps_are_reported_not_silently_dropped(self):
        s = self.spec("a_basecolor.png", "a_ao.png", "a_specular.png", "a_mystery.png")
        text = " | ".join(s.unused)
        self.assertIn("ambient occlusion map not applied", text)
        self.assertIn("specular map not applied", text)
        self.assertIn("role not recognised", text)
        self.assertNotIn("ao", s.channels)

    def test_udim_tiles_become_one_pattern(self):
        t = classified("a_basecolor.1001.png", "a_basecolor.1002.png")
        s = build_specs(t, "A")[0]
        self.assertEqual(os.path.basename(s.channels["base_color"].file), "a_basecolor.<UDIM>.png")

    def test_empty_and_unusable_input(self):
        self.assertEqual(build_specs([], "A"), [])
        self.assertEqual(build_specs([{"nofile": 1}, "junk", None], "A"), [])


class ResolutionPick(unittest.TestCase):
    C = [T("a_1k.png", "base_color", 1024), T("a_2k.png", "base_color", 2048), T("a_4k.png", "base_color", 4096)]

    def test_pick_rules(self):
        self.assertEqual(pick(self.C, None)["resolution"], 4096)
        self.assertEqual(pick(self.C, 2048)["resolution"], 2048)
        self.assertEqual(pick(self.C, 3000)["resolution"], 2048)
        self.assertEqual(pick(self.C, 512)["resolution"], 1024)            # all exceed: smallest, never nothing

    def test_format_breaks_ties(self):
        c = [T("a.jpg", "base_color", 2048), T("a.exr", "base_color", 2048), T("a.png", "base_color", 2048)]
        self.assertTrue(pick(c, None)["file"].endswith(".exr"))

    def test_cap_flows_through_build_specs(self):
        t = [{**x, "file": x["file"]} for x in self.C]
        self.assertEqual(build_specs(t, "A", {"max_resolution": 2048})[0].channels["base_color"].resolution, 2048)
        self.assertEqual(build_specs(t, "A")[0].channels["base_color"].resolution, 4096)


class Variants(unittest.TestCase):
    def tex(self, resolutions, roles=("BaseColor", "Roughness")):
        out = []
        for r in resolutions:
            for role in roles:
                out.append(classify_with(f"Rock_{role}_{r // 1024}k.png", r))
        return out

    def test_resolutions_become_variants_with_a_sensible_default(self):
        v, default = plan_material_variants(self.tex([1024, 2048, 4096]), "Rock", {})
        self.assertEqual([t for t, _ in v], ["res_1k", "res_2k", "res_4k"])
        self.assertEqual(default, "res_4k")
        self.assertEqual(len({sp[0].name for _, sp in v}), 3)               # unique material names
        _, d2 = plan_material_variants(self.tex([1024, 2048, 4096]), "Rock", {"max_resolution": 2048})
        self.assertEqual(d2, "res_2k")

    def test_one_resolution_or_several_sets_make_no_variants(self):
        v, d = plan_material_variants(self.tex([2048]), "Rock", {})
        self.assertEqual((len(v), v[0][0], d), (1, None, None))
        multi = self.tex([1024, 2048]) + [classify_with("Moss_BaseColor_1k.png", 1024)]
        v, d = plan_material_variants(multi, "Rock", {})
        self.assertEqual((len(v), v[0][0]), (1, None))

    def test_variants_can_be_switched_off(self):
        v, _ = plan_material_variants(self.tex([1024, 2048]), "Rock", {"material_variants": False})
        self.assertEqual(len(v), 1)

    def test_identical_files_do_not_make_fake_variants(self):
        t = [classify_with("Rock_BaseColor_1k.png", 1024), classify_with("Rock_BaseColor_2k.png", 2048),
             classify_with("Rock_Roughness_2k.png", 2048)]     # roughness only exists at 2k: still 2 distinct sets of files
        v, _ = plan_material_variants(t, "Rock", {})
        self.assertEqual([tag for tag, _ in v], ["res_1k", "res_2k"])
        t2 = [classify_with("Rock_BaseColor_1k.png", 1024), classify_with("Rock_Roughness_2k.png", 2048)]
        v2, _ = plan_material_variants(t2, "Rock", {})                # 1k variant == 2k variant (same files)
        self.assertEqual(len(v2), 1)


def classify_with(name, res):
    c = classify_texture(name)
    return {**c, "file": "/lib/" + name, "resolution": res}


class ComponentPlan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def mesh(self, name, fmt, lod):
        p = self.t / name
        p.write_bytes(b"x")
        return {"file": str(p), "format": fmt, "lod": lod}

    def asset(self, meshes, **kw):
        return {"name": "Rock Pile", "meshes": meshes, "textures": [], "converted_dir": str(self.t / "converted"), **kw}

    def test_lods_grouped_best_format_per_level(self):
        a = self.asset([self.mesh("r0.obj", "obj", 0), self.mesh("r0.fbx", "fbx", 0), self.mesh("r1.fbx", "fbx", 1),
                        self.mesh("r2.obj", "obj", 2), self.mesh("r.blend", "blend", None)])
        p = plan_component(a)
        self.assertEqual([(l.index, l.format) for l in p.lods], [(0, "fbx"), (1, "fbx"), (2, "obj")])
        self.assertEqual(p.node_name, "fab_Rock_Pile")
        self.assertTrue(p.usd_path.endswith("converted/usd/fab_Rock_Pile/fab_Rock_Pile.usd"))
        self.assertEqual(len(plan_component(a, {"lods": "best"}).lods), 1)

    def test_unnumbered_mesh_is_lod0_unless_a_real_lod0_exists(self):
        p = plan_component(self.asset([self.mesh("a.fbx", "fbx", None)]))
        self.assertEqual([l.index for l in p.lods], [0])
        p = plan_component(self.asset([self.mesh("a.fbx", "fbx", None), self.mesh("b.fbx", "fbx", 0)]))
        self.assertEqual([os.path.basename(l.file) for l in p.lods], ["b.fbx"])

    def test_errors_are_specific(self):
        with self.assertRaisesRegex(ImportPlanError, "no geometry"):
            plan_component(self.asset([]))
        with self.assertRaisesRegex(ImportPlanError, "does not support"):
            plan_component(self.asset([self.mesh("a.blend", "blend", None)]))
        with self.assertRaisesRegex(ImportPlanError, "converted"):
            plan_component({**self.asset([self.mesh("a.fbx", "fbx", 0)]), "converted_dir": None})
        with self.assertRaisesRegex(ImportPlanError, "converted"):
            plan_component({**self.asset([self.mesh("a.fbx", "fbx", 0)]), "converted_dir": "relative/dir"})
        with self.assertRaisesRegex(ImportPlanError, "not found"):
            plan_component(self.asset([{"file": str(self.t / "gone.fbx"), "format": "fbx", "lod": 0}]))

    def test_notes_surface_everything_not_applied(self):
        tex = classified("A_BaseColor.png", "A_AO.png", "B_BaseColor.png")
        p = plan_component(self.asset([self.mesh("a.fbx", "fbx", 0)], textures=tex))
        text = " | ".join(p.notes)
        self.assertIn("ambient occlusion map not applied", text)
        self.assertIn("not bound", text)                        # two material sets: second is reported, not hidden
        self.assertEqual(len(p.specs), 2)

    def test_texture_less_asset_is_fine(self):
        p = plan_component(self.asset([self.mesh("a.fbx", "fbx", 0)]))
        self.assertEqual(p.specs, [])


class PayloadAndClassifier(unittest.TestCase):
    def test_payload_carries_converted_dir_inside_the_asset_not_source(self):
        a = {"uid": "u", "name": "Rock", "asset_type": "model", "state": "downloaded", "local_path": "/lib/Rock",
             "meta": {"inventory": {"meshes": [{"file": "a.fbx", "format": "fbx", "lod": 0}], "textures": []}}}
        p = build_import_payload(a)
        self.assertEqual(Path(p["converted_dir"]), Path("/lib/Rock/converted"))
        self.assertNotIn("source", Path(p["converted_dir"]).parts)

    def test_gloss_is_its_own_role_and_smooth_is_not_a_role(self):
        for n in ("a_gloss.png", "a_glossiness.png", "a_Smoothness.png"):
            self.assertEqual(classify_texture(n)["role"], "gloss", n)
            self.assertEqual(classify_texture(n)["colorspace"], "raw")
        self.assertEqual(classify_texture("smooth_concrete.png")["role"], "unknown")
        self.assertEqual(classify_texture("smooth_concrete_basecolor.png")["role"], "base_color")


if __name__ == "__main__":
    unittest.main()
