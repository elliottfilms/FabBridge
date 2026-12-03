"""Runs INSIDE Houdini (hython): REAL downloaded Poly Haven assets (model + material) lit by the REAL downloaded HDRI.

    set FABBRIDGE_LIVE_DIR=<dir>   (created by:  FABBRIDGE_LIVE=1 python -m unittest tests.test_live_polyhaven)
    hython tests/hython/test_polyhaven_real.py

Renders are written to <dir>/renders as PNGs (ACES display transform) so they can be looked at.
"""
import os
import sys
import unittest
from pathlib import Path

import hou
import numpy as np
import OpenImageIO as oiio
import PyOpenColorIO as ocio
from pxr import Usd, UsdGeom, UsdShade

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.houdini_bridge.payload import build_import_payload
from fabbridge.database.db import Database
from fabbridge_houdini import importer

LIVE = os.environ.get("FABBRIDGE_LIVE_DIR")


def library():
    db = Database(":memory:")
    lib = Library(Path(LIVE) / "library", db)
    lib.reindex()
    return lib, db


def row_of(db, kind):
    return next(a for a in db.search_assets() if a["asset_type"] == kind)


def to_png(exr: Path, png: Path):
    arr = oiio.ImageBuf(str(exr)).get_pixels(oiio.FLOAT)[:, :, :3].copy()
    cfg = ocio.Config.CreateFromEnv()
    disp = cfg.getDefaultDisplay()
    proc = cfg.getProcessor(cfg.getRoleColorSpace("scene_linear"), disp, cfg.getDefaultView(disp),
                            ocio.TRANSFORM_DIR_FORWARD).getDefaultCPUProcessor()
    flat = np.ascontiguousarray(arr.reshape(-1, 3))
    proc.applyRGB(flat)
    img = (np.clip(flat.reshape(arr.shape), 0, 1) * 255 + 0.5).astype(np.uint8)
    ob = oiio.ImageBuf(oiio.ImageSpec(img.shape[1], img.shape[0], 3, oiio.UINT8))
    ob.set_pixels(oiio.ROI(), img)
    ob.write(str(png))


def render(stage_tail, name, camera, width=640, samples=64):
    stage = hou.node("/stage")
    cam = stage.createNode("camera", f"cam_{name}")
    cam.setInput(0, stage_tail)
    cam.parm("primpath").set("/cameras/cam")
    for k, v in camera.items():
        cam.parm(k).set(v)
    rs = stage.createNode("karmarendersettings", f"rs_{name}")
    rs.setInput(0, cam)
    rs.parm("camera").set("/cameras/cam")
    rs.parm("resolutionx").set(width)
    rs.parm("pathtracedsamples").set(samples)
    rop = stage.createNode("usdrender_rop", f"rop_{name}")
    rop.parm("loppath").set(rs.path())
    rop.parm("renderer").set("BRAY_HdKarma")
    out_dir = Path(LIVE) / "renders"
    out_dir.mkdir(exist_ok=True)
    exr = out_dir / f"{name}.exr"
    rop.parm("outputimage").set(exr.as_posix())
    rop.render()
    to_png(exr, out_dir / f"{name}.png")
    b = oiio.ImageBuf(str(exr))
    return b.get_pixels(oiio.FLOAT)


@unittest.skipUnless(LIVE, "set FABBRIDGE_LIVE_DIR to a downloaded Poly Haven library")
class RealAssets(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        self.lib, self.db = library()

    def hdri_dome(self):
        r = importer.run_import(build_import_payload(row_of(self.db, "hdri"), self.lib.root), {"target": "hdri"})
        self.assertTrue(r["ok"], r["message"])
        return hou.node(r["nodes"][0])

    def test_real_model_becomes_a_textured_component_and_renders(self):
        row = row_of(self.db, "model")
        payload = build_import_payload(row, self.lib.root)
        r = importer.run_import(payload, {"target": "component", "gallery": True})
        print(f"\n[model] {r['message']}", flush=True)
        self.assertTrue(r["ok"], r["message"])
        st = Usd.Stage.Open(r["usd"])
        root = st.GetDefaultPrim()
        self.assertEqual(Usd.ModelAPI(root).GetKind(), "component")
        meshes = [p for p in st.Traverse() if p.GetTypeName() == "Mesh"]
        pts = sum(len(UsdGeom.Mesh(m).GetPointsAttr().Get() or []) for m in meshes)
        self.assertGreater(pts, 100, "the real FBX produced no real geometry")
        mat = UsdShade.MaterialBindingAPI(meshes[0]).ComputeBoundMaterial()[0]
        self.assertTrue(mat, "mesh has no material bound")
        files = {}
        for p in st.Traverse():
            if p.GetTypeName() == "Shader" and str(p.GetAttribute("info:id").Get()).startswith("ND_image_"):
                f = p.GetAttribute("inputs:file")
                files[os.path.basename(str(f.Get()).strip("@"))] = (f.GetColorSpace(), str(p.GetAttribute("info:id").Get()))
        print(f"[model] mesh points {pts}; textures {files}", flush=True)
        by_role = {k.split("_")[-2]: v for k, v in files.items()}
        self.assertEqual(by_role["diff"][0], "srgb_texture")
        self.assertEqual(by_role["nor"][0] if "nor" in by_role else by_role["gl"][0], "Raw")
        self.assertEqual(by_role["rough"][0], "Raw")
        self.assertEqual(by_role["diff"][1], "ND_image_color3")
        self.assertIn("Added to the FabBridge Asset Gallery", r["message"])

        dome = self.hdri_dome()
        ref = hou.node("/stage").createNode("reference::2.0", "apple")
        ref.parm("filepath1").set(r["usd"].replace("\\", "/"))
        ref.parm("primpath1").set("/asset")
        dome.setInput(0, ref)
        bb = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_]).ComputeWorldBound(root).ComputeAlignedRange()
        c, size = (bb.GetMin() + bb.GetMax()) / 2, bb.GetSize()
        dist = max(size) * 3.2
        img = render(dome, "real_model", {"tx": c[0], "ty": c[1] + size[1] * 0.15, "tz": c[2] + dist}, samples=96)
        self.assertGreater(img[:, :, :3].max(), 0.05)
        self.assertTrue(np.isfinite(img).all())

    def test_real_material_becomes_a_working_materialx_surface(self):
        row = row_of(self.db, "surface")
        payload = build_import_payload(row, self.lib.root)
        r = importer.run_import(payload, {"target": "component"})
        print(f"\n[material] {r['message']}", flush=True)
        self.assertTrue(r["ok"], r["message"])
        ml = hou.node(r["nodes"][0])
        ml.cook(force=True)
        st = ml.stage()
        ids = sorted(str(p.GetAttribute("info:id").Get()) for p in st.Traverse() if p.GetTypeName() == "Shader")
        cs = {}
        for p in st.Traverse():
            if p.GetTypeName() == "Shader" and str(p.GetAttribute("info:id").Get()).startswith("ND_image_"):
                f = p.GetAttribute("inputs:file")
                cs[os.path.basename(str(f.Get()).strip("@"))] = f.GetColorSpace()
        print(f"[material] image colour spaces: {cs}", flush=True)
        self.assertEqual(cs["marble_01_diff_1k.jpg"], "srgb_texture")
        for data in ("rough", "nor_gl", "disp", "arm"):
            self.assertEqual(cs[f"marble_01_{data}_1k.png"], "Raw", data)
        self.assertIn("ND_separate3_color3", ids, "the packed ARM map should be split by channel")
        self.assertIn("ND_normalmap_float", ids)
        self.assertIn("ND_displacement_float", ids)
        self.assertIn("ambient occlusion map not applied", r["message"])
        # assign to a UV'd plane and render under the real HDRI
        g = hou.node("/obj").createNode("geo", "plane")
        grid = g.createNode("grid")
        for k, v in (("sizex", 2), ("sizey", 2), ("rows", 80), ("cols", 80), ("orient", 0)):   # orient 0 = faces +Z
            grid.parm(k).set(v)
        uv = g.createNode("attribwrangle")
        uv.setInput(0, grid)
        uv.parm("class").set(2)
        uv.parm("snippet").set("v@uv = set(@P.x * 0.5 + 0.5, @P.y * 0.5 + 0.5, 0);")
        out = g.createNode("null", "OUT")
        out.setInput(0, uv)
        out.setDisplayFlag(True)
        si = hou.node("/stage").createNode("sopimport", "plane")
        si.parm("soppath").set(out.path())
        ml.setInput(0, si)
        am = hou.node("/stage").createNode("assignmaterial")
        am.setInput(0, ml)
        am.parm("nummaterials").set(1)
        am.parm("primpattern1").set("/plane/mesh_0")
        am.parm("matspecpath1").set(r["materials"][0])
        dome = self.hdri_dome()
        dome.setInput(0, am)
        am.cook(force=True)
        mesh = next(p for p in am.stage().Traverse() if p.GetTypeName() == "Mesh")
        self.assertEqual(UsdShade.MaterialBindingAPI(mesh).ComputeBoundMaterial()[0].GetPath().pathString, r["materials"][0])
        img = render(dome, "real_material", {"tz": 2.4}, samples=96)
        self.assertTrue(np.isfinite(img).all())
        covered = (img[:, :, 3] > 0.5).mean()
        self.assertGreater(covered, 0.5, f"the surface covers only {covered:.0%} of the frame (wrong scene setup?)")
        lum = img[:, :, :3].mean(axis=2)[img[:, :, 3] > 0.5]
        self.assertGreater(lum.std() / max(lum.mean(), 1e-6), 0.08, "the surface renders flat: textures did not load")


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.stdout.flush()
    hou.exit(0 if result.wasSuccessful() else 1)
