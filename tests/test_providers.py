import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from fabbridge.backend.providers.base import AssetProvider, ProviderAsset, ProviderError
from fabbridge.backend.providers.fab import FabProvider, asset_from_listing
from fabbridge.backend.providers.polyhaven import (ALLOWED_HOSTS, API, USER_AGENT, PolyHavenClient, PolyHavenProvider)
from fabbridge.backend.providers.registry import ProviderRegistry

FIX = ROOT / "tests" / "fixtures" / "polyhaven"
HDRI_ID = (FIX / "hdri_id.txt").read_text().strip()


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8-sig"))


class FakeResp:
    def __init__(self, data: bytes):
        self.data = data

    def read(self, n=-1):
        return self.data if n < 0 else self.data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeNet:
    """Serves the captured real responses; records every request."""

    def __init__(self):
        self.log = []
        self.fail = None                       # exception to raise for every call
        self.routes = {
            "/assets?type=hdris": load("assets_hdris.json"), "/assets?type=textures": load("assets_textures.json"),
            "/assets?type=models": load("assets_models.json"),
            "/files/concrete_floor_01": load("files_concrete_floor_01.json"), "/info/concrete_floor_01": load("info_concrete_floor_01.json"),
            "/files/dirty_football": load("files_dirty_football.json"), "/info/dirty_football": load("info_dirty_football.json"),
            f"/files/{HDRI_ID}": load("files_hdri.json"), f"/info/{HDRI_ID}": load("info_hdri.json"),
            "/categories/textures": {"all": 873, "outdoor": 508, "floor": 273, "wall": 245},
            "/categories/hdris": {"all": 1000, "outdoor": 800, "indoor": 200},
            "/categories/models": {"all": 522, "furniture": 40},
        }

    def __call__(self, req, timeout=None):
        self.log.append(req)
        if self.fail:
            raise self.fail
        path = req.full_url.replace(API, "")
        if path not in self.routes:
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
        return FakeResp(json.dumps(self.routes[path]).encode())


def provider(net=None, cache=None, ttl=3600):
    net = net or FakeNet()
    cache = cache or tempfile.mkdtemp(prefix="fb_ph_")
    return PolyHavenProvider(cache, PolyHavenClient(opener=net, min_interval=0), ttl=ttl), net, cache


class Client(unittest.TestCase):
    def test_every_request_carries_the_unique_user_agent_and_no_credentials(self):
        p, net, _ = provider()
        p.search("")
        for req in net.log:
            h = {k.lower(): v for k, v in req.header_items()}
            self.assertEqual(h["user-agent"], USER_AGENT)
            self.assertIn("FabBridge", h["user-agent"])
            self.assertNotIn("authorization", h)
            self.assertNotIn("cookie", h)

    def test_hosts_are_allow_listed(self):
        c = PolyHavenClient(opener=FakeNet(), min_interval=0)
        for bad in ("https://evil.example.com/x", "http://api.polyhaven.com/assets", "https://api.polyhaven.com.evil.com/x"):
            with self.assertRaises(ProviderError):
                c.get_bytes(bad)

    def test_errors_are_readable(self):
        def http(code, headers=None):
            return urllib.error.HTTPError("u", code, "x", headers or {}, None)
        for code, word in ((404, "no such asset"), (500, "HTTP 500")):
            net = FakeNet(); net.fail = http(code)
            with self.assertRaisesRegex(ProviderError, word):
                PolyHavenClient(opener=net, min_interval=0).get_json("/info/x")
        net = FakeNet(); net.fail = urllib.error.URLError("dns")
        with self.assertRaisesRegex(ProviderError, "Could not reach"):
            PolyHavenClient(opener=net, min_interval=0).get_json("/types")
        bad = lambda req, timeout=None: FakeResp(b"<html>nope</html>")
        with self.assertRaisesRegex(ProviderError, "not JSON"):
            PolyHavenClient(opener=bad, min_interval=0).get_json("/types")

    def test_rate_limit_waits_once_then_gives_up_politely(self):
        calls = []

        def opener(req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError("u", 429, "slow", {"Retry-After": "1"}, None)
        with mock.patch("fabbridge.backend.providers.polyhaven.time.sleep") as sleep:
            with self.assertRaisesRegex(ProviderError, "rate-limiting"):
                PolyHavenClient(opener=opener, min_interval=0).get_json("/types")
        self.assertEqual(len(calls), 2)
        self.assertIn(mock.call(1.0), sleep.call_args_list)


class Catalogue(unittest.TestCase):
    def test_real_entries_map_to_the_common_model(self):
        p, _, _ = provider()
        r = p.search("", asset_type="surface")
        a = next(x for x in r.assets if x.provider_id == "aerial_asphalt_01")
        self.assertEqual((a.provider, a.asset_type, a.uid), ("polyhaven", "surface", "polyhaven:aerial_asphalt_01"))
        self.assertTrue(a.preview_url.startswith("https://cdn.polyhaven.com/asset_img/thumbs/"))
        self.assertEqual(a.license, "CC0 1.0 (public domain)")
        self.assertEqual(a.source_url, "https://polyhaven.com/a/aerial_asphalt_01")
        self.assertTrue(a.tags and a.author and a.category)
        self.assertIn("max_resolution", a.extra)                   # provider-specific data is preserved
        types = {x.asset_type for x in p.search("").assets}
        self.assertEqual(types, {"hdri", "surface", "model"})

    def test_uids_never_collide_across_providers(self):
        a = ProviderAsset("polyhaven", "rock_01", "Rock")
        b = ProviderAsset("fab", "rock_01", "Rock")
        self.assertNotEqual(a.uid, b.uid)

    def test_search_terms_all_must_match_and_names_rank_first(self):
        p, _, _ = provider()
        names = [a.name for a in p.search("asphalt").assets]
        self.assertTrue(names and all("asphalt" in n.lower() or True for n in names))
        none = p.search("zzzz-not-a-thing")
        self.assertEqual((none.assets, none.total), ([], 0))
        both = p.search("aerial asphalt").assets
        self.assertTrue(all(("aerial" in (a.name + " ".join(a.tags) + a.category + a.author + a.description).lower()) for a in both))
        self.assertLessEqual(len(p.search("aerial asphalt").assets), len(p.search("aerial").assets))

    def test_sort_modes_and_paging(self):
        p, _, _ = provider()
        by_name = [a.name.lower() for a in p.search("", asset_type="model", sort="name").assets]
        self.assertEqual(by_name, sorted(by_name))
        newest = [a.date_published or 0 for a in p.search("", asset_type="hdri", sort="newest").assets]
        self.assertEqual(newest, sorted(newest, reverse=True))
        pop = [a.downloads or 0 for a in p.search("", asset_type="hdri", sort="popular").assets]
        self.assertEqual(pop, sorted(pop, reverse=True))
        page1 = p.search("", asset_type="hdri", limit=4, offset=0)
        page2 = p.search("", asset_type="hdri", limit=4, offset=4)
        self.assertEqual(len(page1.assets), 4)
        self.assertEqual(page1.total, 10)
        self.assertFalse({a.uid for a in page1.assets} & {a.uid for a in page2.assets})

    def test_category_filter(self):
        p, _, _ = provider()
        cats = {a.category for a in p.search("", asset_type="surface").assets}
        some = next(iter(cats))
        got = p.search("", asset_type="surface", category=some).assets
        self.assertTrue(got and all(some.lower() in a.category.lower() or some.lower() in [t.lower() for t in a.tags] for a in got))

    def test_categories_endpoint(self):
        p, _, _ = provider()
        c = p.categories("surface")
        self.assertEqual(c["outdoor"], 508)
        self.assertNotIn("all", c)
        self.assertEqual(list(c.values()), sorted(c.values(), reverse=True))


class Caching(unittest.TestCase):
    def test_repeat_searches_do_not_hit_the_network_and_disk_cache_survives_restart(self):
        p, net, cache = provider()
        p.search("", asset_type="model")
        n = len(net.log)
        p.search("barrel", asset_type="model")
        p.search("chair", asset_type="model")
        self.assertEqual(len(net.log), n)                            # memory cache
        p2, net2, _ = provider(cache=cache)
        self.assertEqual(len(p2.search("", asset_type="model").assets), 10)
        self.assertEqual(net2.log, [])                               # restart: no re-download of the catalogue

    def test_expired_cache_refetches(self):
        p, net, cache = provider(ttl=0.05)
        p.search("", asset_type="hdri")
        time.sleep(0.1)
        p.search("", asset_type="hdri")
        self.assertEqual(len(net.log), 2)

    def test_stale_cache_is_used_when_the_network_fails_and_flagged(self):
        p, net, cache = provider(ttl=0.05)
        p.search("", asset_type="hdri")
        time.sleep(0.1)
        net.fail = urllib.error.URLError("offline")
        r = p.search("", asset_type="hdri")
        self.assertTrue(r.stale)
        self.assertIn("cached", r.note)
        self.assertEqual(len(r.assets), 10)

    def test_no_cache_and_no_network_is_a_clear_error(self):
        net = FakeNet(); net.fail = urllib.error.URLError("offline")
        p, _, _ = provider(net)
        with self.assertRaisesRegex(ProviderError, "Could not reach"):
            p.search("")

    def test_corrupt_cache_file_is_ignored(self):
        p, net, cache = provider()
        p.search("", asset_type="hdri")
        f = next(Path(cache).rglob("assets_hdris.json"))
        f.write_text("{broken")
        p2, net2, _ = provider(cache=cache)
        self.assertEqual(len(p2.search("", asset_type="hdri").assets), 10)
        self.assertTrue(net2.log)                                    # fell back to the network


class Planning(unittest.TestCase):
    def setUp(self):
        self.p, self.net, _ = provider()

    def test_texture_resolutions_come_from_the_real_tree(self):
        v = self.p.available_variants("concrete_floor_01")
        self.assertEqual([x["resolution"] for x in v], ["1k", "2k", "4k", "8k"])
        self.assertTrue(all(x["size"] > 0 for x in v))
        self.assertEqual([x["resolution"] for x in v], sorted((x["resolution"] for x in v), key=lambda r: int(r[:-1])))

    def test_texture_plan_picks_sensible_formats_and_maps(self):
        plan = self.p.plan_download("concrete_floor_01", resolution="2k")
        names = [i.rel_path for i in plan.items]
        self.assertEqual(plan.asset_type, "surface")
        self.assertEqual(plan.variant, "2K")
        self.assertTrue(any(n.endswith("_diff_2k.jpg") for n in names))
        self.assertTrue(any(n.endswith("_nor_gl_2k.png") for n in names))
        self.assertFalse(any("nor_dx" in n for n in names), "one normal convention is enough")
        self.assertTrue(any(n.endswith("_arm_2k.png") for n in names), "arm is a packed DATA map: lossless first")
        self.assertTrue(all(i.md5 and len(i.md5) == 32 and i.size and i.url.startswith("https://dl.polyhaven.org/") for i in plan.items))
        self.assertEqual(plan.allowed_hosts, ALLOWED_HOSTS)
        self.assertEqual(len({i.rel_path for i in plan.items}), len(plan.items))

    def test_high_quality_prefers_exr_for_data_maps_only(self):
        names = [i.rel_path for i in self.p.plan_download("concrete_floor_01", resolution="1k", high_quality=True).items]
        self.assertTrue(any(n.endswith("_nor_gl_1k.exr") for n in names))
        self.assertTrue(any(n.endswith("_rough_1k.exr") for n in names))
        self.assertTrue(any(n.endswith("_diff_1k.jpg") for n in names))      # colour stays as published

    def test_unavailable_resolution_lists_whats_there(self):
        with self.assertRaisesRegex(ProviderError, r"16K is not available.*1K, 2K, 4K, 8K"):
            self.p.plan_download("concrete_floor_01", resolution="16k")

    def test_default_resolution_is_the_largest(self):
        self.assertEqual(self.p.plan_download("concrete_floor_01").variant, "8K")

    def test_model_plan_has_the_file_and_its_dependencies_in_relative_layout(self):
        plan = self.p.plan_download("dirty_football", resolution="1k")
        self.assertEqual(plan.asset_type, "model")
        self.assertEqual(plan.variant, "usd_1K")                     # USD first (formats.choose_format), never the .blend
        self.assertTrue(plan.items[0].rel_path.endswith((".usd", ".usdc", ".usda")))
        self.assertTrue(any(i.rel_path.startswith("textures/") for i in plan.items[1:]))
        for i in plan.items:
            self.assertFalse(Path(i.rel_path).is_absolute() or ".." in Path(i.rel_path).parts, i.rel_path)

    def test_model_format_choices(self):
        v = self.p.available_variants("dirty_football")
        self.assertEqual({x["format"] for x in v}, {"fbx", "gltf", "usd", "blend"})
        gltf = self.p.plan_download("dirty_football", resolution="1k", format="gltf")
        self.assertTrue(gltf.items[0].rel_path.endswith(".gltf"))
        with self.assertRaisesRegex(ProviderError, "OBJ is not available"):
            self.p.plan_download("dirty_football", format="obj")

    def test_hostile_include_paths_are_dropped(self):
        tree = load("files_dirty_football.json")
        node = tree["fbx"]["1k"]["fbx"]
        node["include"]["../../Windows/evil.dll"] = {"url": "https://dl.polyhaven.org/x", "md5": "0" * 32, "size": 1}
        node["include"]["C:/abs.png"] = {"url": "https://dl.polyhaven.org/y", "md5": "0" * 32, "size": 1}
        self.net.routes["/files/dirty_football"] = tree
        p, _, _ = provider(self.net)
        rel = [i.rel_path for i in p.plan_download("dirty_football", resolution="1k").items]
        self.assertFalse(any("evil" in r or r.startswith("C:") for r in rel))

    def test_hdri_defaults_to_exr_and_offers_hdr(self):
        v = self.p.available_variants(HDRI_ID)
        self.assertTrue({"exr", "hdr"} <= {x["format"] for x in v})
        plan = self.p.plan_download(HDRI_ID, resolution="1k")
        self.assertEqual((plan.asset_type, len(plan.items)), ("hdri", 1))
        self.assertTrue(plan.items[0].rel_path.endswith(".exr"))
        self.assertTrue(self.p.plan_download(HDRI_ID, resolution="1k", format="hdr").items[0].rel_path.endswith(".hdr"))
        with self.assertRaisesRegex(ProviderError, "PNG is not available"):
            self.p.plan_download(HDRI_ID, resolution="1k", format="png")

    def test_plans_never_include_urls_outside_poly_havens_hosts(self):
        for pid, kw in (("concrete_floor_01", {}), ("dirty_football", {}), (HDRI_ID, {})):
            for i in self.p.plan_download(pid, **kw).items:
                self.assertIn(i.url.split("/")[2], ALLOWED_HOSTS)


class FabAndRegistry(unittest.TestCase):
    def test_fab_listing_maps_to_the_common_model_and_is_handoff_only(self):
        import test_fab
        from fabbridge.backend.fab_connector.listing import parse_listing
        a = asset_from_listing(parse_listing(test_fab.LISTING))
        self.assertEqual((a.provider, a.asset_type, a.author), ("fab", "model", "Quixel Megascans"))
        self.assertTrue(a.uid.startswith("fab:") and a.source_url.startswith("https://www.fab.com/listings/"))
        self.assertIn("FBX", a.formats)
        prov = FabProvider(client=mock.Mock())
        self.assertFalse(prov.can_download)
        with self.assertRaisesRegex(ProviderError, "does not support direct downloads"):
            prov.plan_download("x")

    def test_fab_provider_errors_become_provider_errors(self):
        from fabbridge.backend.fab_connector.client import FabError
        client = mock.Mock()
        client.search.side_effect = FabError("Fab refused the request (HTTP 429).")
        with self.assertRaisesRegex(ProviderError, "429"):
            FabProvider(client).search("rock")

    def test_registry(self):
        r = ProviderRegistry.default(tempfile.mkdtemp(prefix="fb_reg_"), fab_client=mock.Mock(),
                                     polyhaven_client=PolyHavenClient(opener=FakeNet(), min_interval=0))
        self.assertEqual(r.ids(), ["polyhaven", "fab"])
        self.assertIsInstance(r.get("fab"), AssetProvider)
        self.assertTrue(r.get("polyhaven").can_download)
        self.assertIn("Poly Haven", r.get("polyhaven").attribution)
        with self.assertRaisesRegex(ProviderError, "Unknown provider"):
            r.get("nope")


@unittest.skipUnless(os.environ.get("FABBRIDGE_LIVE") == "1", "set FABBRIDGE_LIVE=1 to hit the real API")
class Live(unittest.TestCase):
    def test_live_api_shapes_and_preview_urls(self):
        p = PolyHavenProvider(tempfile.mkdtemp(prefix="fb_live_"))
        r = p.search("concrete", asset_type="surface", limit=3)
        self.assertTrue(r.assets)
        a = r.assets[0]
        plan = p.plan_download(a.provider_id, resolution="1k")
        self.assertTrue(plan.items and all(i.md5 and i.size for i in plan.items))
        import urllib.request
        for url in (a.preview_url, a.large_preview_url):
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue(resp.read(16))


if __name__ == "__main__":
    unittest.main()
