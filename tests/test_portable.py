import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend import portable as P  # noqa: E402
from fabbridge.config import Settings  # noqa: E402
from fabbridge.database.db import Database  # noqa: E402


def machine(tmp, name, assets):
    db = Database(Path(tmp) / f"{name}.sqlite3")
    ids = {}
    for uid in assets:
        ids[uid] = db.upsert_asset(uid, uid.split(":")[1], "browser", local_path=f"{name}-drive/{uid}")   # different path on each machine
    return db, ids


class Portable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_between_machines_with_different_paths_and_libraries(self):
        home_db, h = machine(self.tmp.name, "home", ["fab:aaa", "fab:bbb", "polyhaven:rock"])
        home_db.set_flag("fab:aaa", "favourite")
        home_db.create_collection("Forest")
        home_db.add_to_collection("Forest", h["fab:aaa"])
        home_db.add_to_collection("Forest", h["polyhaven:rock"])
        home_db.add_tags(h["fab:bbb"], ["mossy", "hero"])
        hs = Settings(library_dir="D:/Library", watch_dir="C:/Users/home/Downloads")
        hs.default_resolution, hs.thumb_size, hs.update_channel = "4k", 240, "beta"
        bundle = P.export_bundle(hs, home_db, "0.2.0")
        text = json.dumps(bundle)
        for forbidden in ("D:/Library", "Downloads", "home-drive", "epic_client_id", "library_dir", "watch_dir"):
            self.assertNotIn(forbidden, text)                                      # no machine-specific paths ever travel

        uni_db, u = machine(self.tmp.name, "uni", ["fab:aaa", "polyhaven:rock"])    # fab:bbb is not downloaded here
        us = Settings(library_dir="/data/lib")
        plan = P.plan_import(json.loads(text), us, uni_db)
        self.assertEqual(plan.new_favourites, ["fab:aaa"])
        self.assertEqual(plan.skipped_unknown_assets, 1)                            # the tags of fab:bbb, which is not downloaded here
        self.assertIn("default_resolution", plan.settings_changes)
        self.assertEqual(us.default_resolution, "2k")                               # planning changed nothing
        res = P.apply_import(plan, us, uni_db, "keep_local")
        self.assertEqual(us.default_resolution, "2k")                               # conflicts are never silently overwritten
        self.assertEqual(res["settings_changed"], [])
        self.assertEqual(uni_db.flagged("favourite"), {"fab:aaa"})
        self.assertEqual(sorted(a["uid"] for a in uni_db.search_assets("", None, None, "Forest")), ["fab:aaa", "polyhaven:rock"])
        self.assertEqual(us.library_dir, "/data/lib")
        P.apply_import(P.plan_import(bundle, us, uni_db), us, uni_db, "take_incoming")
        self.assertEqual((us.default_resolution, us.thumb_size, us.update_channel), ("4k", 240, "beta"))
        self.assertEqual(us.library_dir, "/data/lib")                               # paths still local

    def test_import_is_additive_and_idempotent(self):
        db, ids = machine(self.tmp.name, "m", ["fab:aaa"])
        db.set_flag("fab:zzz", "favourite")
        bundle = {"schema": 1, "settings": {}, "favourites": ["fab:aaa"], "collections": {"C": ["fab:aaa"]}, "tags": {"fab:aaa": ["x"]}}
        s = Settings()
        for _ in range(2):
            P.apply_import(P.plan_import(bundle, s, db), s, db)
        self.assertEqual(db.flagged("favourite"), {"fab:aaa", "fab:zzz"})          # existing favourite kept
        self.assertEqual(db.list_collections(), ["C"])
        self.assertEqual(db.get_tags(ids["fab:aaa"]), ["x"])

    def test_rejects_foreign_files(self):
        with self.assertRaises(ValueError):
            P.plan_import({"schema": 99}, Settings(), machine(self.tmp.name, "m", [])[0])


if __name__ == "__main__":
    unittest.main()
