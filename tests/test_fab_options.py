"""Houdini ranking and default selection of the options Fab's download panel offers."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fabbridge.backend.providers import fab_meta as M


def o(fmt, q, size="1 MB", **kw):
    return {"format": fmt, "quality": q, "size": size, "filename": f"{fmt}_{q}.zip", "key": f"{fmt}|{q}".lower(), **kw}


class OptionTests(unittest.TestCase):
    def ann(self, *opts):
        return M.annotate_options(list(opts))

    def test_priority_is_fbx_usd_alembic_gltf_obj(self):
        order = ["OBJ", "GLB", "Alembic", "USDZ", "FBX"]
        opts = self.ann(*[o(f, "High") for f in order])
        self.assertEqual(M.formats_of(opts), ["FBX", "USDZ", "Alembic", "GLB", "OBJ"])
        self.assertEqual(M.default_format(opts), "FBX")
        opts = self.ann(*[o(f, "High") for f in order if f != "FBX"])
        self.assertEqual(M.default_format(opts), "USDZ")

    def test_zbrush_and_unreal_are_never_chosen(self):
        opts = self.ann(o("ZBrush", "Raw"), o("Unreal Engine", "Raw"))
        self.assertIsNone(M.default_format(opts))
        self.assertTrue(all(not x["usable"] and x["reason"] for x in opts))
        self.assertEqual(M.default_format(self.ann(o("ZBrush", "Raw"), o("OBJ", "Low"))), "OBJ")

    def test_default_option_prefers_high_then_medium_and_not_the_raw_original(self):
        sword = self.ann(o("FBX", "Raw", original=True), o("FBX", "High quality"), o("FBX", "Medium quality"), o("FBX", "Low quality"))
        self.assertEqual(M.default_option(sword)["quality"], "High quality")
        no_high = self.ann(o("FBX", "Raw", original=True), o("FBX", "Low quality"), o("FBX", "Medium quality"))
        self.assertEqual(M.default_option(no_high)["quality"], "Medium quality")
        only = self.ann(o("FBX", "Raw", original=True), o("FBX", "Tiny"))
        self.assertEqual(M.default_option(only)["quality"], "Tiny")
        self.assertEqual(M.default_option(self.ann(o("FBX", "Raw", original=True)))["quality"], "Raw")

    def test_unavailable_options_are_not_usable(self):
        opts = self.ann(o("FBX", "High", availability="expired"), o("FBX", "Low", availability="available"))
        self.assertEqual([x["usable"] for x in opts], [False, True])
        self.assertEqual(M.default_option(opts)["quality"], "Low")

    def test_missing_size_or_quality_does_not_break_describe(self):
        self.assertEqual(M.describe({"format": "FBX", "quality": "", "size": None, "filename": "a.zip"}), "FBX · a.zip")


if __name__ == "__main__":
    unittest.main()
