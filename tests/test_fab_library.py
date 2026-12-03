import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend.fab_library import FabLibrary


def item(uid, title="T", seller="Quixel Megascans", sid="o-cbf5bbfdb340d6a839b5520cb31328", typ="3d-model"):
    return {"uid": uid, "title": title, "type": typ, "seller": seller, "seller_id": sid, "thumb": "https://media.fab.com/a.jpg",
            "large": "", "created": "2026-12-02T00:00:00+00:00", "licenses": ["Standard License · Personal"], "formats": ["FBX"]}


class FabLibraryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.sent, self.up, self.changes = [], True, 0
        self.lib = FabLibrary(Path(self.dir.name) / "lib.json", send=lambda m: (self.sent.append(m), self.up)[1],
                              changed=lambda: setattr(self, "changes", self.changes + 1))

    def tearDown(self):
        self.dir.cleanup()

    def test_sync_collects_pages_dedupes_and_persists(self):
        self.assertTrue(self.lib.sync())
        rid = self.sent[-1]["request_id"]
        self.assertEqual(self.sent[-1]["type"], "sync_library")
        self.lib.on_browser({"type": "library_page", "request_id": rid, "items": [item("a"), item("b")]})
        self.lib.on_browser({"type": "library_page", "request_id": "other", "items": [item("zzz")]})     # someone else's: ignored
        self.lib.on_browser({"type": "library_page", "request_id": rid, "items": [item("b"), item("c", seller="Joe", sid="o-x", typ="material")]})
        self.assertEqual(self.lib.state, "syncing")
        self.lib.on_browser({"type": "library_done", "request_id": rid, "count": 4})
        self.assertEqual([i["uid"] for i in self.lib.items], ["a", "b", "c"])
        self.assertEqual(self.lib.state, "idle")
        again = FabLibrary(Path(self.dir.name) / "lib.json")
        self.assertEqual(len(again.items), 3)
        self.assertFalse(again.stale)

    def test_assets_are_normal_fab_cards_flagged_owned_and_quixel(self):
        a = FabLibrary.asset(item("ABCDEF00-0000-0000-0000-000000000001"))
        self.assertEqual((a.provider, a.uid.startswith("fab:"), a.asset_type), ("fab", True, "model"))
        self.assertTrue(a.extra["owned"] and a.extra["quixel"])
        self.assertFalse(FabLibrary.asset(item("b", seller="Joe", sid="o-x")).extra["quixel"])
        self.assertEqual(FabLibrary.asset(item("c", typ="material")).asset_type, "surface")

    def test_failure_keeps_the_previous_list_and_says_why(self):
        self.lib.items = [item("a")]
        self.lib.sync()
        self.lib.on_browser({"type": "library_failed", "request_id": self.lib.request_id, "message": "Check that you are signed in"})
        self.assertEqual((self.lib.state, len(self.lib.items)), ("failed", 1))
        self.assertIn("signed in", self.lib.message)

    def test_no_extension_connection_is_reported_not_hidden(self):
        self.up = False
        self.assertFalse(self.lib.sync())
        self.assertEqual(self.lib.state, "failed")


if __name__ == "__main__":
    unittest.main()
