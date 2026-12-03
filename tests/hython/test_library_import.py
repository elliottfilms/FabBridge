"""Runs INSIDE Houdini: imports the asset that the Chrome end-to-end test registered, exactly as FabBridge would.

    set FABBRIDGE_E2E_KEEP=<dir written by tests/test_chrome_e2e.py>   hython tests/hython/test_library_import.py
"""
import os
import sys
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(ROOT / "src"))

from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.houdini_bridge.payload import build_import_payload
from fabbridge.database.db import Database
from fabbridge_houdini import importer

KEEP = Path(os.environ.get("FABBRIDGE_E2E_KEEP", ""))


@unittest.skipUnless(KEEP.is_dir(), "set FABBRIDGE_E2E_KEEP")
class DownloadedViaChromeThenHoudini(unittest.TestCase):
    def test_component_and_sop_imports_of_the_downloaded_asset(self):
        db = Database(":memory:")
        lib = Library(KEEP / "library", db)
        lib.reindex()
        a = db.search_assets()[0]
        payload = build_import_payload(a, lib.root)
        print("asset:", a["name"], "meshes:", [(Path(m["file"]).name, m["format"]) for m in payload["meshes"]],
              "textures:", len(payload["textures"]))
        r = importer.run_import(payload, {"target": "component"})
        print("component:", r["ok"], r["message"][:240], r["nodes"])
        self.assertTrue(r["ok"], r["message"])
        self.assertEqual(len(r["nodes"]), 1)                                   # ONE container
        self.assertIn("MaterialX", r["message"])
        self.assertTrue(Path(r["usd"]).is_file())
        o = importer.run_import(payload, {"target": "obj"})
        print("obj:", o["ok"], o["message"][:160], o["nodes"])
        self.assertTrue(o["ok"], o["message"])
        self.assertEqual(len(o["nodes"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
