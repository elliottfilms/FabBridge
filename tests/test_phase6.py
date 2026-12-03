import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.houdini_bridge.payload import GALLERY_NAME, build_import_payload
from fabbridge.database.db import Database


def make_dir(root: Path, files: dict) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.db = Database(":memory:")
        self.lib = Library(self.t / "lib", self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self, name="Rock", extra=b"", files=None):
        src = make_dir(self.t / f"src_{name}", files or {"Rock.fbx": b"mesh" + extra, "Rock_BaseColor.png": b"c" + extra})
        return self.lib.add_from_directory(src, name, "browser")


class Collections(Base):
    def test_remove_rename_delete_keep_assets(self):
        a, b = self.add("A", b"1"), self.add("B", b"2")
        self.db.add_to_collection("Forest", a["id"])
        self.db.add_to_collection("Forest", b["id"])
        self.db.add_to_collection("Props", a["id"])
        self.assertEqual(self.db.collections_of(a["id"]), ["Forest", "Props"])
        self.db.remove_from_collection("Forest", a["id"])
        self.assertEqual(self.db.collections_of(a["id"]), ["Props"])
        self.assertEqual(len(self.db.search_assets(collection="Forest")), 1)
        self.assertTrue(self.db.rename_collection("Forest", "Woods"))
        self.assertEqual(self.db.list_collections(), ["Props", "Woods"])
        self.assertEqual(len(self.db.search_assets(collection="Woods")), 1)
        self.db.delete_collection("Woods")
        self.assertEqual(self.db.list_collections(), ["Props"])
        self.assertEqual(len(self.db.search_assets()), 2)                # assets are never deleted with a collection

    def test_rename_refuses_duplicates_and_blanks(self):
        self.db.create_collection("A")
        self.db.create_collection("B")
        self.assertFalse(self.db.rename_collection("A", "B"))
        self.assertFalse(self.db.rename_collection("A", "   "))
        self.assertFalse(self.db.rename_collection("A", "A"))
        self.assertFalse(self.db.rename_collection("Missing", "C"))
        self.assertEqual(self.db.list_collections(), ["A", "B"])

    def test_removing_from_a_collection_it_is_not_in_is_harmless(self):
        a = self.add()
        self.db.remove_from_collection("Nope", a["id"])
        self.assertEqual(self.db.collections_of(a["id"]), [])


class Recovery(Base):
    def test_half_copied_imports_are_set_aside_not_deleted(self):
        good = self.add("Good")
        half = make_dir(self.lib.root / "Half_Done", {"source/Rock.fbx": b"partial"})          # no asset.json
        report = self.lib.recover()
        self.assertEqual(report["incomplete"], ["Half_Done"])
        self.assertFalse(half.exists())
        self.assertTrue((self.lib.root / ".incomplete" / "Half_Done" / "source" / "Rock.fbx").read_bytes() == b"partial")
        self.assertTrue((Path(good["local_path"]) / "asset.json").exists())                    # real assets untouched
        self.assertEqual(self.lib.recover()["incomplete"], [])                                 # idempotent
        self.assertEqual(self.lib.reindex(), 1)                                                # quarantine isn't indexed

    def test_name_collisions_in_quarantine(self):
        for _ in range(2):
            make_dir(self.lib.root / "Same", {"source/x.bin": b"1"})
            self.lib.recover()
        self.assertEqual(sorted(p.name for p in (self.lib.root / ".incomplete").iterdir()), ["Same", "Same_2"])

    def test_stale_temp_extractions_are_removed_but_fresh_ones_kept(self):
        temp = self.t / "tmp"
        old = make_dir(temp / "old", {"a": b"1"})
        fresh = make_dir(temp / "fresh", {"b": b"1"})
        past = time.time() - 3 * 3600
        os.utime(old, (past, past))
        report = self.lib.recover(temp_dir=temp)
        self.assertEqual(report["temp_removed"], 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_missing_temp_dir_is_fine(self):
        self.assertEqual(self.lib.recover(temp_dir=self.t / "nope")["temp_removed"], 0)


class ComponentRecords(Base):
    def test_component_is_recorded_once_and_survives_reindex(self):
        a = self.add()
        self.lib.record_component(a["id"], "C:\\lib\\Rock\\converted\\usd\\fab_Rock\\fab_Rock.usd")
        self.lib.record_component(a["id"], "C:/lib/Rock/converted/usd/fab_Rock/fab_Rock.usd")        # same, other slashes
        self.assertEqual(json.loads((Path(a["local_path"]) / "asset.json").read_text())["components"],
                         ["C:/lib/Rock/converted/usd/fab_Rock/fab_Rock.usd"])
        self.assertEqual(self.db.get_asset(a["id"])["meta"]["components"], ["C:/lib/Rock/converted/usd/fab_Rock/fab_Rock.usd"])
        db2 = Database(":memory:")
        Library(self.lib.root, db2).reindex()
        self.assertEqual(db2.search_assets()[0]["meta"]["components"], ["C:/lib/Rock/converted/usd/fab_Rock/fab_Rock.usd"])
        db2.close()

    def test_unknown_asset_is_ignored(self):
        self.lib.record_component(9999, "/x.usd")


class PayloadExtras(Base):
    def test_preview_prefers_the_fab_picture_then_basecolor_then_nothing(self):
        a = self.add("P")
        p = build_import_payload(self.db.get_asset(a["id"]))
        self.assertTrue(p["preview"].endswith("Rock_BaseColor.png"))
        (Path(a["local_path"]) / "converted").mkdir(exist_ok=True)
        (Path(a["local_path"]) / "converted" / "fab_preview.jpg").write_bytes(b"jpg")
        p = build_import_payload(self.db.get_asset(a["id"]))
        self.assertTrue(p["preview"].endswith("fab_preview.jpg"))
        b = self.add("Bare", b"9", files={"M.fbx": b"mesh9"})
        self.assertIsNone(build_import_payload(self.db.get_asset(b["id"]))["preview"])

    def test_gallery_db_lives_in_the_library(self):
        a = self.add()
        asset = self.db.get_asset(a["id"])
        self.assertIsNone(build_import_payload(asset)["gallery_db"])
        p = build_import_payload(asset, self.lib.root)
        self.assertEqual(Path(p["gallery_db"]), self.lib.root / GALLERY_NAME)

    def test_listing_tags_and_licences_reach_houdini(self):
        a = self.add()
        asset = self.db.get_asset(a["id"])
        asset["meta"]["listing"] = {"uid": "u", "title": "T", "seller": "S", "url": "U", "tags": ["rock"],
                                    "licenses": ["Personal"], "category": "Rocks", "description": "long text"}
        p = build_import_payload(asset)
        self.assertEqual(p["listing"], {"uid": "u", "title": "T", "seller": "S", "url": "U", "tags": ["rock"],
                                        "licenses": ["Personal"], "category": "Rocks"})
        json.dumps(p)


class ResultPlumbing(unittest.TestCase):
    def test_usd_and_gallery_travel_from_houdini_to_the_job(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import test_bridge as TB

        class T(TB.BridgeBase):
            def runTest(self):
                c = self.client(handler=lambda m: {"ok": True, "message": "built", "nodes": ["/stage/x"],
                                                   "usd": "C:/lib/a.usd", "gallery": "item-1"})
                assert TB.wait_for(lambda: c.status == TB.CONNECTED)
                job = self.server.send_import("Houdini A", {"name": "x"})
                assert TB.wait_for(lambda: self.server.job(job.id).state == "done")
                j = self.server.job(job.id)
                assert (j.usd, j.gallery, j.nodes) == ("C:/lib/a.usd", "item-1", ["/stage/x"]), j
                c.handle_import = lambda m: {"ok": True, "message": "plain", "nodes": []}     # swap BEFORE sending
                job2 = self.server.send_import("Houdini A", {"name": "y"})
                assert TB.wait_for(lambda: self.server.job(job2.id).state == "done")
                assert (self.server.job(job2.id).usd, self.server.job(job2.id).gallery) == ("", "")
        t = T()
        t.setUp()
        try:
            t.runTest()
        finally:
            t.tearDown()


if __name__ == "__main__":
    unittest.main()
