"""Fab publisher identity (Quixel), server-side filters, Houdini relevance and cursor paging."""
import json
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from fabbridge.backend.fab_connector.client import FabClient
from fabbridge.backend.fab_connector.listing import parse_listing
from fabbridge.backend.providers.fab import FabProvider, asset_from_listing
from fabbridge.backend.providers.fab_meta import QUIXEL_SELLER_IDS, houdini_relevance, is_quixel
from test_fab import FakeResp

QID = next(iter(QUIXEL_SELLER_IDS))


def raw(n, seller="Someone", sid="o-x", codes=("fbx",), ltype="3d-model"):
    return {"uid": f"00000000-0000-0000-0000-{n:012d}", "title": f"Asset {n}", "listingType": ltype,
            "user": {"sellerName": seller, "sellerId": sid},
            "assetFormats": [{"assetFormatType": {"code": c, "name": c.upper()}} for c in codes],
            "category": {"name": "Rocks", "path": "nature/rocks"}, "tags": [], "thumbnails": []}


class Recorder:
    """A fake Fab: 3 pages of 24; records every URL requested."""

    def __init__(self):
        self.urls = []

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        q = parse_qs(urlparse(req.full_url).query)
        page = int((q.get("cursor") or ["p0"])[0][1:])
        body = {"results": [raw(page * 24 + i) for i in range(24)],
                "cursors": {"next": f"p{page + 1}" if page < 2 else None}}
        return FakeResp(json.dumps(body).encode())


class MetaTests(unittest.TestCase):
    def test_seller_id_is_parsed_and_identifies_quixel(self):
        l = parse_listing(raw(1, "Quixel Megascans", QID))
        self.assertEqual(l.seller_id, QID)
        self.assertTrue(is_quixel(l))
        self.assertTrue(asset_from_listing(l).extra["quixel"])
        self.assertTrue(is_quixel(parse_listing(raw(2, "Quixel Megaplants", "o-unknown"))))       # known family by name
        self.assertFalse(is_quixel(parse_listing(raw(3, "Not Quixel Rocks Ltd", "o-zzz"))))        # a name that merely contains it
        self.assertFalse(is_quixel(parse_listing({**raw(4), "description": "scanned with Quixel Megascans"})))

    def test_houdini_relevance_from_format_codes(self):
        self.assertEqual(houdini_relevance(["fbx", "converted-files", "z-brush"])[0], "houdini")
        self.assertEqual(houdini_relevance(["unreal-engine", "usd"])[0], "houdini")
        self.assertEqual(houdini_relevance(["texture-set", "gltf", "additional-files"], "material")[0], "houdini")  # has glTF
        self.assertEqual(houdini_relevance(["texture-set", "additional-files"], "material")[0], "textures")
        self.assertEqual(houdini_relevance(["unreal-engine"])[0], "incompatible")
        self.assertEqual(houdini_relevance(["unreal-engine", "unity", "blender"])[0], "incompatible")
        self.assertEqual(houdini_relevance(["blender"])[0], "incompatible")
        self.assertEqual(houdini_relevance([])[0], "unknown")
        self.assertEqual(houdini_relevance(["mystery-format"])[0], "unknown")


class FilterAndPagingTests(unittest.TestCase):
    def setUp(self):
        self.rec = Recorder()
        self.p = FabProvider(FabClient(opener=self.rec, min_interval=0))

    def query(self, i=-1):
        return parse_qs(urlparse(self.rec.urls[i]).query)

    def test_server_side_filters_are_forwarded_and_unknown_ones_dropped(self):
        self.p.search("rock", None, None, "popular", 24, 0,
                      filters={"sellers": QID, "asset_formats": "fbx", "listing_types": "material", "evil": "x", "sort_by": ""})
        q = self.query()
        self.assertEqual((q["sellers"], q["asset_formats"], q["listing_types"], q["q"]), ([QID], ["fbx"], ["material"], ["rock"]))
        self.assertNotIn("evil", q)

    def test_sort_options_map_to_fabs_sort_by(self):
        self.p.search("", None, None, "newest", 24, 0)
        self.assertEqual(self.query()["sort_by"], ["-publishedAt"])
        self.p.search("", None, None, "name", 24, 0)
        self.assertEqual(self.query()["sort_by"], ["title"])
        self.p.search("", None, None, "popular", 24, 0)
        self.assertNotIn("sort_by", self.query())

    def test_paging_follows_cursors_one_request_per_page(self):
        r0 = self.p.search("x", limit=48, offset=0)
        self.assertEqual(len(r0.assets), 24)
        self.assertGreater(r0.total, 24)                              # "at least": Fab gives no total
        r1 = self.p.search("x", limit=48, offset=24)
        r2 = self.p.search("x", limit=48, offset=48)
        self.assertEqual(len(self.rec.urls), 3, "deep paging must not re-fetch earlier pages")
        self.assertEqual([a.name for a in r1.assets][:2], ["Asset 24", "Asset 25"])
        self.assertEqual([a.name for a in r2.assets][-1], "Asset 71")
        self.assertEqual(r2.total, 72)                                # last page: the count becomes exact

    def test_unseen_offset_walks_forward_instead_of_failing(self):
        r = self.p.search("fresh", limit=48, offset=48)
        self.assertEqual(r.assets[0].name, "Asset 48")
        self.assertEqual(len(self.rec.urls), 3)


if __name__ == "__main__":
    unittest.main()
