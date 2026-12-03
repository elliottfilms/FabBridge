"""Opt-in: REAL downloads from Poly Haven for all three asset types (set FABBRIDGE_LIVE=1).

Picks the smallest 1K asset of each type from a sample of the live catalogue (to keep the download tiny and polite),
downloads it through the real DownloadManager (MD5 + size verified against the API), and registers it in a throwaway
library. Set FABBRIDGE_LIVE_DIR to keep the result for inspection (used by the Houdini tests).
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend.acquisition import Acquisition
from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.downloads.manager import DONE, DownloadManager
from fabbridge.backend.providers.base import ProviderError
from fabbridge.backend.providers.polyhaven import PolyHavenProvider
from fabbridge.backend.providers.registry import ProviderRegistry
from fabbridge.database.db import Database

SAMPLE = 25


@unittest.skipUnless(os.environ.get("FABBRIDGE_LIVE") == "1", "set FABBRIDGE_LIVE=1 to download from Poly Haven")
class LivePolyHaven(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = os.environ.get("FABBRIDGE_LIVE_DIR")
        cls.tmp = None if base else tempfile.TemporaryDirectory()
        cls.base = Path(base or cls.tmp.name)
        cls.base.mkdir(parents=True, exist_ok=True)
        cls.prov = PolyHavenProvider(cls.base / "cache")
        reg = ProviderRegistry()
        reg.register(cls.prov)
        cls.db = Database(":memory:")
        cls.lib = Library(cls.base / "library", cls.db)
        cls.mgr = DownloadManager(max_concurrent=2, history_file=cls.base / "history.json")
        cls.rows = []
        cls.acq = Acquisition(reg, cls.mgr, cls.lib, cls.base / "staging", on_registered=lambda r, v: cls.rows.append(r))

    @classmethod
    def tearDownClass(cls):
        cls.mgr.shutdown()
        if cls.tmp:
            cls.tmp.cleanup()

    def smallest(self, asset_type):
        best = None
        for a in self.prov.search("", asset_type=asset_type, sort="popular", limit=SAMPLE).assets:
            try:
                plan = self.prov.plan_download(a.provider_id, resolution="1k")
            except ProviderError:
                continue
            if best is None or plan.total_size < best[1]:
                best = (a, plan.total_size)
        self.assertIsNotNone(best, f"no downloadable {asset_type} found")
        return best

    def download(self, asset_type, **choice):
        a, size = self.smallest(asset_type)
        n = len(self.rows)
        s = self.acq.start("polyhaven", a.provider_id, resolution="1k", **choice)
        v = self.mgr.wait(s.task_id, 300)
        self.assertEqual(v.state, DONE, v.error)
        end = time.time() + 20
        while len(self.rows) == n and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(len(self.rows), n + 1, "the download was not registered in the library")
        print(f"\n[live] {asset_type}: {a.provider_id} ({a.name}) {v.plan.variant}: {len(v.plan.items)} file(s), "
              f"{v.done_bytes / 1e6:.2f} MB, verified md5+size", flush=True)
        for it in v.plan.items:
            print(f"        {it.rel_path}  {(it.size or 0) / 1e3:.0f} KB", flush=True)
        return a, v, self.rows[-1]

    def test_1_hdri(self):
        a, v, row = self.download("hdri")
        self.assertEqual(row["asset_type"], "hdri")
        inv = row["meta"]["inventory"]
        self.assertEqual([h["format"] for h in inv["hdris"]], ["exr"])
        self.assertEqual(inv["textures"], [])
        f = Path(row["local_path"]) / "source" / inv["hdris"][0]["file"]
        self.assertEqual(f.read_bytes()[:4], b"v/1\x01", "an OpenEXR file starts with the EXR magic number")

    def test_2_material(self):
        a, v, row = self.download("surface")
        self.assertEqual(row["asset_type"], "surface")
        roles = {t["role"] for t in row["meta"]["inventory"]["textures"]}
        self.assertIn("base_color", roles)
        self.assertTrue(roles & {"normal", "roughness"}, roles)
        for t in row["meta"]["inventory"]["textures"]:
            self.assertTrue((Path(row["local_path"]) / "source" / t["file"]).is_file())
        print(f"        roles identified from the real file names: {sorted(roles)}", flush=True)

    def test_3_model(self):
        a, v, row = self.download("model")
        self.assertEqual(row["asset_type"], "model")
        inv = row["meta"]["inventory"]
        self.assertTrue(inv["meshes"], "no mesh file found")
        self.assertEqual(inv["meshes"][0]["format"], "fbx")
        self.assertTrue(inv["textures"], "model dependencies (textures) were not downloaded")
        mesh = Path(row["local_path"]) / "source" / inv["meshes"][0]["file"]
        self.assertTrue(mesh.read_bytes()[:18].startswith(b"Kaydara FBX Binary"), "not a binary FBX")
        print(f"        textures: {[t['role'] for t in inv['textures']]}", flush=True)

    def test_4_everything_survives_a_restart(self):
        for t in ("hdri", "surface", "model"):
            if not any(r["asset_type"] == t for r in self.rows):
                self.skipTest("run the whole class: earlier downloads are needed")
        db2 = Database(":memory:")
        self.assertEqual(Library(self.lib.root, db2).reindex(), len(self.rows))
        self.assertEqual({a["asset_type"] for a in db2.search_assets()}, {"hdri", "surface", "model"})
        self.assertEqual(len(db2.provider_ids("polyhaven")), len(self.rows))
        db2.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
