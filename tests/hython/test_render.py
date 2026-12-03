"""Runs INSIDE Houdini (hython): renders the imported component with Karma and checks colour management
numerically against the user's actual OCIO config.

    hython tests/hython/test_render.py            (set FABBRIDGE_XPU=1 to also try Karma XPU)

What is proven: a COLOUR map (emissive) is converted sRGB -> the renderer's working space exactly as OCIO
says; the same file tagged Raw (how data maps such as roughness/normal are tagged) comes out UNTOUCHED.
"""
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

import numpy as np
import OpenImageIO as oiio
import PyOpenColorIO as ocio

from fabbridge_houdini import importer
from fabbridge_houdini.materials import spec as spec_mod

RGB = (200, 120, 60)


def write_png(path, rgb, w=8, h=8):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(t, data):
        return struct.pack(">I", len(data)) + t + data + struct.pack(">I", zlib.crc32(t + data) & 0xffffffff)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_asset(tmp: Path, name: str):
    src = tmp / name / "source"
    src.mkdir(parents=True)
    g = hou.node("/obj").createNode("geo", "mk_" + name)
    b = g.createNode("box")
    b.parm("sizex").set(2), b.parm("sizey").set(2), b.parm("sizez").set(2)
    r = g.createNode("rop_geometry")
    r.setInput(0, b)
    obj = (src / "Block.obj").as_posix()
    r.parm("sopoutput").set(obj)
    r.parm("execute").pressButton()
    g.destroy()
    png = src / "Block_Emissive.png"
    write_png(png, RGB)
    return {"name": name, "converted_dir": str(tmp / name / "converted"),
            "meshes": [{"file": obj, "format": "obj", "lod": None}],
            "textures": [{"file": str(png), "role": "emissive", "colorspace": "sRGB", "resolution": None}]}


def render_centre(usd_path: str, renderer: str, out: Path, res=64):
    """Reference the component, add camera + Karma settings, render, return the centre pixel (linear RGB)."""
    hou.hipFile.clear(suppress_save_prompt=True)
    stage = hou.node("/stage")
    ref = stage.createNode("reference::2.0", "asset")
    ref.parm("filepath1").set(usd_path)
    ref.parm("primpath1").set("/asset")
    # An explicit dome at zero intensity stops Karma adding its default lighting, so ONLY the material's
    # emission reaches the camera and the measurement isolates the colour-management path.
    dome = stage.createNode("domelight::3.0", "dome")
    dome.setInput(0, ref)
    dome.parm("xn__inputsintensity_i0a").set(0.0)
    cam = stage.createNode("camera", "cam")
    cam.setInput(0, dome)
    cam.parm("primpath").set("/cameras/cam")
    cam.parm("tz").set(4)
    rs = stage.createNode("karmarendersettings", "settings")
    rs.setInput(0, cam)
    rs.parm("camera").set("/cameras/cam")
    rs.parm("resolutionx").set(res)                  # default mode derives the height from the camera aspect
    rs.parm("pathtracedsamples").set(8)
    rop = stage.createNode("usdrender_rop", "render")
    rop.parm("loppath").set(rs.path())
    rop.parm("renderer").set(renderer)
    rop.parm("outputimage").set(out.as_posix())
    rop.render()
    assert out.exists(), f"{renderer} wrote no image"
    buf = oiio.ImageBuf(str(out))
    spec = buf.spec()
    px = buf.getpixel(spec.width // 2, spec.height // 2)
    return np.array(px[:3]), spec


def expected_linear(rgb8, src_space: str):
    cfg = ocio.Config.CreateFromEnv()
    work = cfg.getRoleColorSpace("scene_linear")
    proc = cfg.getProcessor(src_space, work).getDefaultCPUProcessor()
    return np.array(proc.applyRGB([c / 255.0 for c in rgb8])), work


class KarmaColour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fb_render_"))

    def build(self, name, force_raw=False):
        asset = make_asset(self.tmp, name)
        original = spec_mod._colorspace
        if force_raw:
            spec_mod._colorspace = lambda role, path, notes: "Raw"        # how data maps are tagged
        try:
            r = importer.run_import(asset, {"target": "component"})
        finally:
            spec_mod._colorspace = original
        self.assertTrue(r["ok"], r["message"])
        return r["usd"]

    def check(self, renderer, tag):
        colour_usd = self.build(f"colour_{tag}")
        raw_usd = self.build(f"raw_{tag}", force_raw=True)
        got_c, spec = render_centre(colour_usd, renderer, self.tmp / f"colour_{tag}.exr")
        got_r, _ = render_centre(raw_usd, renderer, self.tmp / f"raw_{tag}.exr")
        exp_c, work = expected_linear(RGB, "srgb_texture")
        exp_raw = np.array([c / 255.0 for c in RGB])
        print(f"\n[{tag}] working space={work} | rendered colour={got_c.round(4)} expected={exp_c.round(4)}"
              f" | rendered raw={got_r.round(4)} expected={exp_raw.round(4)}", flush=True)
        np.testing.assert_allclose(got_c, exp_c, rtol=0.03, atol=0.004, err_msg="colour map: sRGB->working space")
        np.testing.assert_allclose(got_r, exp_raw, rtol=0.03, atol=0.004, err_msg="Raw map must be untouched")
        self.assertGreater(np.abs(got_c - exp_raw).max(), 0.02, "colour and data paths must actually differ")

    def test_karma_cpu(self):
        self.check("BRAY_HdKarma", "cpu")

    @unittest.skipUnless(os.environ.get("FABBRIDGE_XPU") == "1", "set FABBRIDGE_XPU=1 to try Karma XPU")
    def test_karma_xpu(self):
        self.check("BRAY_HdKarmaXPU", "xpu")


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.stdout.flush()
    hou.exit(0 if result.wasSuccessful() else 1)
