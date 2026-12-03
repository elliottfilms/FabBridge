import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "houdini" / "scripts" / "python"))

from fabbridge_houdini import ocio

ACES = """ocio_profile_version: 2
colorspaces:
  - !<ColorSpace>
    name: ACEScg
  - !<ColorSpace>
    name: Utility - sRGB - Texture
    aliases: [srgb_texture_alias]
  - !<ColorSpace>
    name: Utility - Raw
displays:
  sRGB:
    - !<View> {name: Raw, colorspace: Utility - Raw}
"""
STUDIO = """ocio_profile_version: 2
colorspaces:
  - !<ColorSpace>
    name: sRGB - Texture
  - !<ColorSpace>
    name: Raw
  - !<ColorSpace>
    name: Linear Rec.709 (sRGB)
"""


class OcioTests(unittest.TestCase):
    def test_parse_names_and_aliases(self):
        n = ocio.parse_colorspaces(ACES)
        self.assertIn("utility - srgb - texture", n)
        self.assertIn("srgb_texture_alias", n)
        self.assertIn("acescg", n)

    def test_logical_spaces_resolve_per_config(self):
        a, s = ocio.parse_colorspaces(ACES), ocio.parse_colorspaces(STUDIO)
        self.assertEqual(ocio.resolve("srgb_texture", None, a)[0], "Utility - sRGB - Texture")
        self.assertEqual(ocio.resolve("Raw", None, a)[0], "Utility - Raw")
        self.assertEqual(ocio.resolve("srgb_texture", None, s)[0], "sRGB - Texture")
        self.assertEqual(ocio.resolve("Raw", None, s)[0], "Raw")
        self.assertEqual(ocio.resolve("lin_rec709", None, s)[0], "Linear Rec.709 (sRGB)")

    def test_prefs_mapping_wins_and_missing_space_is_reported(self):
        self.assertEqual(ocio.resolve("srgb_texture", {"colorspace_map": {"srgb_texture": "My Tex"}}, set())[0], "My Tex")
        name, note = ocio.resolve("lin_rec709", None, ocio.parse_colorspaces(ACES))
        self.assertIn("OCIO config", note)

    def test_no_config_keeps_builtin_names_and_warns(self):
        old = os.environ.pop("OCIO", None)
        try:
            self.assertEqual(ocio.resolve("Raw", None, set()), ("Raw", ""))
            self.assertIn("$OCIO", ocio.warning())
            with tempfile.NamedTemporaryFile("w", suffix=".ocio", delete=False) as f:
                f.write(STUDIO)
            os.environ["OCIO"] = f.name
            self.assertEqual(ocio.warning(), "")
            self.assertEqual(ocio.resolve("srgb_texture")[0], "sRGB - Texture")
            os.unlink(f.name)
        finally:
            os.environ.pop("OCIO", None)
            if old is not None:
                os.environ["OCIO"] = old


if __name__ == "__main__":
    unittest.main()
