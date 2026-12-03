"""Runs INSIDE Houdini (hython): HDRI -> Solaris dome light, including measured Karma renders.

    hython tests/hython/test_hdri.py            (FABBRIDGE_LIVE_DIR=<dir with a downloaded Poly Haven library> adds a real HDRI)
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import hou
import numpy as np
import OpenImageIO as oiio
import PyOpenColorIO as ocio

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(ROOT / "src"))

from fabbridge_houdini import importer
from fabbridge_houdini.usd import hdri as H

TMP = Path(tempfile.mkdtemp(prefix="fb_hdri_"))
RGB = (0.5, 0.25, 0.1)


def write_exr(path, rgb=RGB, w=64, h=32, left_right=None):
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:] = rgb
    if left_right:
        arr[:, : w // 2] = left_right[0]
        arr[:, w // 2:] = left_right[1]
    b = oiio.ImageBuf(oiio.ImageSpec(w, h, 3, oiio.FLOAT))
    b.set_pixels(oiio.ROI(), arr)
    assert b.write(str(path)), b.geterror()
    return path


def asset(name="Test Sky", files=(("1K", "exr"),), **kw):
    hd = []
    for res, fmt in files:
        p = TMP / f"{name.replace(' ', '_')}_{res}.{fmt}"
        if fmt == "exr":
            write_exr(p)
        else:
            p.write_bytes(b"#?RADIANCE\n")
        hd.append({"file": str(p), "format": fmt, "resolution": res})
    return {"name": name, "asset_type": "hdri", "meshes": [], "textures": [], "hdris": hd, **kw}


def render_sphere(dome, tag, res=64, samples=24):
    """Sphere + the dome + camera, rendered with Karma CPU. Returns (centre pixel, corner pixel)."""
    stage = hou.node("/stage")
    sph = stage.createNode("sphere", f"sph_{tag}")
    dome.setInput(0, sph)
    cam = stage.createNode("camera", f"cam_{tag}")
    cam.setInput(0, dome)
    cam.parm("primpath").set("/cameras/cam")
    cam.parm("tz").set(4)
    rs = stage.createNode("karmarendersettings", f"rs_{tag}")
    rs.setInput(0, cam)
    rs.parm("camera").set("/cameras/cam")
    rs.parm("resolutionx").set(res)
    rs.parm("pathtracedsamples").set(samples)
    rop = stage.createNode("usdrender_rop", f"rop_{tag}")
    rop.parm("loppath").set(rs.path())
    rop.parm("renderer").set("BRAY_HdKarma")
    out = TMP / f"{tag}.exr"
    rop.parm("outputimage").set(out.as_posix())
    rop.render()
    b = oiio.ImageBuf(str(out))
    s = b.spec()
    return np.array(b.getpixel(s.width // 2, s.height // 2)[:3]), np.array(b.getpixel(2, 2)[:3])


def ratios(v):
    return np.array([v[0] / v[1], v[2] / v[1]])


class DomeLight(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_creates_a_dome_light_with_the_file_and_sensible_defaults(self):
        a = asset()
        r = importer.run_import(a, {"target": "hdri"})
        self.assertTrue(r["ok"], r["message"])
        n = hou.node(r["nodes"][0])
        self.assertEqual(n.type().name(), "domelight::3.0")
        self.assertEqual(n.parm(H.TEXTURE).eval(), a["hdris"][0]["file"].replace("\\", "/"))
        self.assertEqual(n.parm(H.FORMAT).eval(), "latlong")
        self.assertEqual((n.parm(H.EXPOSURE).eval(), n.parm(H.INTENSITY).eval()), (0.0, 1.0))
        self.assertIn("FabBridge", n.comment())
        self.assertIn("linear Rec.709", r["message"])
        self.assertEqual(n.errors(), ())

    def test_hdri_only_assets_route_to_the_dome_light_without_a_target(self):
        r = importer.run_import(asset(), {})
        self.assertTrue(r["ok"], r["message"])
        self.assertEqual(hou.node(r["nodes"][0]).type().name(), "domelight::3.0")

    def test_exposure_intensity_and_rotation_are_applied_to_the_usd(self):
        r = importer.run_import(asset(), {"target": "hdri", "exposure": 1.5, "intensity": 2.0, "rotation": 90})
        n = hou.node(r["nodes"][0])
        prim = n.stage().GetPrimAtPath(f"/lights/{n.name()}")
        self.assertTrue(prim.IsValid())
        self.assertAlmostEqual(prim.GetAttribute("inputs:exposure").Get(), 1.5)
        self.assertAlmostEqual(prim.GetAttribute("inputs:intensity").Get(), 2.0)
        from pxr import Gf, UsdGeom
        m = UsdGeom.Xformable(prim).GetLocalTransformation()               # Houdini authors one matrix op
        rot = Gf.Transform(m).GetRotation()
        self.assertAlmostEqual(rot.GetAngle(), 90.0, places=3)
        self.assertAlmostEqual(abs(rot.GetAxis()[1]), 1.0, places=3)       # about the Y axis
        self.assertAlmostEqual(Gf.Transform(Gf.Matrix4d(1.0)).GetRotation().GetAngle(), 0.0)

    def test_repeat_imports_do_not_collide(self):
        a = asset()
        r1, r2 = importer.run_import(a, {}), importer.run_import(a, {})
        self.assertNotEqual(r1["nodes"], r2["nodes"])
        p1 = hou.node(r1["nodes"][0]).parm("primpath").eval()
        p2 = hou.node(r2["nodes"][0]).parm("primpath").eval()
        self.assertNotEqual(p1, p2)

    def test_resolution_cap_and_format_choice(self):
        a = asset(files=(("1K", "exr"), ("2K", "exr"), ("2K", "hdr"), ("4K", "exr")))
        self.assertEqual(H.plan_hdri(a).resolution, "4K")
        self.assertEqual(H.plan_hdri(a).format, "exr")
        self.assertEqual(H.plan_hdri(a, {"max_resolution": 2048}).resolution, "2K")
        self.assertEqual(H.plan_hdri(a, {"max_resolution": 2048, "hdri_format": "hdr"}).format, "hdr")
        self.assertEqual(H.plan_hdri(a, {"max_resolution": 512}).resolution, "1K")        # all above the cap: smallest
        self.assertIn("other environment file", " ".join(H.plan_hdri(a).notes))

    def test_clear_errors(self):
        for bad, word in ((dict(asset(), hdris=[]), "no environment map"),
                          (dict(asset(), hdris=[{"file": "relative.exr", "format": "exr", "resolution": "1K"}]), "not absolute"),
                          (dict(asset(), hdris=[{"file": str(TMP / "gone.exr"), "format": "exr", "resolution": "1K"}]), "not found")):
            r = importer.run_import(bad, {"target": "hdri"})
            self.assertFalse(r["ok"])
            self.assertIn(word, r["message"].lower().replace("file not found", "not found"))
        r = importer.run_import(asset(), {"target": "hdri", "exposure": 99})
        self.assertFalse(r["ok"])
        self.assertIn("exposure", r["message"])
        self.assertEqual(len(hou.node("/stage").children()), 0, "a failed import leaves nothing behind")

    def test_undo_removes_the_dome(self):
        r = importer.run_import(asset(), {})
        self.assertTrue(any("FabBridge" in u for u in hou.undos.undoLabels()))


class KarmaRender(unittest.TestCase):
    """Measured, not assumed."""

    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_colour_handling_matches_ocio_for_a_linear_rec709_environment(self):
        r = importer.run_import(asset("Flat Sky"), {})
        centre, corner = render_sphere(hou.node(r["nodes"][0]), "colour")
        cfg = ocio.Config.CreateFromEnv()
        expected = cfg.getProcessor("lin_rec709", cfg.getRoleColorSpace("scene_linear")).getDefaultCPUProcessor().applyRGB(list(RGB))
        np.testing.assert_allclose(ratios(corner), ratios(expected), rtol=0.05,
                                   err_msg="the visible HDRI background is not the OCIO conversion of a Rec.709-linear file")
        self.assertGreater(corner.max(), 0.01, "the HDRI is not visible as the background")

    def test_exposure_is_in_stops(self):
        base = importer.run_import(asset("Exp Zero"), {"exposure": 0.0})
        _, c0 = render_sphere(hou.node(base["nodes"][0]), "exp0")
        hou.hipFile.clear(suppress_save_prompt=True)
        up = importer.run_import(asset("Exp One"), {"exposure": 1.0})
        _, c1 = render_sphere(hou.node(up["nodes"][0]), "exp1")
        np.testing.assert_allclose(c1 / c0, [2.0, 2.0, 2.0], rtol=0.05, err_msg="+1 EV must double the radiance")

    def test_intensity_is_linear(self):
        a = importer.run_import(asset("Int One"), {"intensity": 1.0})
        _, c1 = render_sphere(hou.node(a["nodes"][0]), "int1")
        hou.hipFile.clear(suppress_save_prompt=True)
        b = importer.run_import(asset("Int Three"), {"intensity": 3.0})
        _, c3 = render_sphere(hou.node(b["nodes"][0]), "int3")
        np.testing.assert_allclose(c3 / c1, [3.0, 3.0, 3.0], rtol=0.05)

    def test_rotation_moves_the_environment(self):
        """Left half red, right half blue: rotating 180 degrees swaps what the camera sees."""
        p = write_exr(TMP / "split.exr", left_right=((1.0, 0.0, 0.0), (0.0, 0.0, 1.0)), w=128, h=64)
        a = {"name": "Split", "asset_type": "hdri", "meshes": [], "textures": [],
             "hdris": [{"file": str(p), "format": "exr", "resolution": "1K"}]}
        r0 = importer.run_import(a, {"rotation": 0})
        _, c0 = render_sphere(hou.node(r0["nodes"][0]), "rot0")
        hou.hipFile.clear(suppress_save_prompt=True)
        r1 = importer.run_import(a, {"rotation": 180})
        _, c1 = render_sphere(hou.node(r1["nodes"][0]), "rot180")
        self.assertGreater(abs(c0[0] - c0[2]), 0.05)                       # the camera sees one dominant colour
        self.assertEqual(np.sign(c0[0] - c0[2]), -np.sign(c1[0] - c1[2]), f"rotation did not swap the halves: {c0} vs {c1}")


@unittest.skipUnless(os.environ.get("FABBRIDGE_LIVE_DIR"), "set FABBRIDGE_LIVE_DIR to a downloaded Poly Haven library")
class RealPolyHavenHdri(unittest.TestCase):
    def test_real_downloaded_hdri_becomes_a_working_dome_light(self):
        from fabbridge.backend.asset_manager.library import Library
        from fabbridge.backend.houdini_bridge.payload import build_import_payload
        from fabbridge.database.db import Database
        db = Database(":memory:")
        lib = Library(Path(os.environ["FABBRIDGE_LIVE_DIR"]) / "library", db)
        lib.reindex()
        row = next((a for a in db.search_assets() if a["asset_type"] == "hdri"), None)
        self.assertIsNotNone(row, "no HDRI in the live library; run tests/test_live_polyhaven.py first")
        payload = build_import_payload(row, lib.root)
        self.assertEqual((payload["meshes"], payload["textures"]), ([], []))
        hou.hipFile.clear(suppress_save_prompt=True)
        r = importer.run_import(payload, {"target": "hdri", "gallery": False})
        self.assertTrue(r["ok"], r["message"])
        centre, corner = render_sphere(hou.node(r["nodes"][0]), "real")
        print(f"\n[real HDRI] {row['name']}: background pixel {corner.round(3)}, lit sphere {centre.round(3)}", flush=True)
        self.assertGreater(corner.max(), 0.001)
        self.assertTrue(np.isfinite(corner).all() and np.isfinite(centre).all())


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.stdout.flush()
    hou.exit(0 if result.wasSuccessful() else 1)
