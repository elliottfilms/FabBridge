import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    from fabbridge.application import view_filter as V
    from fabbridge.application.cards import Card
    from fabbridge.backend.providers.base import ProviderAsset
    OK = True
except ImportError:                                   # PySide6 missing
    OK = False


def card(key="a", provider="fab", status="available", price=None, owned=False, res=(), local_id=None):
    pa = ProviderAsset(provider, key, key, resolutions=list(res), extra={k: v for k, v in (("price", price), ("owned", owned)) if v is not None})
    return Card(key=f"{provider}:{key}", title=key, provider=provider, status=status, provider_asset=pa, local_id=local_id)


@unittest.skipUnless(OK, "PySide6 not installed")
class FilterTests(unittest.TestCase):
    def keep(self, pred, *cards):
        return [c.title for c in cards if pred is None or pred(c)]

    def test_no_filter_is_none(self):
        self.assertIsNone(V.make_predicate("", ""))

    def test_downloaded_and_not_downloaded(self):
        d, n = card("d", status="downloaded"), card("n")
        self.assertEqual(self.keep(V.make_predicate("downloaded"), d, n), ["d"])
        self.assertEqual(self.keep(V.make_predicate("not_downloaded"), d, n), ["n"])

    def test_free_paid_owned(self):
        free, paid, owned = card("f", price=0), card("p", price=19.99), card("o", price=19.99, owned=True)
        ph = card("h", provider="polyhaven")
        self.assertEqual(self.keep(V.make_predicate("free"), free, paid, owned, ph), ["f", "h"])
        self.assertEqual(self.keep(V.make_predicate("paid"), free, paid, owned, ph), ["p"])      # an owned paid asset is not 'paid' for you
        self.assertEqual(self.keep(V.make_predicate("owned"), free, paid, owned, ph), ["o"])

    def test_in_scene_uses_the_callback(self):
        a, b = card("a", local_id=1), card("b", local_id=2)
        self.assertEqual(self.keep(V.make_predicate("in_scene", in_scene=lambda c: c.local_id == 2), a, b), ["b"])

    def test_resolution_keeps_unknown(self):
        a, b, c = card("a", res=["1k", "2k"]), card("b", res=["4k", "8k"]), card("c")
        self.assertEqual(self.keep(V.make_predicate("", "4k"), a, b, c), ["b", "c"])


if __name__ == "__main__":
    unittest.main()
