"""Runs INSIDE Houdini (hython). Issue 3: a batch is one undo step and ends in one Merge LOP.

    hython tests/hython/test_batch.py
"""
import sys
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge_houdini import batch


def make_one(item):
    if item.get("fail"):
        return {"ok": False, "message": "broken", "nodes": []}
    n = hou.node("/stage").createNode("null", item["name"])
    return {"ok": True, "message": "ok", "nodes": [n.path()]}


class BatchTests(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_one_undo_step_and_merge(self):
        items = [{"name": "a"}, {"name": "b"}, {"name": "c"}]
        seen = []
        out = batch.run_batch(items, True, make_one, lambda it, r: seen.append(it["name"]))
        self.assertEqual(seen, ["a", "b", "c"])
        merge = hou.node(out["merge"])
        self.assertEqual([i.name() for i in merge.inputs()], ["a", "b", "c"])
        self.assertEqual(len(hou.node("/stage").children()), 4)
        hou.undos.performUndo()                          # ONE undo removes the whole batch
        self.assertEqual(len(hou.node("/stage").children()), 0)

    def test_failure_does_not_stop_the_rest(self):
        out = batch.run_batch([{"name": "a"}, {"fail": True}, {"name": "c"}], True, make_one)
        self.assertEqual([r["ok"] for r in out["results"]], [True, False, True])
        self.assertEqual(len(hou.node(out["merge"]).inputs()), 2)

    def test_crash_in_one_asset_is_a_failed_result(self):
        def boom(item):
            if item.get("crash"):
                raise RuntimeError("x")
            return make_one(item)
        out = batch.run_batch([{"crash": True}, {"name": "b"}], False, boom)
        self.assertFalse(out["results"][0]["ok"])
        self.assertTrue(out["results"][1]["ok"])
        self.assertEqual(out["merge"], "")

    def test_merge_off_leaves_nodes_unmerged(self):
        out = batch.run_batch([{"name": "a"}, {"name": "b"}], False, make_one)
        self.assertEqual(out["merge"], "")
        self.assertEqual(len(hou.node("/stage").children()), 2)


if __name__ == "__main__":
    unittest.main()
