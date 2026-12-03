import unittest

from fabbridge.backend import search


class FuzzySearchTests(unittest.TestCase):
    F = {"name": "Mossy Granite Cliff", "tags": "rock stone", "category": "rocks", "id": "abc123 7", "publisher": "Quixel"}

    def test_every_term_must_match(self):
        self.assertGreater(search.score("mossy cliff", self.F), 0)
        self.assertEqual(search.score("mossy tree", self.F), 0)

    def test_typo_tolerance_but_not_for_short_terms(self):
        self.assertGreater(search.score("grnite", self.F), 0)
        self.assertEqual(search.score("gra", {"name": "xyz"}), 0)
        self.assertEqual(search.score("zzzzzz", self.F), 0)

    def test_id_and_tags_and_category_match(self):
        for q in ("abc123", "stone", "rocks"):
            self.assertGreater(search.score(q, self.F), 0, q)

    def test_name_hit_outranks_description_hit(self):
        a = search.score("birch", {"name": "Birch Tree", "description": ""})
        b = search.score("birch", {"name": "Tree", "description": "next to a birch"})
        self.assertGreater(a, b)

    def test_empty_query_matches_everything(self):
        self.assertEqual(search.score("", self.F), 1.0)


if __name__ == "__main__":
    unittest.main()
