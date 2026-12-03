"""Runs INSIDE Houdini (hython). Issue 5: the app must learn when an imported asset's nodes are deleted, cheaply.

    hython tests/hython/test_scene_state.py
"""
import sys
import tempfile
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(Path(__file__).parent))

import hou_assets as H
from fabbridge_houdini import importer, scene_state

TMP = Path(tempfile.mkdtemp(prefix="fb_scene_"))
TEX = [("Rock_BaseColor.png", "base_color")]
sent = []


def asset(folder, uid):
    a = H.make_asset(TMP, folder, (0,), TEX, "obj")
    a["uid"], a["name"] = uid, "Rock"
    return a


class SceneState(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        sent.clear()
        scene_state.shutdown()
        scene_state.set_publisher(sent.append)
        scene_state.start()
        sent.clear()

    def tearDown(self):
        scene_state.shutdown()

    def test_import_tags_and_deleting_the_node_reports_the_asset_gone(self):
        r = importer.run_import(asset("a", "fab:aaaa0001"), {"target": "component"})
        self.assertTrue(r["ok"], r)
        n = hou.node(r["nodes"][0])
        self.assertEqual(n.userData("fabbridge_asset"), "fab:aaaa0001")
        self.assertEqual(scene_state.snapshot(), {"fab:aaaa0001": 1})
        self.assertEqual(sent[-1]["assets"], {"fab:aaaa0001": 1})
        n.destroy()
        self.assertEqual(scene_state.snapshot(), {})
        self.assertEqual(sent[-1], {"type": "scene_state", "assets": {}})

    def test_two_instances_asset_stays_until_the_last_is_deleted(self):
        a = asset("b", "fab:bbbb0002")
        r1 = importer.run_import(a, {"target": "component"})
        r2 = importer.run_import(a, {"target": "component", "duplicate": True})
        self.assertEqual(scene_state.snapshot(), {"fab:bbbb0002": 2})
        hou.node(r2["nodes"][0]).destroy()
        self.assertEqual(scene_state.snapshot(), {"fab:bbbb0002": 1})
        hou.node(r1["nodes"][0]).destroy()
        self.assertEqual(scene_state.snapshot(), {})

    def test_new_scene_clears_everything(self):
        importer.run_import(asset("c", "fab:cccc0003"), {"target": "component"})
        self.assertEqual(scene_state.snapshot(), {"fab:cccc0003": 1})
        hou.hipFile.clear(suppress_save_prompt=True)
        self.assertEqual(scene_state.snapshot(), {})
        self.assertEqual(sent[-1]["assets"], {})

    def test_loading_a_scene_finds_tagged_nodes_again(self):
        importer.run_import(asset("d", "fab:dddd0004"), {"target": "component"})
        hip = str(TMP / "t.hip")
        hou.hipFile.save(hip)
        hou.hipFile.clear(suppress_save_prompt=True)
        self.assertEqual(scene_state.snapshot(), {})
        hou.hipFile.load(hip, suppress_save_prompt=True)
        self.assertEqual(scene_state.snapshot(), {"fab:dddd0004": 1})
        hou.node("/stage").children()[0].destroy()                      # callbacks were re-registered after the load
        self.assertEqual(scene_state.snapshot(), {})

    def test_shutdown_leaves_no_callbacks_that_raise(self):
        r = importer.run_import(asset("e", "fab:eeee0005"), {"target": "component"})
        scene_state.shutdown()
        hou.node(r["nodes"][0]).destroy()                               # must not raise or publish
        hou.hipFile.clear(suppress_save_prompt=True)
        self.assertEqual(scene_state.snapshot(), {})


if __name__ == "__main__":
    unittest.main()
