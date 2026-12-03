import hashlib
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from fabbridge.backend.acquisition import Acquisition
from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.downloads.manager import DONE, FAILED, DownloadManager
from fabbridge.backend.providers.base import (AssetProvider, DownloadItem, DownloadPlan, ProviderAsset, ProviderError,
                                              SearchResult)
from fabbridge.backend.providers.registry import ProviderRegistry
from fabbridge.database.db import Database
from test_downloads import Server, blob


class FakeProvider(AssetProvider):
    """A provider whose 'downloads' come from a local HTTP server: exercises the whole real chain."""
    id, name, can_download = "polyhaven", "Poly Haven", True

    def __init__(self, srv: Server, kind="surface"):
        self.srv, self.kind = srv, kind
        self.assets = {"rock_01": ProviderAsset("polyhaven", "rock_01", "Rock 01", kind, description="d", author="Rob",
                                                 tags=["rock", "stone"], license="CC0", source_url="https://polyhaven.com/a/rock_01",
                                                 preview_url="https://x/p.jpg", large_preview_url="https://x/big.jpg")}
        self.image_calls = 0

    def search(self, *a, **k):
        return SearchResult(list(self.assets.values()), len(self.assets))

    def details(self, pid):
        if pid not in self.assets:
            raise ProviderError("Poly Haven has no such asset (404).")
        return self.assets[pid]

    def fetch_image(self, url):
        self.image_calls += 1
        return b"\xff\xd8\xff\xe0JPEGDATA"

    def plan_download(self, pid, resolution="1k", **_):
        res = resolution.upper()
        if self.kind == "surface":
            files = {f"rock_01_diff_{resolution}.jpg": blob(40_000, 1), f"rock_01_rough_{resolution}.jpg": blob(30_000, 2),
                     f"rock_01_nor_gl_{resolution}.png": blob(35_000, 3)}
        elif self.kind == "hdri":
            files = {f"rock_01_{resolution}.exr": blob(50_000, 4)}
        else:
            files = {"rock_01.fbx": blob(60_000, 5), "textures/rock_01_diff_1k.jpg": blob(20_000, 6)}
        for name, data in files.items():
            self.srv.files["/" + name] = data
        items = [DownloadItem(self.srv.url("/" + n), n, len(d), hashlib.md5(d).hexdigest()) for n, d in files.items()]
        return DownloadPlan("polyhaven", pid, f"Rock 01 · {res}", self.kind, items, variant=res)


class Base(unittest.TestCase):
    kind = "surface"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.srv = Server({})
        self.db = Database(":memory:")
        self.lib = Library(self.t / "lib", self.db)
        self.prov = FakeProvider(self.srv, self.kind)
        reg = ProviderRegistry()
        reg.register(self.prov)
        self.mgr = DownloadManager(max_concurrent=2, backoff=(0.05,), timeout=5, history_file=self.t / "h.json")
        self.registered, self.errors = [], []
        self.acq = Acquisition(reg, self.mgr, self.lib, self.t / "staging",
                               on_registered=lambda row, v: self.registered.append(row),
                               on_error=lambda l, w: self.errors.append((l, w)))

    def tearDown(self):
        self.mgr.shutdown()
        self.srv.close()
        self.db.close()
        self.tmp.cleanup()

    def go(self, **choice):
        s = self.acq.start("polyhaven", "rock_01", **choice)
        v = self.mgr.wait(s.task_id, 20)
        end = time.time() + 5
        while v.state == DONE and not self.registered and time.time() < end:
            time.sleep(0.02)
        return s, v


class MaterialDownload(Base):
    def test_download_lands_in_the_provider_layout_with_provenance(self):
        s, v = self.go(resolution="1k")
        self.assertEqual(v.state, DONE, v.error)
        row = self.registered[0]
        p = Path(row["local_path"])
        self.assertEqual(p.relative_to(self.lib.root).parts[:2], ("PolyHaven", "Materials"))
        self.assertTrue((p / "source" / "1K" / "rock_01_diff_1k.jpg").is_file())
        self.assertEqual(row["uid"], "polyhaven:rock_01")
        self.assertEqual((row["provider"], row["provider_id"], row["asset_type"]), ("polyhaven", "rock_01", "surface"))
        self.assertEqual((row["publisher"], row["license"], row["listing_url"]), ("Rob", "CC0", "https://polyhaven.com/a/rock_01"))
        self.assertEqual(row["meta"]["provider_meta"]["tags"], ["rock", "stone"])
        self.assertEqual(self.db.get_tags(row["id"]), ["rock", "stone"])
        roles = {t["role"] for t in row["meta"]["inventory"]["textures"]}
        self.assertEqual(roles, {"base_color", "roughness", "normal"})
        self.assertEqual((p / "converted" / "provider_preview.jpg").read_bytes()[:3], b"\xff\xd8\xff")
        rec = json.loads((p / "asset.json").read_text())
        self.assertEqual((rec["uid"], rec["provider"]), ("polyhaven:rock_01", "polyhaven"))
        self.assertFalse((self.t / "staging" / "polyhaven_rock_01" / "1K").exists(), "staging is consumed")

    def test_a_second_resolution_merges_into_the_same_asset(self):
        self.go(resolution="1k")
        n = len(self.registered)
        s2 = self.acq.start("polyhaven", "rock_01", resolution="2k")
        self.mgr.wait(s2.task_id, 20)
        end = time.time() + 5
        while len(self.registered) == n and time.time() < end:
            time.sleep(0.02)
        self.assertEqual(len(self.db.search_assets()), 1, "same asset, not a duplicate")
        row = self.db.search_assets()[0]
        p = Path(row["local_path"])
        self.assertTrue((p / "source" / "1K").is_dir() and (p / "source" / "2K").is_dir())
        res = {t["resolution"] for t in row["meta"]["inventory"]["textures"]}
        self.assertEqual(res, {1024, 2048})

    def test_survives_reindex_and_a_fresh_database(self):
        self.go(resolution="1k")
        db2 = Database(":memory:")
        lib2 = Library(self.lib.root, db2)
        self.assertEqual(lib2.reindex(), 1)
        a = db2.get_asset_by_provider("polyhaven", "rock_01")
        self.assertIsNotNone(a)
        self.assertEqual(a["uid"], "polyhaven:rock_01")
        self.assertEqual(db2.provider_ids("polyhaven"), {"rock_01"})
        db2.close()

    def test_the_same_download_requested_twice_is_not_started_twice(self):
        self.srv.opts["/rock_01_diff_1k.jpg"] = {"chunk": 4096, "delay": 0.01}
        a = self.acq.start("polyhaven", "rock_01", resolution="1k")
        b = self.acq.start("polyhaven", "rock_01", resolution="1k")
        self.assertEqual(a.task_id, b.task_id)
        self.assertTrue(b.already_running)
        self.mgr.wait(a.task_id, 20)

    def test_a_failed_download_never_creates_a_library_entry(self):
        self.srv.opts["/rock_01_diff_1k.jpg"] = {"fail_first": 99, "fail_code": 503}
        s = self.acq.start("polyhaven", "rock_01", resolution="1k")
        v = self.mgr.wait(s.task_id, 20)
        self.assertEqual(v.state, FAILED)
        self.assertEqual(self.db.search_assets(), [])
        self.assertEqual(self.registered, [])

    def test_missing_preview_does_not_fail_the_download(self):
        def boom(url):
            raise ProviderError("CDN down")
        self.prov.fetch_image = boom
        s, v = self.go(resolution="1k")
        self.assertEqual(v.state, DONE)
        row = self.registered[0]
        self.assertFalse((Path(row["local_path"]) / "converted" / "provider_preview.jpg").exists())

    def test_unknown_asset_or_choice_is_a_readable_error_before_anything_downloads(self):
        with self.assertRaisesRegex(ProviderError, "no such asset"):
            self.acq.start("polyhaven", "nope")
        self.assertEqual(self.mgr.tasks(), [])

    def test_handoff_providers_refuse_downloads(self):
        from fabbridge.backend.providers.fab import FabProvider
        reg = ProviderRegistry()
        reg.register(FabProvider(client=object()))
        acq = Acquisition(reg, self.mgr, self.lib, self.t / "s2")
        with self.assertRaisesRegex(ProviderError, "does not support direct downloads"):
            acq.start("fab", "x")

    def test_registration_failure_is_reported_not_swallowed(self):
        self.lib.register_provider_download = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
        s = self.acq.start("polyhaven", "rock_01", resolution="1k")
        self.mgr.wait(s.task_id, 20)
        end = time.time() + 5
        while not self.errors and time.time() < end:
            time.sleep(0.02)
        self.assertTrue(self.errors and "adding it to the library failed" in self.errors[0][1])
        self.assertTrue(any("follow-up step failed" in n for n in self.mgr.task(s.task_id).notes))


class HdriDownload(Base):
    kind = "hdri"

    def test_exr_in_an_hdri_asset_is_an_environment_map_not_a_texture(self):
        s, v = self.go(resolution="1k")
        self.assertEqual(v.state, DONE, v.error)
        row = self.registered[0]
        self.assertEqual(row["asset_type"], "hdri")
        self.assertEqual(Path(row["local_path"]).relative_to(self.lib.root).parts[:2], ("PolyHaven", "HDRIs"))
        inv = row["meta"]["inventory"]
        self.assertEqual(inv["textures"], [])
        self.assertEqual([(h["format"], h["resolution"]) for h in inv["hdris"]], [("exr", "1K")])
        db2 = Database(":memory:")
        Library(self.lib.root, db2).reindex()                          # the type hint survives a re-index
        self.assertEqual(db2.search_assets()[0]["meta"]["inventory"]["hdris"][0]["format"], "exr")
        db2.close()

    def test_hdri_payload_for_houdini(self):
        from fabbridge.backend.houdini_bridge.payload import build_import_payload, importable
        self.go(resolution="1k")
        a = self.db.search_assets()[0]
        self.assertTrue(importable(a)[0])
        p = build_import_payload(a)
        self.assertEqual((p["asset_type"], p["meshes"], p["textures"]), ("hdri", [], []))
        self.assertTrue(Path(p["hdris"][0]["file"]).is_absolute() and Path(p["hdris"][0]["file"]).is_file())
        self.assertEqual(p["listing"]["seller"], "Rob")                  # provider metadata travels as provenance
        self.assertTrue(p["preview"].endswith("provider_preview.jpg"))


class ModelDownload(Base):
    kind = "model"

    def test_model_keeps_its_dependency_layout_and_is_classified(self):
        s, v = self.go(resolution="1k")
        self.assertEqual(v.state, DONE, v.error)
        row = self.registered[0]
        inv = row["meta"]["inventory"]
        self.assertEqual([m["file"] for m in inv["meshes"]], ["1K/rock_01.fbx"])
        self.assertEqual(inv["textures"][0]["file"], "1K/textures/rock_01_diff_1k.jpg")
        self.assertEqual(inv["textures"][0]["role"], "base_color")
        self.assertEqual(Path(row["local_path"]).relative_to(self.lib.root).parts[:2], ("PolyHaven", "Models"))
        from fabbridge.backend.houdini_bridge.payload import build_import_payload
        p = build_import_payload(row)
        self.assertEqual(p["meshes"][0]["variant"], "1K")


class LibraryLayoutSafety(unittest.TestCase):
    def test_provider_container_folders_are_not_quarantined_by_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            db = Database(":memory:")
            lib = Library(Path(d) / "lib", db)
            asset = ProviderAsset("polyhaven", "x", "X", "surface")
            stage = Path(d) / "stage" / "1K"
            stage.mkdir(parents=True)
            (stage / "x_diff_1k.jpg").write_bytes(b"1")
            lib.register_provider_download(asset, DownloadPlan("polyhaven", "x", "x", "surface", []), stage.parent)
            report = lib.recover()
            self.assertEqual(report["incomplete"], [])
            self.assertTrue((lib.root / "PolyHaven" / "Materials" / "X" / "asset.json").exists())
            half = lib.root / "PolyHaven" / "Models" / "Half"
            (half / "source").mkdir(parents=True)                         # a genuinely unfinished import, nested
            self.assertEqual(lib.recover()["incomplete"], ["Half"])
            self.assertTrue((lib.root / ".incomplete" / "Half").exists())
            self.assertEqual(lib.reindex(), 1)
            db.close()

    def test_existing_flat_libraries_still_work_and_the_schema_migrates(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "old.sqlite3"
            c = sqlite3.connect(path)                                    # a database created before providers existed
            c.executescript("""CREATE TABLE assets (id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL, origin TEXT NOT NULL, fab_listing TEXT, listing_url TEXT, publisher TEXT,
                asset_type TEXT, license TEXT, local_path TEXT, state TEXT NOT NULL DEFAULT 'downloaded',
                import_status TEXT NOT NULL DEFAULT 'none', added_at REAL NOT NULL, content_hash TEXT,
                size_bytes INTEGER DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}');
                INSERT INTO assets(uid,name,origin,added_at) VALUES('local-abc','Old Rock','browser',1);""")
            c.commit()
            c.close()
            db = Database(path)
            a = db.search_assets()[0]
            self.assertEqual((a["name"], a["provider"], a["provider_id"]), ("Old Rock", None, None))
            db.upsert_asset("polyhaven:x", "New", "provider", provider="polyhaven", provider_id="x")
            self.assertEqual(db.get_asset_by_provider("polyhaven", "x")["name"], "New")
            self.assertEqual([x["name"] for x in db.search_assets(provider="polyhaven")], ["New"])
            db.close()
            Database(path).close()                                       # opening twice must not re-run the migration badly


if __name__ == "__main__":
    unittest.main()
