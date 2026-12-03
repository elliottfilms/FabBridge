import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.fab_connector.client import FabClient, FabError
from fabbridge.backend.fab_connector.listing import (FabListing, html_to_text, parse_listing, parse_listing_ref,
                                                     parse_search)
from fabbridge.database.db import Database

FIX = Path(__file__).parent / "fixtures"
SEARCH = json.loads((FIX / "search_rock.json").read_text(encoding="utf-8"))
LISTING = json.loads((FIX / "listing_rock.json").read_text(encoding="utf-8"))
UID = LISTING["uid"]
PNG = (b"\x89PNG\r\n\x1a\n" + b"0" * 32)


class FakeResp:
    def __init__(self, data: bytes):
        self.data = data

    def read(self, n=-1):
        return self.data if n < 0 else self.data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_opener(routes: dict, log: list | None = None):
    """routes: url-substring -> bytes | Exception."""
    def opener(req, timeout=None):
        if log is not None:
            log.append(req)
        for key, val in routes.items():
            if key in req.full_url:
                if isinstance(val, Exception):
                    raise val
                return FakeResp(val)
        raise AssertionError("unrouted request: " + req.full_url)
    return opener


def client_for(routes, log=None):
    return FabClient(opener=fake_opener(routes, log), min_interval=0)


class RefTests(unittest.TestCase):
    def test_accepts_fab_urls_and_bare_uuid(self):
        for t in (f"https://www.fab.com/listings/{UID}", f"https://www.fab.com/de/listings/{UID}",
                  f"fab.com/listings/{UID}/", f"https://www.fab.com/listings/{UID.upper()}?x=1#y", f"  {UID}  "):
            self.assertEqual(parse_listing_ref(t), UID, t)

    def test_rejects_lookalikes_and_non_listings(self):
        for t in (f"https://fab.com.evil.com/listings/{UID}", f"https://evil.com/listings/{UID}",
                  f"https://www.fab.com/sellers/Quixel", f"ftp://www.fab.com/listings/{UID}",
                  "rock", "", f"https://notfab.com/listings/{UID}"):
            self.assertIsNone(parse_listing_ref(t), t)


class ParseTests(unittest.TestCase):
    def test_search_fixture(self):
        items, nxt = parse_search(SEARCH)
        self.assertEqual(len(items), 3)
        self.assertEqual(nxt, "bz0z")
        a = items[0]
        self.assertEqual(a.uid, UID)
        self.assertEqual(a.title, "Rock Sandstone")
        self.assertEqual(a.seller, "Quixel Megascans")
        self.assertIn("FBX", a.format_names)
        self.assertTrue(a.preview_url(320).startswith("https://media.fab.com/"))
        self.assertFalse(a.detailed)

    def test_detail_fixture(self):
        d = parse_listing(LISTING)
        self.assertTrue(d.detailed)
        self.assertIn("Texel density", d.description)
        self.assertNotIn("<p>", d.description)
        self.assertEqual(d.licenses, ["Personal", "Professional"])
        self.assertEqual(d.category, "Rocks & Stones")
        self.assertIn("Rock", d.tags)
        self.assertEqual(d.url, f"https://www.fab.com/listings/{UID}")
        self.assertIsNotNone(d.rating)          # 1 rating, 5.0
        self.assertGreaterEqual(len(d.gallery), 1)
        self.assertEqual(d.to_meta()["uid"], UID)
        json.dumps(d.to_meta())                 # must be JSON-safe

    def test_garbage_does_not_crash_or_invent(self):
        self.assertIsNone(parse_listing({"title": "no uid"}))
        self.assertIsNone(parse_listing("nope"))
        self.assertIsNone(parse_listing({"uid": "not-a-uuid"}))
        x = parse_listing({"uid": UID, "user": "weird", "category": 5, "assetFormats": [None, {"x": 1}],
                           "tags": ["a"], "licenses": None, "medias": [{"type": "video"}], "thumbnails": "?"})
        self.assertEqual((x.seller, x.category, x.formats, x.tags, x.gallery), ("", "", [], [], []))
        self.assertIsNone(x.preview_url())
        self.assertIsNone(x.rating)

    def test_pick_image_and_html(self):
        imgs = [{"url": "a", "width": 144}, {"url": "b", "width": 640}, {"url": "c", "width": 1280}]
        self.assertEqual(FabListing.pick_image(imgs, 320), "b")
        self.assertEqual(FabListing.pick_image(imgs, 5000), "c")
        self.assertIsNone(FabListing.pick_image([]))
        self.assertEqual(html_to_text("<p>A&amp;B</p><script>x()</script><p>C<br>D</p>"), "A&B\n\nC\nD")


class ClientTests(unittest.TestCase):
    def test_search_and_listing_roundtrip_and_headers(self):
        log = []
        c = client_for({"/i/listings/search": json.dumps(SEARCH).encode(),
                        f"/i/listings/{UID}": json.dumps(LISTING).encode()}, log)
        items, nxt = c.search("rock & roll", cursor="abc")
        self.assertEqual((len(items), nxt), (3, "bz0z"))
        self.assertIn("q=rock+%26+roll", log[0].full_url)
        self.assertIn("cursor=abc", log[0].full_url)
        self.assertEqual(c.listing(UID).title, "Rock Sandstone")
        for req in log:
            h = {k.lower(): v for k, v in req.header_items()}
            self.assertTrue(h["user-agent"].startswith("FabBridge/"))
            self.assertNotIn("cookie", h)
            self.assertNotIn("authorization", h)

    def test_host_allowlist(self):
        c = client_for({})
        with self.assertRaises(FabError):
            c.image("https://evil.example.com/x.jpg")
        with self.assertRaises(FabError):
            c.image("http://media.fab.com/x.jpg")          # not https
        with self.assertRaises(FabError):
            c._json("https://www.fab.com.evil.com/i/listings/x")

    def test_errors_are_user_readable(self):
        def http(code):
            return urllib.error.HTTPError("u", code, "x", {}, None)
        for code, word in ((404, "no listing"), (429, "rate-limiting"), (403, "blocking"), (500, "HTTP 500")):
            with self.assertRaisesRegex(FabError, word):
                client_for({"/i/listings/": http(code)}).listing(UID)
        with self.assertRaisesRegex(FabError, "Could not reach"):
            client_for({"/i/listings/": urllib.error.URLError("dns")}).listing(UID)
        with self.assertRaisesRegex(FabError, "not JSON"):
            client_for({"/i/listings/": b"<html>blocked</html>"}).listing(UID)
        with self.assertRaisesRegex(FabError, "unexpected response"):
            client_for({"/i/listings/": b"[1,2]"}).listing(UID)
        with self.assertRaisesRegex(FabError, "expected format"):
            client_for({"/i/listings/": b'{"title":"x"}'}).listing(UID)

    def test_image_size_cap(self):
        c = client_for({"media.fab.com": b"0" * ((12 << 20) + 5)})
        with self.assertRaisesRegex(FabError, "larger than expected"):
            c.image("https://media.fab.com/big.jpg")


class LinkTests(unittest.TestCase):
    def test_link_listing_updates_metadata_not_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = t / "src"
            src.mkdir()
            (src / "Rock.fbx").write_bytes(b"mesh")
            (src / "Rock_BaseColor.png").write_bytes(b"c")
            db = Database(":memory:")
            lib = Library(t / "lib", db)
            a = lib.add_from_directory(src, "My Rock", "browser")
            before = {p.name: p.read_bytes() for p in (Path(a["local_path"]) / "source").iterdir()}
            listing = parse_listing(LISTING)
            out = lib.link_listing(a["id"], listing, PNG)
            self.assertEqual(out["fab_listing"], UID)
            self.assertEqual(out["publisher"], "Quixel Megascans")
            self.assertEqual(out["license"], "Personal, Professional")
            self.assertEqual(out["listing_url"], listing.url)
            self.assertEqual(out["meta"]["listing"]["title"], "Rock Sandstone")
            self.assertIn("sandstone", db.get_tags(a["id"]))
            dest = Path(a["local_path"])
            self.assertEqual((dest / "converted" / "fab_preview.jpg").read_bytes(), PNG)
            self.assertEqual(json.loads((dest / "asset.json").read_text())["fab"]["fab_listing"], UID)
            after = {p.name: p.read_bytes() for p in (dest / "source").iterdir()}
            self.assertEqual(before, after)                       # originals untouched
            # identity is stable: re-index after linking must not create a second row
            self.assertEqual(lib.reindex(), 1)
            self.assertEqual(len(db.search_assets()), 1)
            self.assertEqual(db.get_asset(a["id"])["meta"]["listing"]["uid"], UID)
            db.close()


try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


@unittest.skipUnless(os.environ.get("FABBRIDGE_LIVE") == "1", "set FABBRIDGE_LIVE=1 to hit the real Fab endpoints")
class LiveTests(unittest.TestCase):
    def test_live_search_and_detail(self):
        c = FabClient()
        items, _ = c.search("rock", count=2)
        self.assertTrue(items)
        full = c.listing(items[0].uid)
        self.assertTrue(full.title and full.detailed)


if __name__ == "__main__":
    unittest.main()
