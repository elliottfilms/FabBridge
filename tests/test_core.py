import json
import socket
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fabbridge.backend.asset_manager.library import Library, inspect_directory
from fabbridge.backend.asset_manager.textures import classify_texture, build_texture_set
from fabbridge.backend.ingest.archives import ArchiveError, extract_zip, looks_like_asset
from fabbridge.backend.ingest.folder_watch import FolderWatcher
from fabbridge.backend.ingest.launcher_socket import LauncherReceiver, extract_assets
from fabbridge.database.db import Database


def make_asset(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


class TextureTests(unittest.TestCase):
    def roles(self, names):
        return {n: classify_texture(n)["role"] for n in names}

    def test_common_conventions(self):
        r = self.roles([
            "Rock_BaseColor.png", "rock_albedo_4k.jpg", "T_Rock_D.png", "Rock_Roughness.png",
            "Rock_Metallic.png", "Rock_Normal.png", "Rock_NormalGL.png", "Rock_Displacement.exr",
            "Rock_Height.tif", "Rock_AO.png", "Rock_AmbientOcclusion.png", "Rock_Opacity.png",
            "Rock_Emissive.png", "Rock_Specular.png", "rockNormal.png"])
        self.assertEqual(r["Rock_BaseColor.png"], "base_color")
        self.assertEqual(r["rock_albedo_4k.jpg"], "base_color")
        self.assertEqual(r["Rock_Roughness.png"], "roughness")
        self.assertEqual(r["Rock_Metallic.png"], "metallic")
        self.assertEqual(r["Rock_Normal.png"], "normal")
        self.assertEqual(r["Rock_NormalGL.png"], "normal")
        self.assertEqual(r["Rock_Displacement.exr"], "displacement")
        self.assertEqual(r["Rock_Height.tif"], "displacement")
        self.assertEqual(r["Rock_AO.png"], "ao")
        self.assertEqual(r["Rock_AmbientOcclusion.png"], "ao")
        self.assertEqual(r["Rock_Opacity.png"], "opacity")
        self.assertEqual(r["Rock_Emissive.png"], "emissive")
        self.assertEqual(r["Rock_Specular.png"], "specular")
        self.assertEqual(r["rockNormal.png"], "normal")

    def test_colourspace_follows_role(self):
        self.assertEqual(classify_texture("a_basecolor.png")["colorspace"], "sRGB")
        self.assertEqual(classify_texture("a_emissive.png")["colorspace"], "sRGB")
        for n in ("a_roughness.png", "a_normal.png", "a_displacement.exr", "a_ao.png", "a_metallic.png"):
            self.assertEqual(classify_texture(n)["colorspace"], "raw", n)

    def test_packed_unknown_nonimage_udim_res(self):
        self.assertTrue(classify_texture("x_ORM.png")["packed"])
        self.assertEqual(classify_texture("mystery.png")["role"], "unknown")
        self.assertIsNone(classify_texture("model.fbx"))
        info = classify_texture("body_BaseColor.1002.png")
        self.assertEqual(info["udim"], 1002)
        self.assertEqual(classify_texture("a_albedo_4K.png")["resolution"], 4096)

    def test_missing_maps_are_absent(self):
        s = build_texture_set(["a_basecolor.png", "a_normal.png"])
        self.assertEqual(set(s), {"base_color", "normal"})


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.db = Database(":memory:")
        self.lib = Library(self.t / "lib", self.db)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def sample(self, name="src1", extra=b""):
        return make_asset(self.t / name, {
            "Rock_LOD0.fbx": b"mesh0" + extra, "Rock_LOD1.fbx": b"mesh1",
            "Rock_BaseColor.png": b"c", "Rock_Normal.png": b"n", "readme.txt": b"hi"})

    def test_inspect(self):
        inv = inspect_directory(self.sample())
        self.assertEqual(inv["formats"], ["fbx"])
        self.assertEqual(inv["lods"], [0, 1])
        self.assertEqual({t["role"] for t in inv["textures"]}, {"base_color", "normal"})
        self.assertEqual(inv["other_files"], ["readme.txt"])

    def test_add_preserves_original_and_writes_metadata(self):
        src = self.sample()
        a = self.lib.add_from_directory(src, "Rock Pile", "browser", listing_url="https://fab.com/x")
        self.assertEqual(a["asset_type"], "model")
        self.assertTrue(src.exists(), "copy mode must leave the original")
        dest = Path(a["local_path"])
        self.assertEqual((dest / "source" / "Rock_LOD0.fbx").read_bytes(), b"mesh0")
        meta = json.loads((dest / "asset.json").read_text())
        self.assertEqual(meta["fab"]["listing_url"], "https://fab.com/x")

    def test_duplicate_detection(self):
        a = self.lib.add_from_directory(self.sample("s1"), "Rock", "browser")
        b = self.lib.add_from_directory(self.sample("s2"), "Rock again", "browser")
        self.assertTrue(b.get("duplicate"))
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(self.db.search_assets()), 1)
        c = self.lib.add_from_directory(self.sample("s3", extra=b"different"), "Rock v2", "browser")
        self.assertNotEqual(a["id"], c["id"])

    def test_surface_type_and_search(self):
        s = make_asset(self.t / "mat", {"Mud_albedo.png": b"1", "Mud_roughness.png": b"2"})
        a = self.lib.add_from_directory(s, "Mud", "local")
        self.assertEqual(a["asset_type"], "surface")
        self.assertEqual(len(self.db.search_assets("mu")), 1)
        self.assertEqual(len(self.db.search_assets("100%")), 0)  # LIKE wildcards are escaped
        self.assertEqual(len(self.db.search_assets(asset_type="model")), 0)

    def test_missing_and_reindex_and_delete_safety(self):
        a = self.lib.add_from_directory(self.sample(), "Rock", "browser")
        self.db.add_tags(a["id"], ["Stone", "rock"])
        self.assertEqual(self.db.get_tags(a["id"]), ["rock", "stone"])
        # fresh DB rebuilt from disk
        db2 = Database(":memory:")
        self.assertEqual(Library(self.lib.root, db2).reindex(), 1)
        self.assertEqual(len(db2.search_assets()), 1)
        db2.close()
        # missing detection
        import shutil
        shutil.rmtree(Path(a["local_path"]) / "source")
        self.assertEqual(len(self.lib.check_missing()), 1)
        self.assertEqual(self.db.get_asset(a["id"])["state"], "missing")
        # delete refuses folders outside the library
        outside = make_asset(self.t / "outside", {"asset.json": b"{}", "keep.txt": b"x"})
        uid = self.db.upsert_asset("u-out", "Out", "local", local_path=str(outside))
        self.lib.delete(uid)
        self.assertTrue((outside / "keep.txt").exists())
        self.assertIsNone(self.db.get_asset(uid))


class IngestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def zip_of(self, path: Path, files: dict[str, bytes]):
        with zipfile.ZipFile(path, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        return path

    def test_extract_and_descend(self):
        z = self.zip_of(self.t / "a.zip", {"Rock/mesh.fbx": b"m", "Rock/c_basecolor.png": b"c"})
        out = extract_zip(z, self.t / "out")
        self.assertEqual(out.name, "Rock")
        self.assertTrue(looks_like_asset(z))

    def test_zip_slip_refused(self):
        z = self.zip_of(self.t / "evil.zip", {"../escaped.txt": b"x"})
        with self.assertRaises(ArchiveError):
            extract_zip(z, self.t / "out")
        self.assertFalse((self.t / "escaped.txt").exists())

    def test_not_zip(self):
        p = self.t / "x.7z"
        p.write_bytes(b"not a zip")
        with self.assertRaises(ArchiveError):
            extract_zip(p, self.t / "o")
        self.assertFalse(looks_like_asset(p))

    def test_folder_watch_waits_for_stable_size(self):
        dl = self.t / "dl"
        dl.mkdir()
        self.zip_of(dl / "old.zip", {"m.fbx": b"1"})
        w = FolderWatcher(dl)
        self.zip_of(dl / "new.zip", {"m.fbx": b"1"})
        self.zip_of(dl / "docs.zip", {"readme.txt": b"1"})
        (dl / "part.zip.crdownload").write_bytes(b"x")
        self.assertEqual(w.poll(), [])           # first sighting: size not yet confirmed
        self.assertEqual([p.name for p in w.poll()], ["new.zip"])  # stable; docs.zip isn't an asset
        self.assertEqual(w.poll(), [])           # reported once

    def test_extract_assets_only_trusts_real_paths(self):
        real = self.t / "Rock"
        real.mkdir()
        payload = [{"name": "Rock Pile", "files": [str(real)], "bogus": "/no/such/path/x"}]
        got = extract_assets(payload)
        self.assertEqual(got[0]["name"], "Rock Pile")
        self.assertEqual(got[0]["paths"], [real])
        self.assertEqual(extract_assets({"name": "x", "p": "/nope/nope"}), [])

    def test_launcher_socket_roundtrip_and_capture(self):
        real = self.t / "Rock"
        real.mkdir()
        got = []
        rx = LauncherReceiver(0, self.t / "caps", lambda a, p: got.append((a, p)))
        port = rx.start()
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(json.dumps({"title": "Rock Ünicode", "path": str(real)}).encode("utf-8"))
            for _ in range(50):
                if got:
                    break
                time.sleep(0.05)
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"{not json")
            time.sleep(0.3)
        finally:
            rx.stop()
        self.assertEqual(got[0][0][0]["name"], "Rock Ünicode")
        self.assertEqual(len(got), 1)
        self.assertEqual(len(list((self.t / "caps").glob("*.json"))), 2)  # both captured verbatim


if __name__ == "__main__":
    unittest.main()


class DeleteZipAfterImport(unittest.TestCase):
    def test_downloaded_zip_is_removed_only_after_a_successful_import(self):
        import tempfile, zipfile
        from types import SimpleNamespace
        from fabbridge.application.workers import IngestJob, IngestWorker
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            d = Path(d)
            z = d / "asset.zip"
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("a/mesh.fbx", "x")
            added = []
            lib = SimpleNamespace(add_from_directory=lambda *a, **k: added.append(a) or {"id": 1})
            ctx = SimpleNamespace(library=lib, settings=SimpleNamespace(temp_dir=str(d / "tmp"), delete_archives_after_import=True))
            w = IngestWorker.__new__(IngestWorker)
            w.ctx = ctx
            w._ingest(IngestJob(z, "local"))                                  # hand-picked: kept
            self.assertTrue(z.exists())
            w._ingest(IngestJob(z, "browser", delete_source=True))
            self.assertFalse(z.exists())
            self.assertEqual(len(added), 2)
