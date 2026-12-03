"""A large catalogue: thousands of assets must scroll, page and load thumbnails without freezing or hoarding memory."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

try:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

N = 5000


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class LargeCatalogueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fabbridge.application import theme
        from fabbridge.application.context import AppContext
        from fabbridge.application.main_window import MainWindow
        from fabbridge.backend.auth.credentials import MemoryStore
        from fabbridge.backend.auth.epic import EpicAuth
        from fabbridge.backend.downloads.manager import DownloadManager
        from fabbridge.backend.providers.base import AssetProvider, ProviderAsset, SearchResult
        from fabbridge.backend.providers.registry import ProviderRegistry
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(theme.STYLESHEET)

        class Big(AssetProvider):
            id, name, can_download = "polyhaven", "Poly Haven", False
            asset_types = ("model", "surface", "hdri")

            def __init__(self):
                self.assets = [ProviderAsset("polyhaven", f"a{i:05d}", f"Asset {i:05d}", ("surface", "model", "hdri")[i % 3],
                                             category="rock", tags=["t"], preview_url=f"https://x/{i}.png") for i in range(N)]
                self.pages = 0
                self.images = 0

            def search(self, query="", asset_type=None, category=None, sort="popular", limit=60, offset=0):
                self.pages += 1
                a = [x for x in self.assets if query.lower() in x.name.lower()] if query else self.assets
                return SearchResult(a[offset: offset + limit], len(a))

            def details(self, pid):
                return self.assets[int(pid[1:])]

            def fetch_image(self, url):
                self.images += 1
                img = QImage(64, 64, QImage.Format_RGB32)
                img.fill(QColor(Qt.darkCyan))
                ba = QByteArray()
                buf = QBuffer(ba)
                buf.open(QIODevice.WriteOnly)
                img.save(buf, "PNG")
                return bytes(ba)

        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.ctx = AppContext.create(str(base / "cfg"), str(base / "lib"))
        cls.ctx.settings.cache_dir = str(base / "cache")
        cls.big = Big()
        reg = ProviderRegistry()
        reg.register(cls.big)
        cls.win = MainWindow(cls.ctx, start_services=False, registry=reg,
                             manager=DownloadManager(1, history_file=base / "dl.json"), auth=EpicAuth("", MemoryStore()))
        cls.win.resize(1500, 900)
        cls.win.show()

    @classmethod
    def tearDownClass(cls):
        cls.win.close()
        cls.ctx.db.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.win.query = ""
        self.win.sidebar.select({"view": "discover"}, emit=True)         # every catalogue test starts on a fresh Discover
        self.pump(lambda: self.win.browser.model.rowCount() >= 48 and not self.win._cat["loading"])

    def pump(self, cond, secs=30):
        end = time.time() + secs
        while time.time() < end and not cond():
            self.app.processEvents()
            time.sleep(0.005)
        self.app.processEvents()
        self.assertTrue(cond())

    def test_scrolling_through_thousands_pages_lazily_and_stays_responsive(self):
        w, b = self.win, self.win.browser
        self.pump(lambda: b.model.rowCount() >= 48)
        self.assertLess(self.big.pages, 10, "must not fetch the whole catalogue up front")
        bar = b.view.verticalScrollBar()
        worst = 0.0
        t_end = time.time() + 120
        while b.model.rowCount() < N and time.time() < t_end:
            bar.setValue(bar.maximum())                              # jump to the end: asks for the next page
            t0 = time.perf_counter()
            self.app.processEvents()
            worst = max(worst, time.perf_counter() - t0)
            time.sleep(0.01)
        self.assertEqual(b.model.rowCount(), N, "scrolling to the end must keep loading until the catalogue is exhausted")
        self.assertLess(self.big.pages, N // 48 + 12)        # small tiles show more rows, so a few extra look-ahead pages are expected
        self.assertLess(worst, 1.0, f"one event-loop turn took {worst:.2f}s: the UI froze")

    def test_only_visible_tiles_load_thumbnails_and_memory_is_bounded(self):
        w, b = self.win, self.win.browser
        self.pump(lambda: b.model.rowCount() >= 48)
        b.view.verticalScrollBar().setValue(0)
        before = self.big.images
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):                     # flick through the whole list
            bar = b.view.verticalScrollBar()
            bar.setValue(int(bar.maximum() * frac))
            self.app.processEvents()
            b.view.viewport().grab()                                 # paints what is visible
            w.loader.wait(3000)
            self.app.processEvents()
        fetched = self.big.images - before
        rows = b.model.rowCount()
        self.assertLess(fetched, 400, f"{fetched} thumbnails fetched for {rows} tiles: it must load only what is on screen")
        self.assertLessEqual(len(w.loader._mem), 350, "in-memory thumbnails are bounded")
        # decoded thumbnails are small (capped edge), never full-resolution images
        biggest = max((pm.width() for pm in w.loader._mem.values()), default=0)
        self.assertLessEqual(biggest, 900)

    def test_set_cards_and_filtering_five_thousand_is_fast(self):
        from fabbridge.application.cards import Card
        b = self.win.browser
        cards = [Card(f"x:{i}", f"Item {i}", "polyhaven", "model") for i in range(N)]
        t0 = time.perf_counter()
        b.model.set_cards(cards)
        self.app.processEvents()
        self.assertLess(time.perf_counter() - t0, 1.0)
        t0 = time.perf_counter()
        b.set_mode("list")
        b.set_mode("compact")
        b.set_mode("grid")
        b.set_target_width(300)
        self.app.processEvents()
        b.view.viewport().grab()
        self.assertLess(time.perf_counter() - t0, 2.0)
        self.assertEqual(b.model.row_of("x:4999"), 4999)

    def test_search_over_a_large_catalogue_stays_snappy(self):
        w = self.win
        t0 = time.perf_counter()
        w._search_changed("Asset 0123")
        self.pump(lambda: 0 < w.browser.model.rowCount() <= 10)
        self.assertLess(time.perf_counter() - t0, 3.0)
        self.assertTrue(all("0123" in c.title for c in w.browser.model.cards))
        w._search_changed("")

    def test_zz_large_local_library_lists_quickly(self):
        db = self.ctx.db
        t0 = time.perf_counter()
        with db._lock, db._conn:
            for i in range(3000):
                db._conn.execute("INSERT INTO assets(uid,name,origin,added_at,meta_json,asset_type,state) VALUES(?,?,?,?,?,?,?)",
                                 (f"u{i}", f"Local {i:04d}", "local", time.time() + i, "{}", "model", "downloaded"))
        self.win.sidebar.select({"view": "library"}, emit=True)
        self.pump(lambda: self.win.browser.model.rowCount() == 3000, 20)
        took = time.perf_counter() - t0
        self.assertLess(took, 5.0, f"3000 library assets took {took:.1f}s to list")
        # scroll position is kept when the data changes under the user, not when they change the filter
        bar = self.win.browser.view.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        mid = bar.value()
        self.win.refresh(keep_scroll=True)
        self.app.processEvents()
        self.assertEqual(bar.value(), mid)


if __name__ == "__main__":
    unittest.main()
