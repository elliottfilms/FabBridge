"""Issue 1: one quality choice for a batch. Pure logic plus the Fab auto-pick, the dialog and the batch flow."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend import batch as B
from fabbridge.backend.providers.fab_meta import annotate_options


def fab_opts(*rows):
    return annotate_options([{"key": f"k{i}", "format": f, "quality": q, "availability": "available", "filename": fn}
                             for i, (f, q, fn) in enumerate(rows)])


class Tiers(unittest.TestCase):
    def test_labels_map_onto_one_scale(self):
        t = B.tier_of
        self.assertEqual([t("1k"), t("2K"), t("4k"), t("8k"), t("16k")], [1, 2, 3, 4, 4])
        self.assertEqual([t("Low Quality"), t("Medium"), t("High quality"), t("Original (raw)")], [1, 2, 3, 4])
        self.assertEqual(t("Beach_Rock_4K_FBX.zip"), 3)
        self.assertIsNone(t("Normal"))
        self.assertIsNone(t(""))

    def test_nearest_below_then_lowest_above(self):
        offered = {1: "a", 2: "b", 4: "d"}
        self.assertEqual(B.pick_nearest_below(offered, 2), ("b", ""))
        item, note = B.pick_nearest_below(offered, 3)
        self.assertEqual(item, "b")
        self.assertIn("4K / High not offered, used 2K / Medium", note)
        item, note = B.pick_nearest_below({3: "c", 4: "d"}, 1)
        self.assertEqual(item, "c")                                              # nothing below: the lowest above, flagged
        self.assertIn("nothing lower", note)
        self.assertEqual(B.pick_nearest_below(offered, 99), ("d", ""))           # best available
        self.assertEqual(B.pick_nearest_below({}, 3)[0], None)

    def test_poly_haven_resolution_pick(self):
        v = [{"resolution": "1k", "format": "fbx"}, {"resolution": "2k", "format": "fbx"}, {"resolution": "8k", "format": "fbx"}]
        self.assertEqual(B.pick_resolution(v, "4k"), ({"resolution": "2k", "format": "fbx"}, "4K / High not offered, used 2K / Medium"))
        self.assertEqual(B.pick_resolution(v, "8k")[1], "")
        self.assertEqual(B.pick_resolution(v, "best")[0]["resolution"], "8k")
        self.assertEqual(B.pick_resolution([], "4k")[0], None)
        mat = [{"resolution": "1k", "format": None}, {"resolution": "4k", "format": None}]
        self.assertEqual(B.pick_resolution(mat, "4k")[0], {"resolution": "4k"})

    def test_fab_option_pick_uses_the_houdini_format_and_the_quality(self):
        opts = fab_opts(("FBX", "Low Quality", ""), ("FBX", "Medium Quality", ""), ("FBX", "High Quality", ""),
                        ("USD", "High Quality", ""), ("Unreal Engine", "High Quality", ""))
        o, note = B.pick_fab_option(opts, "4k")
        self.assertEqual((o["format"], o["quality"], note), ("FBX", "High Quality", ""))
        o, note = B.pick_fab_option(opts, "1k")
        self.assertEqual(o["quality"], "Low Quality")
        only = fab_opts(("FBX", "Low Quality", ""), ("FBX", "Medium Quality", ""))
        o, note = B.pick_fab_option(only, "4k")
        self.assertEqual(o["quality"], "Medium Quality")
        self.assertIn("used 2K / Medium", note)
        none = fab_opts(("Unreal Engine", "High Quality", ""))
        self.assertIsNone(B.pick_fab_option(none, "4k")[0])
        unlabeled = fab_opts(("FBX", "Default", ""))
        o, note = B.pick_fab_option(unlabeled, "4k")
        self.assertIsNotNone(o)
        self.assertIn("default", note)


class Tracker(unittest.TestCase):
    def test_summary_lists_done_skipped_failed_and_fallbacks(self):
        t = B.BatchTracker(default_quality="4k")
        for k in "abcd":
            t.add(k, f"Asset {k}")
        t.add("e", "Asset e", "2k")
        self.assertEqual(t.effective_quality("e"), "2k")
        self.assertEqual(t.effective_quality("a"), "4k")
        t.set("a", "running")
        t.note_fallback("a", "4K / High not offered, used 2K / Medium")
        t.set("a", "done")
        t.set("b", "skipped", "already in your library")
        t.set("c", "failed", "paid asset")
        self.assertFalse(t.finished)
        t.set("d", "done")
        t.set("e", "failed", "no download offered")
        self.assertTrue(t.finished)
        t.set("a", "failed", "late")                                             # a finished member never changes again
        text = t.summary()
        self.assertIn("2 downloaded, 1 skipped, 2 failed", text)
        self.assertIn("Asset a: 4K / High not offered", text)
        self.assertIn("Asset b: already in your library", text)
        self.assertIn("Asset c: paid asset", text)

    def test_cancel_marks_open_members_and_finishes_the_batch(self):
        t = B.BatchTracker()
        t.add("a", "A")
        t.add("b", "B")
        t.set("a", "done")
        self.assertEqual(t.cancel(), ["b"])
        self.assertTrue(t.finished)
        self.assertIn("Cancelled", t.summary())


if __name__ == "__main__":
    unittest.main()
