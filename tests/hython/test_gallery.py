"""Runs INSIDE Houdini (hython): Asset Gallery registration, replace-not-duplicate, rebuild after moving the library.

    hython tests/hython/test_gallery.py
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(Path(__file__).parent))

import hou_assets as H
from fabbridge_houdini import importer
from fabbridge_houdini.usd import gallery

TMP = Path(tempfile.mkdtemp(prefix="fb_gal_"))
TEX = [("Rock_BaseColor.png", "base_color"), ("Rock_Roughness.png", "roughness")]


def ds_for(db):
    return hou.AssetGalleryDataSource(str(db).replace("\\", "/"))


def import_with_gallery(name, db, lods=(0,), gallery_on=True, extra=None):
    asset = H.make_asset(TMP, name, lods, TEX)
    asset["asset_type"] = "model"
    asset["preview"] = asset["textures"][0]["file"]
    asset["gallery_db"] = str(db)
    asset["listing"] = {"uid": "u", "title": "Rock", "seller": "Quixel Megascans", "url": "https://www.fab.com/listings/u",
                        "tags": ["rock", "nature"], "licenses": ["Personal", "Professional"]}
    asset.update(extra or {})
    return asset, importer.run_import(asset, {"target": "component", "gallery": gallery_on})


class Registration(unittest.TestCase):
    def test_component_is_registered_with_everything_the_catalog_needs(self):
        db = TMP / "one" / gallery.GALLERY_NAME
        asset, r = import_with_gallery("reg", db, lods=(0, 1))
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("Added to the FabBridge Asset Gallery", r["message"])
        self.assertTrue(r["gallery"])
        ds = ds_for(db)
        ids = ds.itemIds()
        self.assertEqual(len(ids), 1)
        i = ids[0]
        self.assertEqual(ds.label(i), "reg")
        self.assertEqual(Path(ds.filePath(i)).resolve(), Path(r["usd"]).resolve())
        self.assertEqual(ds.typeName(i), "asset")
        info = json.loads(ds.blindData(i).decode("utf-8"))
        self.assertEqual((info["publisher"], info["url"]), ("Quixel Megascans", "https://www.fab.com/listings/u"))
        self.assertEqual(info["license"], "Personal, Professional")
        self.assertEqual(ds.metadata(i)["publisher"], "Quixel Megascans")
        self.assertEqual(set(ds.tags(i)), {"FabBridge", "model", "rock", "nature"})
        thumb = ds.thumbnail(i)
        self.assertTrue(thumb.startswith(b"\x89PNG"), "thumbnail is a PNG")
        import OpenImageIO as oiio
        fd = TMP / "thumb_check.png"
        fd.write_bytes(thumb)
        spec = oiio.ImageBuf(str(fd)).spec()
        self.assertLessEqual(max(spec.width, spec.height), gallery.THUMB_SIZE)

    def test_reimport_replaces_instead_of_duplicating_and_other_assets_accumulate(self):
        db = TMP / "two" / gallery.GALLERY_NAME
        a1, r1 = import_with_gallery("same", db)
        self.assertTrue(r1["ok"], r1["message"])
        hou.hipFile.clear(suppress_save_prompt=True)
        r1b = importer.run_import(a1, {"target": "component", "gallery": True})        # re-process the same asset
        self.assertTrue(r1b["ok"], r1b["message"])
        self.assertEqual(len(ds_for(db).itemIds()), 1)
        _, r2 = import_with_gallery("other", db)
        self.assertTrue(r2["ok"], r2["message"])
        labels = sorted(ds_for(db).label(i) for i in ds_for(db).itemIds())
        self.assertEqual(labels, ["other", "same"])

    def test_catalog_persists_on_disk(self):
        db = TMP / "persist" / gallery.GALLERY_NAME
        import_with_gallery("persist", db)
        self.assertTrue(db.is_file() and db.stat().st_size > 0)
        self.assertEqual(len(hou.AssetGalleryDataSource(str(db).replace("\\", "/")).itemIds()), 1)


class OptInAndFailures(unittest.TestCase):
    def test_off_by_default_creates_nothing(self):
        db = TMP / "off" / gallery.GALLERY_NAME
        _, r = import_with_gallery("off", db, gallery_on=False)
        self.assertTrue(r["ok"], r["message"])
        self.assertNotIn("gallery", r)
        self.assertFalse(db.exists())
        self.assertNotIn("Asset Gallery", r["message"])

    def test_a_catalog_problem_never_fails_the_import(self):
        _, r = import_with_gallery("badext", TMP / "bad" / "catalog.txt")
        self.assertTrue(r["ok"], r["message"])
        self.assertIn("Asset Gallery registration failed", r["message"])
        self.assertIn(".db", r["message"])
        self.assertNotIn("gallery", r)
        self.assertTrue(Path(r["usd"]).is_file())                    # the component itself is fine

    def test_missing_location_is_explained(self):
        asset = H.make_asset(TMP, "noloc", (0,), TEX)
        r = importer.run_import(asset, {"target": "component", "gallery": True})
        self.assertTrue(r["ok"])
        self.assertIn("no catalog location", r["message"])

    def test_no_preview_still_registers_with_an_empty_thumbnail(self):
        db = TMP / "nopreview" / gallery.GALLERY_NAME
        _, r = import_with_gallery("nopreview", db, extra={"preview": None})
        self.assertTrue(r["ok"], r["message"])
        ds = ds_for(db)
        self.assertEqual(len(ds.itemIds()), 1)
        self.assertEqual(ds.thumbnail(ds.itemIds()[0]), b"")


class Rebuild(unittest.TestCase):
    def make_library(self, root: Path):
        """Two real library-style assets (asset.json + converted/usd component), built by the importer."""
        out = []
        for name in ("alpha", "beta"):
            asset = H.make_asset(root, name, (0,), TEX)
            r = importer.run_import(asset, {"target": "component"})
            assert r["ok"], r["message"]
            (root / name / "asset.json").write_text(json.dumps({
                "name": name.title(), "origin": "browser", "asset_type": "model",
                "inventory": {"textures": [{"file": "Rock_BaseColor.png", "role": "base_color"}]},
                "fab": {"publisher": "Pub", "license": "Personal", "listing_url": "https://fab.com/x"},
                "listing": {"tags": ["stone"]}}), encoding="utf-8")
            out.append(r["usd"])
        return out

    def test_rebuild_registers_every_component_and_reports_bad_records(self):
        lib = TMP / "lib1"
        self.make_library(lib)
        (lib / "broken").mkdir()
        (lib / "broken" / "asset.json").write_text("{not json", encoding="utf-8")
        rep = gallery.rebuild(str(lib))
        self.assertEqual(len(rep["registered"]), 2)
        self.assertEqual([s[0] for s in rep["skipped"]], ["broken"])
        self.assertIn("unreadable", rep["skipped"][0][1])
        ds = ds_for(rep["db"])
        self.assertEqual(sorted(ds.label(i) for i in ds.itemIds()), ["Alpha", "Beta"])
        i = next(i for i in ds.itemIds() if ds.label(i) == "Alpha")
        self.assertEqual(json.loads(ds.blindData(i))["publisher"], "Pub")
        self.assertIn("stone", ds.tags(i))
        self.assertTrue(ds.thumbnail(i).startswith(b"\x89PNG"))        # built from the base-colour texture

    def test_rebuild_is_idempotent(self):
        lib = TMP / "lib2"
        self.make_library(lib)
        gallery.rebuild(str(lib))
        gallery.rebuild(str(lib))
        self.assertEqual(len(ds_for(str(lib / gallery.GALLERY_NAME)).itemIds()), 2)

    def test_rebuild_after_moving_the_library_repoints_the_items(self):
        old = TMP / "lib3"
        self.make_library(old)
        gallery.rebuild(str(old))
        new = TMP / "moved" / "lib3"
        new.parent.mkdir()
        shutil.copytree(old, new)
        shutil.rmtree(old)
        (new / gallery.GALLERY_NAME).unlink()                          # catalog paths are stale after a move
        rep = gallery.rebuild(str(new))
        ds = ds_for(rep["db"])
        paths = [Path(ds.filePath(i)).resolve() for i in ds.itemIds()]
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(new.resolve() in p.parents and p.is_file() for p in paths), paths)

    def test_empty_library_registers_nothing(self):
        lib = TMP / "empty"
        lib.mkdir()
        rep = gallery.rebuild(str(lib))
        self.assertEqual((rep["registered"], rep["skipped"]), ([], []))


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.stdout.flush()
    hou.exit(0 if result.wasSuccessful() else 1)
