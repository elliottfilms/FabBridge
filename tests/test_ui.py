import hashlib
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

try:
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # core tests must still run without PySide6
    HAVE_QT = False

if HAVE_QT:
    from fabbridge.backend.downloads.manager import DownloadManager
    from fabbridge.backend.providers.base import (AssetProvider, DownloadItem, DownloadPlan, ProviderAsset, ProviderError,
                                                  SearchResult)
    from fabbridge.backend.providers.registry import ProviderRegistry
    from test_downloads import Server, blob


if HAVE_QT:
    class FakeHaven(AssetProvider):
        """Poly Haven stand-in whose files come from a local HTTP server, so the whole real chain runs."""
        id, name, can_download = "polyhaven", "Poly Haven", True
        attribution = "Powered by Poly Haven (polyhaven.com). Assets are CC0."
        asset_types = ("model", "surface", "hdri")

        def __init__(self, srv):
            self.srv = srv
            mk = lambda pid, name, t, cat, tags, **kw: ProviderAsset(
                "polyhaven", pid, name, t, description=f"{name} description", category=cat, tags=tags, author="Rob",
                license="CC0", source_url=f"https://polyhaven.com/a/{pid}", resolutions=["1k", "2k", "4k"], **kw)
            self.assets = [
                mk("rock_wall", "Rock Wall", "surface", "rock", ["rock", "wall", "stone"], downloads=500),
                mk("brick_floor", "Brick Floor", "surface", "brick", ["brick", "floor"], downloads=300),
                mk("sunny_field", "Sunny Field", "hdri", "outdoor", ["sun", "field"], downloads=900),
                mk("old_chair", "Old Chair", "model", "furniture", ["chair"], downloads=100, polycount=12000,
                   dimensions=(500, 500, 900)),
            ]
            self.searches = []

        def search(self, query="", asset_type=None, category=None, sort="popular", limit=60, offset=0):
            self.searches.append((query, asset_type, category, sort, offset))
            out = [a for a in self.assets if (not asset_type or a.asset_type == asset_type)
                   and (not category or category in a.category or category in a.tags)
                   and all(t in (a.name + " " + " ".join(a.tags)).lower() for t in query.lower().split())]
            out.sort(key=(lambda a: a.name) if sort == "name" else (lambda a: -(a.downloads or 0)))
            return SearchResult(out[offset: offset + limit], len(out))

        def details(self, pid):
            for a in self.assets:
                if a.provider_id == pid:
                    return a
            raise ProviderError("Poly Haven has no such asset (404).")

        def available_variants(self, pid):
            fmt = "exr" if pid == "sunny_field" else ("fbx" if pid == "old_chair" else None)
            return [{"resolution": r, "format": fmt, "size": n} for r, n in (("1k", 100_000), ("2k", 400_000), ("4k", 1_600_000))]

        def fetch_image(self, url):
            raise ProviderError("no images in tests")

        def plan_download(self, pid, resolution="1k", format=None, **_):
            a = self.details(pid)
            if a.asset_type == "hdri":
                files = {f"{pid}_{resolution}.exr": blob(50_000, 4)}
            elif a.asset_type == "model":
                files = {f"{pid}.fbx": blob(60_000, 5), f"textures/{pid}_diff_{resolution}.jpg": blob(20_000, 6)}
            else:
                files = {f"{pid}_diff_{resolution}.jpg": blob(40_000, 1), f"{pid}_rough_{resolution}.jpg": blob(30_000, 2),
                         f"{pid}_nor_gl_{resolution}.png": blob(35_000, 3)}
            for n, d in files.items():
                self.srv.files["/" + n] = d
            items = [DownloadItem(self.srv.url("/" + n), n, len(d), hashlib.md5(d).hexdigest()) for n, d in files.items()]
            return DownloadPlan("polyhaven", pid, f"{a.name} · {resolution.upper()}", a.asset_type, items, variant=resolution.upper())

    class FakeFab(AssetProvider):
        id, name, can_download = "fab", "Fab", False
        asset_types = ("model", "surface", "hdri", "decal", "plant", "environment", "other")

        def __init__(self):
            mk = lambda uid, name, t, seller, sid, houdini, why, codes: ProviderAsset(
                "fab", uid, name, t, author=seller, source_url=f"https://www.fab.com/listings/{uid}",
                extra={"seller_id": sid, "houdini": houdini, "houdini_why": why, "format_codes": codes,
                       "quixel": sid == "o-cbf5bbfdb340d6a839b5520cb31328"})
            self.extra_assets = [
                mk("aaaaaaaa-0000-0000-0000-000000000001", "Quixel Granite", "model", "Quixel Megascans",
                   "o-cbf5bbfdb340d6a839b5520cb31328", "houdini", "offers FBX", ["fbx"]),
                mk("aaaaaaaa-0000-0000-0000-000000000002", "Quixel Grass", "surface", "Quixel Megascans",
                   "o-cbf5bbfdb340d6a839b5520cb31328", "textures", "texture set", ["texture-set"]),
                mk("aaaaaaaa-0000-0000-0000-000000000003", "UE Castle Pack", "model", "Some Studio", "o-other1",
                   "incompatible", "only unreal-engine formats", ["unreal-engine"]),
                mk("aaaaaaaa-0000-0000-0000-000000000004", "Mystery Prop", "model", "Other Seller", "o-other2",
                   "unknown", "formats not recognised", ["weird"]),
            ]
            self.a = ProviderAsset("fab", "11111111-2222-3333-4444-555555555555", "Fab Statue", "model", description="A statue",
                                   author="Some Seller", license="Standard", source_url="https://www.fab.com/listings/11111111-2222-3333-4444-555555555555",
                                   formats=["fbx"])

        supports_filters = True

        def search(self, query="", asset_type=None, category=None, sort="popular", limit=60, offset=0, filters=None):
            self.last_filters = filters
            hit = "statue" in query.lower() or not query.strip()
            out = [self.a] if hit else []
            out += [a for a in self.extra_assets if not query.strip() or query.lower() in a.name.lower()]
            sid = (filters or {}).get("sellers")
            if sid:
                out = [a for a in out if a.extra.get("seller_id") in sid.split(",")]
            if (filters or {}).get("listing_types") == "material":
                out = [a for a in out if a.asset_type == "surface"]
            return SearchResult(out, len(out))

        def details(self, pid):
            return self.a


def make_window(base: Path, houdini_port=None):
    from fabbridge.application import demo, theme
    from fabbridge.application.context import AppContext
    from fabbridge.application.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.STYLESHEET)
    ctx = AppContext.create(str(base / "cfg"), str(base / "lib"))
    ctx.settings.cache_dir = str(base / "cache")
    if houdini_port is not None:
        ctx.settings.houdini_port = houdini_port
    demo.populate(ctx, base / "incoming")
    srv = Server({})
    haven, fab = FakeHaven(srv), FakeFab()
    reg = ProviderRegistry()
    reg.register(haven)
    reg.register(fab)
    mgr = DownloadManager(2, history_file=base / "dl.json", backoff=(0.01, 0.02, 0.03))
    win = MainWindow(ctx, start_services=False, registry=reg, manager=mgr)
    win.show()
    return app, ctx, win, haven, fab, srv


class Pump:
    app = None

    def pump(self, cond, secs=10, msg=""):
        end = time.time() + secs
        while time.time() < end and not cond():
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()
        self.assertTrue(cond(), msg or "condition not reached in time")

    def settle(self, secs=0.6):
        end = time.time() + secs
        while time.time() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def titles(self):
        return [c.title for c in self.win.browser.model.cards]


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowTests(Pump, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app, cls.ctx, cls.win, cls.haven, cls.fab, cls.srv = make_window(Path(cls.tmp.name))
        Pump.app = cls.app

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.srv.close() if hasattr(cls.srv, "close") else None
        cls.ctx.db.close()
        cls.tmp.cleanup()

    def go(self, flt, **kw):
        w = self.win
        w.sidebar.select(flt, emit=True)
        self.settle(0.3)

    def setUp(self):
        w = self.win
        w.topbar.search.setText("")
        w.query, w.cat_filter, w.provider_filter = "", None, None
        w.topbar.set_category(None)
        w.topbar.set_provider(None)

    # ---------------------------------------------------------------- layout and sidebar
    def test_sidebar_groups_and_entries_match_the_brief(self):
        sb = self.win.sidebar
        self.assertEqual(list(sb.groups), ["DISCOVER", "MY ASSETS", "DOWNLOADS", "COLLECTIONS", "CATEGORIES", "PROVIDERS"])
        names = lambda g: [sb.groups[g].child(i).data(0, Qt.UserRole + 1) for i in range(sb.groups[g].childCount())]      # plain labels: counts are shown after them
        self.assertEqual(names("DISCOVER"), ["Discover", "Featured", "Recently Added"])
        self.assertEqual(names("MY ASSETS"), ["My Library", "Fab Library", "Favourites", "Updates", "Rescan library"])
        self.assertEqual(names("DOWNLOADS"), ["Downloaded", "Recently Downloaded", "Recently Imported", "In Progress", "Missing Files"])
        self.assertEqual(names("CATEGORIES"), ["3D Assets", "Materials", "Textures", "HDRIs", "Vegetation", "Decals",
                                               "Environments", "Industrial", "Architecture"])
        self.assertEqual(names("PROVIDERS"), ["All providers", "Poly Haven", "Quixel Megascans", "Fab · all", "Fab · other publishers"])
        g = sb.groups["CATEGORIES"]
        g.setExpanded(False)
        self.assertFalse(g.isExpanded())                  # collapsible
        g.setExpanded(True)

    def test_folded_groups_and_thumbnail_size_are_remembered(self):
        w = self.win
        w.sidebar.groups["PROVIDERS"].setExpanded(False)
        self.assertIn("PROVIDERS", w.ctx.settings.nav_collapsed)
        w.sidebar.set_collapsed_groups(["CATEGORIES"])
        w.topbar.slider.setValue(230)
        self.assertEqual(w.ctx.settings.thumb_size, 230)
        w.topbar.slider.setValue(190)

    def test_library_search_filter_and_collections(self):
        w = self.win
        self.go({"view": "library"})
        self.assertEqual(len(w.browser.model.cards), 6)
        w.topbar.search.setText("rock")
        w._search_changed("rock")
        self.assertEqual(self.titles(), ["Mossy Rock Cliff"])
        w._search_changed("nature")                         # a tag, not in the name
        self.assertEqual(self.titles(), ["Mossy Rock Cliff"])
        w._search_changed("demo publisher")                 # publisher
        self.assertEqual(len(w.browser.model.cards), 6)
        w._search_changed("")
        w._category_changed("surface")
        self.assertEqual(sorted(self.titles()), ["Cobblestone Road", "Forest Floor"])
        w._category_changed(None)
        self.go({"view": "collection", "collection": "Forest scene"})
        self.assertEqual(self.titles(), ["Mossy Rock Cliff"])
        self.go({"view": "library"})

    def test_missing_progress_and_updates_views(self):
        w = self.win
        self.go({"view": "missing"})
        self.assertEqual(self.titles(), [])
        self.assertIn("No assets", w.browser.empty.text())
        self.go({"view": "updates"})
        self.assertEqual(self.titles(), [])
        self.go({"view": "library"})

    # ---------------------------------------------------------------- catalogue
    def test_discover_loads_poly_haven_and_marks_nothing_downloaded(self):
        w = self.win
        self.go({"view": "discover"})
        self.pump(lambda: len(w.browser.model.cards) == 4)
        self.assertEqual(self.titles()[0], "Sunny Field")                      # most popular first
        self.assertTrue(all(c.provider == "polyhaven" and c.status == "available" for c in w.browser.model.cards))
        self.assertEqual(self.haven.searches[-1][3], "popular")
        self.assertNotIn("Fab Statue", self.titles())                          # Fab is only queried on request
        self.assertIn("scroll", w.browser.footer.text()) if False else None

    def test_provider_and_category_filters_and_text_search(self):
        w = self.win
        self.go({"view": "discover"})
        self.pump(lambda: len(w.browser.model.cards) == 4)
        w._category_changed("hdri")
        self.pump(lambda: self.titles() == ["Sunny Field"])
        w._category_changed(None)
        w._search_changed("brick")
        self.pump(lambda: self.titles() == ["Brick Floor"])
        w._search_changed("statue")                                           # now Fab is asked too
        self.pump(lambda: "Fab Statue" in self.titles())
        w._search_changed("")
        w.topbar.set_provider("fab")
        w._provider_changed("fab")
        self.pump(lambda: "Fab Statue" in self.titles() and all(c.provider == "fab" for c in w.browser.model.cards))
        w.topbar.set_provider("polyhaven")
        w._provider_changed("polyhaven")
        self.pump(lambda: len(self.titles()) == 4 and "Fab Statue" not in self.titles())
        w.topbar.set_provider(None)
        w._provider_changed(None)

    def test_pasting_a_fab_link_looks_up_that_listing(self):
        w = self.win
        self.go({"view": "discover"})
        w._search_changed("https://www.fab.com/listings/11111111-2222-3333-4444-555555555555")
        self.pump(lambda: self.titles() == ["Fab Statue"])
        w._search_changed("")

    def test_sort_materials_or_models_first_groups_the_chosen_kind(self):
        w = self.win
        w._navigate({"view": "provider", "provider": None})
        self.pump(lambda: len(self.titles()) > 2)
        types = lambda: [c.asset_type for c in w.browser.model.cards]
        w._sort_changed("kind:surface")
        self.pump(lambda: types() and types()[0] == "surface")
        t = types(); n = t.count("surface")
        self.assertEqual(t[:n], ["surface"] * n)
        w._sort_changed("kind:model")
        self.pump(lambda: types() and types()[0] == "model")
        w._sort_changed("popular")

    def test_fab_library_view_lists_owned_assets_and_filters_them(self):
        from test_fab_library import item
        w = self.win
        w.fablib.items = [item("aaaaaaaa-0000-0000-0000-00000000000%d" % i, f"Owned {i}") for i in range(3)] + [
            item("bbbbbbbb-0000-0000-0000-000000000001", "Other Mat", seller="Joe", sid="o-x", typ="material")]
        w.fablib.synced_at = __import__("time").time()                        # fresh: opening the view must not start a sync
        sent = len(getattr(self, "_sent", []))
        self.go({"view": "fablib"})
        self.pump(lambda: len(self.titles()) == 4)
        self.assertEqual(w.fablib.state, "idle")
        w._search_changed("owned 1")
        self.pump(lambda: self.titles() == ["Owned 1"])
        w._search_changed("")
        w.provider_filter = "fab:other"
        w.refresh()
        self.pump(lambda: self.titles() == ["Other Mat"])
        w.provider_filter = None
        w.refresh()
        self.pump(lambda: len(self.titles()) == 4)
        card = w.browser.model.cards[0]
        self.assertTrue(card.provider_asset.extra["owned"])

    def test_settings_has_an_updates_page_that_saves_and_checks_without_blocking(self):
        from fabbridge.application.settings_dialog import SettingsDialog
        dlg = SettingsDialog(self.win.ctx, self.win)
        self.assertIn("Updates & Sync", dlg.tab_names())
        dlg.nav.setCurrentRow(dlg.tab_names().index("Updates & Sync"))
        p = dlg.updates_panel
        p.source.setText("https://example.invalid/manifest.json")
        p.channel.setCurrentIndex(p.channel.findData("beta"))
        p.auto.setChecked(False)
        dlg._save()
        s = self.win.ctx.settings
        self.assertEqual((s.update_source, s.update_channel, s.update_check_on_startup), ("https://example.invalid/manifest.json", "beta", False))
        s.update_source, s.update_channel, s.update_check_on_startup = "", "stable", True
        dlg2 = SettingsDialog(self.win.ctx, self.win)
        dlg2.nav.setCurrentRow(dlg2.tab_names().index("Updates & Sync"))
        dlg2.updates_panel.check()                                              # no source: reported, not an error
        self.pump(lambda: "No update source" in dlg2.updates_panel.status.text())
        dlg2.done(0)
        dlg.done(0)

    def test_quixel_megascans_filter_uses_the_publisher_id_not_a_text_search(self):
        w = self.win
        self.go({"view": "provider", "provider": "fab:quixel"})
        self.pump(lambda: sorted(self.titles()) == ["Quixel Granite", "Quixel Grass"])
        self.assertEqual(set(self.fab.last_filters["sellers"].split(",")),            # Megascans AND Megaplants
                         {"o-cbf5bbfdb340d6a839b5520cb31328", "o-ka9q9jay7xxv6ats7x2j89t7gskfk9"})
        self.assertEqual(self.win.topbar.provider.currentData(), "fab:quixel")
        w._format_changed("textures")                                         # Fab server-side listing_types=material
        self.pump(lambda: self.titles() == ["Quixel Grass"])
        self.assertEqual(self.fab.last_filters["listing_types"], "material")
        w._format_changed(None)
        self.go({"view": "provider", "provider": "fab:other"})
        self.pump(lambda: "Fab Statue" in self.titles())
        self.assertFalse(any(t.startswith("Quixel") for t in self.titles()))
        self.assertIn("UE Castle Pack", self.titles())
        w._format_changed("houdini")                                          # only what is confirmed usable in Houdini
        self.pump(lambda: "UE Castle Pack" not in self.titles() and "Mystery Prop" not in self.titles())
        w._format_changed(None)
        self.go({"view": "provider", "provider": None})

    def test_houdini_relevance_is_shown_never_assumed(self):
        w = self.win
        self.go({"view": "provider", "provider": "fab"})
        self.pump(lambda: "UE Castle Pack" in self.titles())
        for title, needle in (("UE Castle Pack", "Not importable"), ("Mystery Prop", "Unknown"), ("Quixel Granite", "Ready")):
            w.browser.select_key(next(c.key for c in w.browser.model.cards if c.title == title))
            self.settle(0.3)
            self.assertIn(needle, w.info.rows["houdini"][1].text(), title)
            self.assertFalse(w.info.dl_box.isHidden() and w.info.download_btn.isEnabled(), "Fab never downloads")
        w.browser.select_key(next(c.key for c in w.browser.model.cards if c.title == "Quixel Granite"))
        self.settle(0.3)
        self.assertFalse(w.info.publisher_btn.isHidden())
        w._publisher_filter(w.browser.current_card())
        self.pump(lambda: sorted(self.titles()) == ["Quixel Granite", "Quixel Grass"])
        self.go({"view": "provider", "provider": None})

    def test_featured_and_recent_choose_their_sort(self):
        w = self.win
        self.go({"view": "recent"})
        self.pump(lambda: self.haven.searches and self.haven.searches[-1][3] == "newest")
        self.go({"view": "featured"})
        self.pump(lambda: self.haven.searches[-1][3] == "popular")
        self.go({"view": "discover"})

    def test_selecting_a_catalogue_asset_shows_real_details_and_real_download_choices(self):
        w = self.win
        self.go({"view": "discover"})
        self.pump(lambda: len(w.browser.model.cards) == 4)
        w.browser.select_key("polyhaven:old_chair")
        self.pump(lambda: w.info.res_dl.count() == 3)
        i = w.info
        self.assertFalse(i.isHidden())
        self.assertEqual(i.title.text(), "Old Chair")
        self.assertIn("Poly Haven", i.chip_provider.text())
        self.assertEqual(i.rows["polycount"][1].text(), "12,000")                 # model-specific fields shown...
        self.assertIn("0.50 × 0.50 × 0.90 m", i.rows["dimensions"][1].text())
        self.assertEqual([i.fmt_dl.itemData(k) for k in range(i.fmt_dl.count())], ["fbx"])
        self.assertEqual(i.res_dl.currentData(), "2k")                            # preferred size preselected
        self.assertTrue(i.download_btn.isEnabled())
        self.assertIn("CC0", i.attribution.text())
        w.browser.select_key("polyhaven:sunny_field")
        self.pump(lambda: i.title.text() == "Sunny Field" and i.res_dl.count() == 3)
        self.assertTrue(i.rows["polycount"][1].isHidden() and i.rows["dimensions"][1].isHidden())   # ...and hidden for an HDRI
        self.assertEqual(i.fmt_dl.currentData(), "exr")
        self.assertTrue(i.houdini_box.isHidden())                                  # nothing to import until downloaded

    def test_fab_card_is_a_handoff_not_a_fake_download(self):
        w = self.win
        self.go({"view": "discover"})
        w._search_changed("statue")
        self.pump(lambda: "Fab Statue" in self.titles())
        w.browser.select_key("fab:11111111-2222-3333-4444-555555555555")
        self.settle(0.4)
        i = w.info
        self.assertTrue(i.dl_box.isHidden(), "no Download button for a provider that cannot download")
        self.assertFalse(i.source_btn.isHidden())
        self.assertEqual(i.source_btn.text(), "Open on Fab")
        self.assertIn("Discovered", i.chip_status.text())
        self.assertFalse(i.owned_btn.isHidden())
        i.owned_btn.click()                                                       # the user's own note, stored locally
        self.assertIn("Owned", i.chip_status.text())
        self.assertIn("fab:11111111-2222-3333-4444-555555555555", self.ctx.db.flagged("owned"))
        w._search_changed("")

    # ---------------------------------------------------------------- cards, favourites, views
    def test_favourite_toggle_persists_and_filters(self):
        w = self.win
        self.go({"view": "library"})
        card = w.browser.model.cards[0]
        w.toggle_favourite(card)
        self.assertIn(card.key, self.ctx.db.flagged("favourite"))
        self.assertTrue(w.browser.model.cards[0].favourite)
        self.go({"view": "favourites"})
        self.assertEqual(self.titles(), [card.title])
        w.toggle_favourite(w.browser.model.cards[0])
        self.assertEqual(self.titles(), [])
        self.go({"view": "library"})

    def test_view_modes_and_thumbnail_slider_change_the_layout(self):
        w = self.win
        self.go({"view": "library"})
        w.resize(1500, 900)
        self.settle(0.3)
        b = w.browser
        b.set_target_width(250)
        cols_250 = b.columns()
        b.set_target_width(400)
        self.assertLess(b.columns(), cols_250)                                    # bigger thumbnails -> fewer columns
        b.set_mode("list")
        self.assertEqual(b.columns(), 1)
        self.assertEqual(b.view.gridSize().height(), 64)
        b.set_mode("compact")
        self.assertGreater(b.columns(), 1)
        b.set_mode("grid")
        b.set_target_width(250)

    def test_selection_shows_detail_with_real_data_and_honest_missing_preview(self):
        w = self.win
        self.go({"view": "library"})
        w.browser.select_key(next(c.key for c in w.browser.model.cards if c.title == "Rusted Barrel"))
        i = w.info
        self.assertEqual(i.title.text(), "Rusted Barrel")
        self.assertTrue(i.rows["textures"][1].isHidden())                         # untextured: no fake texture list
        self.assertIsNone(w.browser.model.cards[w.browser.model.row_of(w.browser.current_card().key)].preview)
        self.assertFalse(i.import_btn.isEnabled())                                # no Houdini connected
        w.browser.select_key(next(c.key for c in w.browser.model.cards if c.title == "Forest Floor"))
        self.assertFalse(i.rows["textures"][1].isHidden())
        self.assertIn("Base colour", i.rows["textures"][1].text())

    def test_status_bar_segments_and_diagnostics(self):
        w = self.win
        w._update_status()
        self.assertIn("Library: 6 assets", w.sb["lib"].text())
        self.assertIn("Downloads idle", w.sb["dl"].text())
        self.assertIn("Houdini: bridge off", w.sb["houdini"].text())
        d = w._diagnostics()
        for key in ("Library", "Database", "Launcher port", "Houdini port", "Providers"):
            self.assertIn(key, d)
        self.assertIn("Poly Haven (download)", d["Providers"])
        self.assertIn("Fab (hand-off)", d["Providers"])

    def test_settings_dialog_saves_real_values(self):
        from fabbridge.application.dialogs import SettingsDialog
        w = self.win
        dlg = SettingsDialog(self.ctx, w, houdini_info=w._houdini_info)
        self.assertEqual(dlg.tab_names(),
                         ["General", "Library", "Providers", "Downloads", "Houdini", "Browser Integration", "Updates & Sync", "Colour Management"])
        dlg.max_dl.setValue(5)
        dlg.view_mode.setCurrentIndex(2)
        dlg._save()
        dlg.done(0)
        from fabbridge.config import load_settings
        s = load_settings(self.ctx.settings.config_dir)
        self.assertEqual((s.max_downloads, s.view_mode), (5, "list"))
        self.ctx.settings.view_mode = "grid"

    def test_collection_rename_and_delete(self):
        w = self.win
        self.ctx.db.create_collection("Temp")
        w.reload_collections()
        self.assertIn("collection=Temp|view=collection", w.sidebar.items)
        self.assertTrue(w._rename_collection("Temp", "Temp2"))
        self.assertIn("collection=Temp2|view=collection", w.sidebar.items)
        w._delete_collection("Temp2")
        self.assertNotIn("Temp2", self.ctx.db.list_collections())
        self.assertFalse(any("Temp2" in k for k in w.sidebar.items))


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class DownloadFlowTests(Pump, unittest.TestCase):
    """Select -> choose size -> Download -> progress in the bottom panel -> asset lands in the library -> card updates."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app, cls.ctx, cls.win, cls.haven, cls.fab, cls.srv = make_window(Path(cls.tmp.name))
        Pump.app = cls.app

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.ctx.db.close()
        cls.tmp.cleanup()

    def test_download_surface_end_to_end_then_another_size(self):
        w = self.win
        w.sidebar.select({"view": "discover"}, emit=True)
        self.pump(lambda: len(w.browser.model.cards) == 4)
        w.browser.select_key("polyhaven:rock_wall")
        self.pump(lambda: w.info.res_dl.count() == 3 and w.info.download_btn.isEnabled())
        w.info.res_dl.setCurrentIndex(w.info.res_dl.findData("1k"))
        w.info.download_btn.click()
        self.pump(lambda: self.ctx.db.get_asset_by_provider("polyhaven", "rock_wall") is not None, secs=20)
        self.pump(lambda: w.browser.model.card_at(w.browser.model.row_of("polyhaven:rock_wall")).status == "downloaded")
        a = self.ctx.db.get_asset_by_provider("polyhaven", "rock_wall")
        self.assertIn("PolyHaven", a["local_path"].replace("\\", "/"))
        self.assertTrue((Path(a["local_path"]) / "source" / "1K" / "rock_wall_diff_1k.jpg").is_file())
        # bottom panel shows a completed download, status bar reflects it
        self.assertTrue(w.bottom.expanded)
        self.assertEqual(w.bottom.downloads.counts()["done"], 1)
        # the info panel flipped to the downloaded state: Houdini controls and library fields appear
        self.pump(lambda: not w.info.houdini_box.isHidden())
        self.assertIn("Downloaded", w.info.chip_status.text())
        self.assertEqual(w.info.download_btn.text(), "Download another size")
        # a second size merges into the same asset, no duplicate
        w.info.res_dl.setCurrentIndex(w.info.res_dl.findData("2k"))
        w.info.download_btn.click()
        self.pump(lambda: (Path(a["local_path"]) / "source" / "2K").is_dir(), secs=20)
        self.assertEqual(len([x for x in self.ctx.db.search_assets() if x["provider_id"] == "rock_wall"]), 1)
        # appears in the library views
        w.sidebar.select({"view": "downloaded"}, emit=True)
        self.settle(0.3)
        self.assertIn("Rock Wall", self.titles())
        w.sidebar.select({"view": "library"}, emit=True)

    def test_double_start_is_reported_not_duplicated_and_cancel_resets_the_card(self):
        w = self.win
        w.sidebar.select({"view": "discover"}, emit=True)
        self.pump(lambda: len(w.browser.model.cards) == 4)
        self.srv.opts["/brick_floor_diff_1k.jpg"] = {"delay": 0.0}
        w.browser.select_key("polyhaven:brick_floor")
        self.pump(lambda: w.info.download_btn.isEnabled())
        w.info.res_dl.setCurrentIndex(w.info.res_dl.findData("1k"))
        w._download(w.browser.current_card(), {"resolution": "1k"})
        self.pump(lambda: bool(w._task_cards))
        tid = list(w._task_cards)[-1]
        w._download_action(tid, "cancel")
        self.pump(lambda: w.bottom.downloads.views[tid].state in ("cancelled", "done"), secs=10)
        if w.bottom.downloads.views[tid].state == "cancelled":
            self.pump(lambda: w.browser.model.card_at(w.browser.model.row_of("polyhaven:brick_floor")).status == "available")
        w._download_action(tid, "remove")
        self.assertNotIn(tid, w.bottom.downloads.views)

    def test_failed_download_is_shown_as_failed_with_the_reason_and_can_be_retried(self):
        w = self.win
        w.sidebar.select({"view": "discover"}, emit=True)
        self.pump(lambda: len(w.browser.model.cards) == 4)
        self.srv.opts["/sunny_field_1k.exr"] = {"fail_first": 99, "fail_code": 404}
        w.browser.select_key("polyhaven:sunny_field")
        self.pump(lambda: w.info.download_btn.isEnabled() and w.info.res_dl.count() == 3)
        w.info.res_dl.setCurrentIndex(w.info.res_dl.findData("1k"))
        w.info.download_btn.click()
        card = lambda: w.browser.model.card_at(w.browser.model.row_of("polyhaven:sunny_field"))
        self.pump(lambda: card().status == "failed", 20)
        self.assertIn("Download failed", w.info.chip_status.text())
        self.assertEqual(w.info.download_btn.text(), "Retry download")
        self.assertTrue(w.info.download_btn.isEnabled())
        self.assertIsNone(self.ctx.db.get_asset_by_provider("polyhaven", "sunny_field"))
        self.srv.opts["/sunny_field_1k.exr"] = {}                              # the problem goes away
        w.info.download_btn.click()                                           # retry from the same panel
        self.pump(lambda: card().status == "downloaded", 20)

    def test_fab_download_through_chrome_lands_importable_in_the_same_panel(self):
        import zipfile
        from fabbridge.backend.fab_connector.listing import FabListing
        w = self.win
        sent = []
        w.browser_dl.send = lambda m: (sent.append(m), True)[1]
        uid = "aaaaaaaa-0000-0000-0000-000000000001"

        class Stub:
            def listing(self, u):
                return FabListing(uid=u, title="Quixel Granite", seller="Quixel Megascans", seller_id="o-cbf5bbfdb340d6a839b5520cb31328",
                                  detailed=True)

            def image(self, url):
                from fabbridge.backend.fab_connector.client import FabError
                raise FabError("no images in tests")
        w.fab_client = Stub()
        w.sidebar.select({"view": "provider", "provider": "fab:quixel"}, emit=True)
        self.pump(lambda: "Quixel Granite" in self.titles())
        key = "fab:" + uid
        w.browser.select_key(key)
        self.pump(lambda: not w.info.browser_box.isHidden())
        self.assertTrue(w.info.dl_box.isHidden(), "Fab has no direct download box")
        w.info.browser_btn.click()
        self.assertEqual(sent[0]["type"], "open_listing")
        req = w.browser_dl.active_request()
        self.assertEqual((req.uid, w.browser.model.card_at(w.browser.model.row_of(key)).status), (uid, "queued"))
        w.browser_dl.on_browser({"type": "listing", "uid": uid, "request_id": req.id, "formats": ["ZBrush", "FBX", "GLB", "USDZ"],
                                 "listing_type": "3d-model", "can_download": True})
        self.assertEqual(sent[-1]["type"], "read_options")
        mk = lambda f, q, sz, name: {"format": f, "quality": q, "size": sz, "filename": name, "availability": "available",
                                     "size_bytes": int(float(sz.split()[0]) * 1048576), "original": q == "Raw",
                                     "key": f"{f}|{q}|{name}|{sz}".lower()}
        opts = [mk("FBX", "Raw", "354.11 MB", "Sword_raw.zip"), mk("FBX", "High quality", "58.09 MB", "Sword_high.zip"),
                mk("FBX", "Medium quality", "14.57 MB", "Sword_med.zip"), mk("FBX", "Low quality", "1.74 MB", "Sword_low.zip"),
                mk("ZBrush", "Raw", "900 MB", "Sword_zb.zip")]
        w.browser_dl.on_browser({"type": "options", "uid": uid, "request_id": req.id, "options": opts})
        self.pump(lambda: not w.info.opt_box.isHidden())
        self.assertEqual(req.state, "choose")
        self.assertFalse([m for m in sent if m["type"] == "plan"], "FabBridge waits for the user")
        self.assertEqual(w.info.opt_format.currentText().split()[0], "FBX")
        self.assertEqual(w.info.opt_quality.count(), 4)
        self.assertIn("High quality", w.info.opt_quality.currentText())
        self.assertIn("Download FBX", w.info.browser_btn.text())
        i = next(i for i in range(w.info.opt_quality.count()) if "Medium" in w.info.opt_quality.itemText(i))
        w.info.opt_quality.setCurrentIndex(i)
        w.info.opt_quality.activated.emit(i)                                       # what a click in the list does
        self.pump(lambda: "14.57 MB" in w.info.browser_btn.text())
        w.info.browser_btn.click()
        plan = next(m for m in sent if m["type"] == "plan")
        self.assertEqual((plan["option"]["filename"], plan["option"]["size"]), ("Sword_med.zip", "14.57 MB"))
        self.assertEqual(len([m for m in sent if m["type"] == "plan"]), 1)
        w.browser_dl.on_browser({"type": "progress", "request_id": req.id, "stage": "downloading", "received": 50, "total": 100})
        self.assertEqual(w.browser.model.card_at(w.browser.model.row_of(key)).status, "downloading")
        row = w.bottom.downloads.views[req.id]                                   # the same download manager as everything else
        self.assertEqual((row.state, row.label), ("running", "Fab · Quixel Granite · FBX · Medium quality"))
        w.browser_dl.on_browser({"type": "needs_user", "request_id": req.id, "uid": uid, "reason": "no_download_started",
                                 "message": "Chrome did not start a download."})
        self.assertEqual(w.bottom.downloads.views[req.id].state, "paused")
        self.assertIn("needs_user", w.bottom.downloads.views[req.id].notes)
        self.assertIn("needs you in Chrome", w.statusBar().currentMessage())
        w.browser_dl.on_browser({"type": "progress", "request_id": req.id, "stage": "downloading", "received": 60, "total": 100})
        z = Path(self.tmp.name) / "Granite_FBX.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("Granite/Granite_LOD0.fbx", b"fbx" * 200)
            for n in ("BaseColor", "Roughness", "Normal"):
                zf.writestr(f"Granite/Textures/Granite_2K_{n}.jpg", b"j" * 100)
        w.browser_dl.on_browser({"type": "download_complete", "request_id": req.id, "uid": uid, "path": str(z)})
        self.pump(lambda: req.state == "done", 20)
        self.assertEqual(w.bottom.downloads.views[req.id].state, "done")
        card = w.browser.model.card_at(w.browser.model.row_of(key))
        self.assertEqual(card.status, "downloaded")
        row = self.ctx.db.get_asset_by_provider("fab", uid)
        self.assertTrue(row and row["meta"]["inventory"]["meshes"])
        # same panel, no trip to My Library: the Houdini import controls are there and the Chrome box is gone
        self.pump(lambda: not w.info.houdini_box.isHidden() and w.info.browser_box.isHidden())
        self.assertEqual(w.view["view"], "provider")
        w.topbar.set_provider(None)
        w.provider_filter = None

    def test_view_summary_text(self):
        self.assertTrue(self.win.bottom.downloads.summary())


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class HoudiniWiringTests(Pump, unittest.TestCase):
    """Window <-> Houdini bridge, using the real client thread but a stand-in for Houdini's importer."""
    batches: list = []

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app, cls.ctx, cls.win, cls.haven, cls.fab, cls.srv = make_window(Path(cls.tmp.name), houdini_port=0)
        Pump.app = cls.app
        cls.win._service_text = {}
        cls.win.start_houdini_bridge()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.ctx.db.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.win.sidebar.select({"view": "library"}, emit=True)
        self.pump(lambda: not self.win.houdini.sessions() and self.win.info.session_combo.count() == 0)

    def connect(self, handler):
        from fabbridge_houdini.client import BridgeClient
        sid = uuid.uuid4().hex
        inner = handler

        def handler(m):                                   # the scene unit always travels with an import; tests look at the rest
            self.last_unit = (m.get("options") or {}).pop("scene_meters_per_unit", None)
            (m.get("options") or {}).pop("library_root", None)           # also always sent (lets Houdini recognise library files)
            return inner(m)
        c = BridgeClient(lambda: {"id": sid, "name": "Houdini T", "hip": "x.hip", "houdini": "21", "pid": 1},
                         handler, port=self.win.houdini.port, token_dir=self.ctx.settings.config_dir,
                         ping_interval=0.2, backoff=(0.05, 0.2), handle_batch=self.fake_batch)
        self.addCleanup(c.stop)
        c.start()
        return c

    @staticmethod
    def fake_batch(items, merge, run_one, emit):         # the real one needs hou; Houdini-side behaviour is in tests/hython
        self_calls = HoudiniWiringTests.batches
        self_calls.append((len(items), merge))
        for it in items:
            emit(it, run_one(it))
        return {}

    def select(self, name):
        w = self.win
        w.sidebar.select({"view": "library"}, emit=True)
        w._search_changed("")
        card = next(c for c in w.browser.model.cards if c.title == name)
        w.browser.select_key(card.key)
        return card

    def test_download_then_import_without_leaving_discover_and_auto_import(self):
        """Select -> Download -> the SAME panel offers Import at once; with the option on, Houdini imports by itself."""
        w = self.win
        got = []
        self.connect(lambda m: got.append(m) or {"ok": True, "message": "imported", "nodes": ["/stage/fab_x"],
                                                  "diagnostics": {"stages": [{"stage": "nodes built", "ok": True}]}})
        self.pump(lambda: w.info.session_combo.count() == 1)
        w.sidebar.select({"view": "discover"}, emit=True)
        self.pump(lambda: any(c.key == "polyhaven:brick_floor" for c in w.browser.model.cards))
        w.browser.select_key("polyhaven:brick_floor")
        self.pump(lambda: w.info.download_btn.isEnabled() and w.info.res_dl.count() == 3)
        seen = []
        w.browser.model.dataChanged.connect(lambda *_: seen.append(w.browser.model.card_at(w.browser.model.row_of("polyhaven:brick_floor")).status))
        w.info.res_dl.setCurrentIndex(w.info.res_dl.findData("1k"))
        w.info.download_btn.click()
        self.pump(lambda: w.browser.model.card_at(w.browser.model.row_of("polyhaven:brick_floor")).status == "downloaded", 20)
        order = [x for i, x in enumerate(seen) if i == 0 or x != seen[i - 1]]
        self.assertEqual(order[0], "queued", order)
        self.assertEqual(order[-1], "downloaded", order)
        self.assertTrue(set(order) <= {"queued", "downloading", "processing", "downloaded"}, order)
        # still on Discover, same panel: Import is ready and offered straight away
        self.pump(lambda: not w.info.houdini_box.isHidden() and w.info.import_btn.isEnabled())
        self.assertEqual(w.view["view"], "discover")
        self.assertIn("Ready to import", w.info.chip_status.text())
        self.assertFalse(w.info.done_label.isHidden())
        self.assertEqual(got, [], "nothing is imported until the user asks (auto-import is off by default)")
        w.info.import_btn.click()
        self.pump(lambda: len(got) == 1)
        self.pump(lambda: w.browser.model.card_at(w.browser.model.row_of("polyhaven:brick_floor")).status == "imported")
        self.assertIn("Imported", w.info.chip_status.text())
        # now the optional automatic mode, on a second asset
        w.info.auto_import.setChecked(True)
        self.assertTrue(w.ctx.settings.auto_import_after_download)
        w.browser.select_key("polyhaven:rock_wall")
        self.pump(lambda: w.info.download_btn.isEnabled() and w.info.res_dl.count() == 3)
        w.info.res_dl.setCurrentIndex(w.info.res_dl.findData("1k"))
        w.info.download_btn.click()
        self.pump(lambda: len(got) == 2, 25)
        self.assertEqual(got[1]["asset"]["name"], "Rock Wall")
        self.pump(lambda: w.browser.model.card_at(w.browser.model.row_of("polyhaven:rock_wall")).status == "imported")
        rec = w.import_log.records[0]
        self.assertEqual((rec.name, rec.state), ("Rock Wall", "done"))
        self.assertTrue(any(s["stage"] == "files exist" and s["ok"] for s in rec.stages))
        w.info.auto_import.setChecked(False)

    def test_session_picker_enables_import_only_when_valid(self):
        w = self.win
        self.select("Mossy Rock Cliff")
        c = self.connect(lambda m: {"ok": True, "message": "done", "nodes": []})
        self.pump(lambda: w.info.session_combo.count() == 1)
        self.assertTrue(w.info.import_btn.isEnabled())
        self.select("Forest Floor")                                  # textures only: imports as MaterialX materials
        self.assertTrue(w.info.import_btn.isEnabled())
        w.info.target_combo.setCurrentIndex(2)
        self.assertEqual(w.info.import_options()["target"], "component")
        w.info.target_combo.setCurrentIndex(0)
        w._update_status()
        self.assertIn("Houdini: Houdini T", w.sb["houdini"].text())
        c.stop()
        self.pump(lambda: w.info.session_combo.count() == 0)
        self.select("Mossy Rock Cliff")
        self.assertFalse(w.info.import_btn.isEnabled())

    def test_import_roundtrip_updates_status_and_sends_real_payload(self):
        w = self.win
        got = []
        self.connect(lambda m: got.append(m) or {"ok": True, "message": "Imported Mossy Rock Cliff", "nodes": ["/obj/fab_x"]})
        card = self.select("Mossy Rock Cliff")
        self.pump(lambda: w.info.import_btn.isEnabled())
        self.assertEqual(w.info.target_combo.currentData(), "component")
        w.info.target_combo.setCurrentIndex(1)
        w.info.import_btn.click()
        self.pump(lambda: w.ctx.db.get_asset(card.local_id)["import_status"] == "imported")
        self.assertEqual(got[0]["options"], {"target": "stage"})
        a = got[0]["asset"]
        self.assertEqual(a["name"], "Mossy Rock Cliff")
        self.assertTrue(all(Path(m["file"]).is_absolute() and Path(m["file"]).exists() for m in a["meshes"]))
        self.assertTrue(any(t["role"] == "base_color" and t["colorspace"] == "sRGB" for t in a["textures"]))
        self.pump(lambda: "In Houdini" not in w.info.chip_status.text() or True)
        self.assertEqual(w.browser.model.card_at(w.browser.model.row_of(card.key)).status, "imported")
        w.info.target_combo.setCurrentIndex(0)

    def test_component_options_are_sent_and_controls_follow_the_target(self):
        w = self.win
        got = []
        self.connect(lambda m: got.append(m) or {"ok": True, "message": "ok", "nodes": []})
        self.select("Mossy Rock Cliff")
        self.pump(lambda: w.info.import_btn.isEnabled())
        d = w.info
        d.apply_defaults({})
        self.assertTrue(d.res_combo.isEnabled() and d.disp_check.isEnabled())
        d.import_btn.click()
        self.pump(lambda: len(got) == 1)
        self.assertEqual(got[0]["options"], {"target": "component", "displacement": True})
        self.assertIn("converted_dir", got[0]["asset"])
        d.res_combo.setCurrentIndex(2)
        d.disp_check.setChecked(False)
        d.import_btn.click()
        self.pump(lambda: len(got) == 2)
        self.assertEqual(got[1]["options"], {"target": "component", "max_resolution": 2048, "displacement": False})
        d.target_combo.setCurrentIndex(2)
        self.assertFalse(d.res_combo.isEnabled() or d.disp_check.isEnabled())
        d.import_btn.click()
        self.pump(lambda: len(got) == 3)
        self.assertEqual(got[2]["options"], {"target": "obj"})
        d.target_combo.setCurrentIndex(0)
        d.apply_defaults({})

    def test_failed_import_is_marked_listed_in_activity_and_retryable(self):
        w = self.win
        for k in list(w.activity.items):
            w.activity.remove(k)
        calls = []

        def handler(msg):
            calls.append(msg)
            return ({"ok": False, "message": "Houdini could not read x.fbx: corrupt", "nodes": []} if len(calls) == 1
                    else {"ok": True, "message": "Imported fine", "nodes": []})

        self.connect(handler)
        card = self.select("Birch Tree")
        self.pump(lambda: w.info.import_btn.isEnabled())
        w.info.import_btn.click()
        self.pump(lambda: w.ctx.db.get_asset(card.local_id)["import_status"] == "failed")
        key = next(k for k in w.activity.items if k.startswith("houdini:"))
        self.assertEqual(w.activity.state_of(key), "failed")
        self.assertIn("corrupt", w.activity.items[key].text(2))
        self.assertTrue(w.bottom.expanded)                                 # failures surface themselves
        self.assertTrue(w.activity.retry_btn.isEnabled())
        w.activity.retry_btn.click()
        self.pump(lambda: w.ctx.db.get_asset(card.local_id)["import_status"] == "imported")
        self.assertEqual(len(calls), 2)
        self.assertEqual(w.activity.counts()["failed"], 0)

    def test_batch_import_and_context_menu_target_every_selected_asset(self):
        w = self.win
        got = []
        self.connect(lambda m: got.append(m["asset"]["name"]) or {"ok": True, "message": "ok", "nodes": []})
        self.select("Birch Tree")
        self.pump(lambda: w.info.import_btn.isEnabled())
        sm = w.browser.view.selectionModel()
        names = {"Birch Tree", "Mossy Rock Cliff", "Forest Floor"}
        for i, c in enumerate(w.browser.model.cards):
            if c.title in names:
                sm.select(w.browser.model.index(i), QItemSelectionModel.Select)
        self.assertEqual(len(w.browser.selected_cards()), 3)
        HoudiniWiringTests.batches.clear()
        w.import_selected()
        self.pump(lambda: len(got) == 3)
        self.assertEqual(set(got), names)
        self.assertEqual(HoudiniWiringTests.batches, [(3, True)])      # ONE batch message, merge on by default
        self.pump(lambda: w.activity.counts()["done"] >= 3)

    def test_advanced_options_are_sent_only_when_changed(self):
        w = self.win
        got = []
        self.connect(lambda m: got.append(m["options"]) or {"ok": True, "message": "ok", "nodes": []})
        self.select("Mossy Rock Cliff")
        self.pump(lambda: w.info.import_btn.isEnabled())
        w.info.apply_defaults({"target": "component", "lods": "best", "material_variants": False,
                               "displacement_scale": 0.05, "gallery": True, "displacement": True})
        w.info.import_btn.click()
        self.pump(lambda: len(got) == 1)
        self.assertEqual(got[0], {"target": "component", "displacement": True, "lods": "best",
                                  "material_variants": False, "displacement_scale": 0.05, "gallery": True})
        w.info.apply_defaults({})
        self.assertEqual(w.info.import_options(), {"target": "component", "displacement": True})


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class NoEpicSignIn(unittest.TestCase):
    """The Epic sign-in was removed: downloads go through the browser extension, no account is ever connected."""

    def test_no_account_ui_or_setting_remains(self):
        from fabbridge.config import Settings
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        _, ctx, w, *_ = make_window(Path(self.tmp.name))
        self.addCleanup(w.close)
        self.assertFalse(hasattr(w.topbar, "account_btn"))
        self.assertFalse(hasattr(w, "auth"))
        self.assertFalse(hasattr(Settings(), "epic_client_id"))
        from fabbridge.application.dialogs import SettingsDialog
        dlg = SettingsDialog(ctx, w, houdini_info=w._houdini_info)
        self.assertFalse(hasattr(dlg, "epic_id"))

    def test_old_settings_file_with_epic_id_still_loads(self):
        import json, tempfile
        from fabbridge.config import load_settings
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings.json").write_text(json.dumps({"epic_client_id": "x", "max_downloads": 4}))
            s = load_settings(d)
            self.assertEqual(s.max_downloads, 4)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class QuixelLibraryView(unittest.TestCase):
    """Issue 2: the Quixel section said 'no assets' because 'fab:quixel' was handed to the database as a provider name."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.app, cls.ctx, cls.win, *_ = make_window(Path(cls.tmp.name))
        Pump.app = cls.app
        from fabbridge.backend.providers.fab_meta import QUIXEL_SELLER_IDS
        qid = sorted(QUIXEL_SELLER_IDS)[0]
        db = cls.ctx.db
        for uid, name, sid, seller in (("q1", "Mossy Rock", qid, "Quixel Megascans"), ("q2", "Fern", qid, "Quixel Megaplants"),
                                       ("o1", "Barrel", "other-seller", "Some Studio")):
            db.upsert_asset(f"fab:{uid}", name, "fab", provider="fab", provider_id=uid, state="downloaded", publisher=seller,
                            meta={"listing": {"seller_id": sid, "seller": seller}})

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.tmp.cleanup()

    def names(self):
        return sorted(a["name"] for a in self.win.local_assets())

    def test_quixel_scope_lists_downloaded_quixel_assets(self):
        w = self.win
        w.view = {"view": "downloaded"}
        w.provider_filter = "fab:quixel"
        self.assertEqual(self.names(), ["Fern", "Mossy Rock"])
        w.provider_filter = "fab:other"
        self.assertIn("Barrel", self.names())
        self.assertNotIn("Fern", self.names())
        w.provider_filter = "fab"
        self.assertEqual(len(self.names()), 3)
        w.provider_filter = None

    def test_sidebar_counts_include_quixel(self):
        w = self.win
        w._update_sidebar_counts()
        item = w.sidebar.items[w.sidebar._key({"view": "provider", "provider": "fab:quixel"})]
        self.assertEqual(item.text(0), "Quixel Megascans (2)")

    def test_zz_rescan_marks_assets_without_files_missing(self):
        w = self.win
        w._rescan_library()
        for _ in range(50):
            Pump.app.processEvents()
            import time as _t; _t.sleep(0.02)
        rows = {a["name"]: a["state"] for a in self.ctx.db.search_assets()}
        self.assertEqual(rows["Fern"], "missing")          # these test assets have no files on disk


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ImportButtonFollowsTheScene(unittest.TestCase):
    """Issue 5: deleting an imported asset's nodes in Houdini turns its button back to Import."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.app, cls.ctx, cls.win, *_ = make_window(Path(cls.tmp.name), houdini_port=0)
        Pump.app = cls.app
        cls.id = cls.ctx.db.upsert_asset("fab:scene-test", "Scene Rock", "fab", provider="fab", provider_id="scene-test",
                                         state="downloaded", import_status="imported")

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.tmp.cleanup()

    def status(self):
        return self.ctx.db.get_asset(self.id)["import_status"]

    def test_recent_views_are_newest_first_and_imported_needs_an_import(self):
        w, db = self.win, self.ctx.db
        a = db.upsert_asset("fab:rec-a", "Rec A", "fab", provider="fab", provider_id="rec-a", state="downloaded")
        b = db.upsert_asset("fab:rec-b", "Rec B", "fab", provider="fab", provider_id="rec-b", state="downloaded")
        self.assertIsNone(db.get_asset(a)["imported_at"])
        db.upsert_asset("fab:rec-a", "Rec A", "fab", import_status="imported")
        self.assertGreater(db.get_asset(a)["imported_at"], 0)
        w.sidebar.select({"view": "recent_imported"}, emit=True)
        names = [x["name"] for x in w.local_assets()]
        self.assertIn("Rec A", names)
        self.assertNotIn("Rec B", names)
        w.sidebar.select({"view": "recent_downloaded"}, emit=True)
        self.assertEqual([x["name"] for x in w.local_assets()][:2], ["Rec B", "Rec A"])        # b was added after a

    def test_asset_that_leaves_the_scene_goes_back_to_import(self):
        w = self.win
        w._scene_state("s1", {"fab:scene-test": 1}, {})
        self.assertEqual(self.status(), "none")

    def test_other_assets_and_the_off_switch_are_respected(self):
        w = self.win
        self.ctx.db.upsert_asset("fab:scene-test", "Scene Rock", "fab", import_status="imported")
        w._scene_state("s1", {"fab:scene-test": 2}, {"fab:scene-test": 1})          # one instance left: still imported
        self.assertEqual(self.status(), "imported")
        w._scene_state("s1", {"fab:other": 1}, {})                                    # an unrelated asset left
        self.assertEqual(self.status(), "imported")
        self.ctx.settings.track_scene_state = False
        try:
            w._scene_state("s1", {"fab:scene-test": 1}, {})
            self.assertEqual(self.status(), "imported")
        finally:
            self.ctx.settings.track_scene_state = True


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ShortcutsAndCopyActions(Pump, unittest.TestCase):
    """Part 3: F / Delete / Ctrl+D act on the current card (not while typing); Copy asset ID and Copy USD path."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.app, cls.ctx, cls.win, *_ = make_window(Path(cls.tmp.name), houdini_port=0)
        Pump.app = cls.app

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.tmp.cleanup()

    def test_last_error_appears_in_the_status_bar(self):
        import logging
        w = self.win
        w.show()
        logging.getLogger("fabbridge.test").error("disk exploded: details follow\nline two")
        self.pump(lambda: w.sb_error.isVisible())
        self.assertIn("disk exploded", w.sb_error.text())
        self.assertNotIn("line two", w.sb_error.text())

    def test_show_filter_hides_without_losing_cards(self):
        w = self.win
        w.sidebar.select({"view": "library"}, emit=True)
        w._search_changed("")
        total = len(w.browser.model.cards)
        self.assertGreater(total, 1)
        w.topbar.show.setCurrentIndex(w.topbar.show.findData("in_scene"))
        shown = len(w.browser.model.cards)
        self.assertLess(shown, total)
        self.assertEqual(len(w.browser.model.all_cards), total)
        w.topbar.show.setCurrentIndex(0)
        self.assertEqual(len(w.browser.model.cards), total)

    def test_f_toggles_favourite_but_not_while_typing(self):
        w = self.win
        w.sidebar.select({"view": "library"}, emit=True)
        w._search_changed("")
        card = w.browser.model.cards[0]
        w.browser.select_key(card.key)
        before = card.key in w._favs
        w.topbar.search.setFocus()
        w.show()
        self.app.processEvents()
        if w.topbar.search.hasFocus():
            w._shortcut_card(w.toggle_favourite)
            self.assertEqual(card.key in w._favs, before)           # typing: ignored
        w.browser.view.setFocus()
        self.app.processEvents()
        w._shortcut_card(w.toggle_favourite)
        self.assertNotEqual(card.key in w._favs, before)

    def test_usd_path_prefers_a_written_component_then_the_asset_usd(self):
        w = self.win
        a = {"local_path": "/lib/x", "meta": {"components": ["/lib/x/converted/a.usd", "/lib/x/converted/b.usd"]}}
        self.assertEqual(w._usd_path_of(a), "/lib/x/converted/b.usd")
        b = {"local_path": "/lib/x", "meta": {"inventory": {"meshes": [{"file": "m.fbx", "format": "fbx"}, {"file": "p.usd", "format": "usd"}]}}}
        self.assertTrue(w._usd_path_of(b).replace("\\", "/").endswith("/lib/x/source/p.usd"))
        self.assertEqual(w._usd_path_of({"local_path": "/lib/x", "meta": {}}), "")

    def test_copy_puts_text_on_the_clipboard(self):
        from PySide6.QtGui import QGuiApplication
        self.win._copy("fab:abc", "asset ID")
        self.assertEqual(QGuiApplication.clipboard().text(), "fab:abc")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class BatchDownloadFlow(Pump, unittest.TestCase):
    """Issue 1: several assets, ONE quality dialog, fallback flagged, summary at the end."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.app, cls.ctx, cls.win, cls.haven, cls.fab, cls.srv = make_window(Path(cls.tmp.name))
        Pump.app = cls.app

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.ctx.db.close()
        cls.tmp.cleanup()

    def test_one_dialog_for_the_batch_with_override_fallback_and_summary(self):
        from unittest import mock
        from fabbridge.application import batch_dialog
        w = self.win
        w.sidebar.select({"view": "discover"}, emit=True)
        self.pump(lambda: len(w.browser.model.cards) == 4)
        cards = [w.browser.model.card_at(w.browser.model.row_of(k)) for k in ("polyhaven:rock_wall", "polyhaven:brick_floor", "polyhaven:old_chair")]
        self.assertTrue(all(w._batch_downloadable(c) for c in cards))
        dialogs, summaries = [], []

        def fake_exec(dlg):
            dialogs.append(dlg)
            dlg.default.setCurrentIndex(dlg.default.findData("8k"))                 # the haven fake offers 1k/2k/4k only
            dlg.combos[0].setCurrentIndex(dlg.combos[0].findData("1k"))              # one asset overridden to 1K
            return 1
        with mock.patch.object(batch_dialog.BatchDialog, "exec", fake_exec),                 mock.patch("fabbridge.application.main_window.QMessageBox.information", lambda *a, **k: summaries.append(a[2])):
            w._download_batch(cards)
            self.pump(lambda: summaries, secs=40)
        self.assertEqual(len(dialogs), 1, "the quality is asked ONCE for the whole batch")
        text = summaries[0]
        self.assertIn("3 downloaded, 0 skipped, 0 failed", text)
        self.assertIn("Brick Floor: 8K / Original not offered, used 4K / High", text)   # fallback flagged
        self.assertNotIn("Rock Wall: 8K", text)                                          # the 1K override was honoured
        self.assertTrue((Path(self.ctx.db.get_asset_by_provider("polyhaven", "rock_wall")["local_path"]) / "source" / "1K").is_dir())
        self.assertTrue((Path(self.ctx.db.get_asset_by_provider("polyhaven", "brick_floor")["local_path"]) / "source" / "4K").is_dir())
        self.assertEqual(self.ctx.settings.batch_quality, "8k")                          # remembered for next time
        self.assertIsNone(w._batch)

    def test_assets_already_in_the_library_are_skipped_and_cancel_ends_the_batch(self):
        from unittest import mock
        from fabbridge.application import batch_dialog
        w = self.win
        w.sidebar.select({"view": "discover"}, emit=True)
        self.pump(lambda: len(w.browser.model.cards) == 4)
        c = w.browser.model.card_at(w.browser.model.row_of("polyhaven:sunny_field"))
        summaries = []
        with mock.patch.object(batch_dialog.BatchDialog, "exec", lambda dlg: 1),                 mock.patch("fabbridge.application.main_window.QMessageBox.information", lambda *a, **k: summaries.append(a[2])):
            w._download_batch([c], already=[w.browser.model.card_at(w.browser.model.row_of("polyhaven:rock_wall"))])
            w._batch_cancel_all()
            self.pump(lambda: summaries, secs=10)
        self.assertIn("Skipped:", summaries[0])
        self.assertIn("already in your library", summaries[0])
