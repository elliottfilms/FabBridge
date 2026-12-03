"""Runs INSIDE Houdini (hython). Issue 6: assets that share a display name must never share a node, prim or output file.

    hython tests/hython/test_names.py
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
from fabbridge_houdini import importer

TMP = Path(tempfile.mkdtemp(prefix="fb_names_"))
TEX = [("Rock_BaseColor.png", "base_color"), ("Rock_Roughness.png", "roughness")]


def asset(folder, uid, name="Rock"):
    a = H.make_asset(TMP, folder, (0,), TEX, "obj")
    a["uid"], a["name"] = uid, name
    return a


def top_prims(node):
    return [p for p in node.node("output0").stage().GetPseudoRoot().GetChildren() if p.GetName() != "HoudiniLayerInfo"]


def build(a, **opt):
    return importer.run_import(a, {"target": "component", **opt})


class SameName(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_node_name_includes_the_asset_id(self):
        a = importer.node_name("Rock", "fab:3f2a9c1e-1111-2222-3333-444455556666")
        b = importer.node_name("Rock", "fab:aaaaaaaa-1111-2222-3333-444455556666")
        self.assertEqual(a, "fab_Rock_3f2a9c1e")
        self.assertNotEqual(a, b)
        self.assertEqual(importer.node_name("Rock"), "fab_Rock")                      # no id known: old behaviour
        self.assertEqual(importer.node_name("Rock", "polyhaven:rock_01"), importer.node_name("Rock", "polyhaven:rock_01"))
        self.assertNotEqual(importer.node_name("Rock", "polyhaven:rock_01"), importer.node_name("Rock", "polyhaven:rock_02"))

    def test_two_assets_with_one_name_get_separate_nodes_prims_and_files(self):
        a1 = asset("rock_a", "fab:11111111-aaaa-bbbb-cccc-000000000001")
        a2 = asset("rock_b", "fab:22222222-aaaa-bbbb-cccc-000000000002")
        r1, r2 = build(a1), build(a2)
        self.assertTrue(r1["ok"] and r2["ok"], (r1, r2))
        self.assertNotEqual(r1["nodes"], r2["nodes"])
        self.assertEqual(len(hou.node("/stage").children()), 2)                       # the second did not replace the first
        self.assertNotEqual(r1["usd"], r2["usd"])
        n1, n2 = hou.node(r1["nodes"][0]), hou.node(r2["nodes"][0])
        self.assertEqual({n1.userData("fabbridge_uid"), n2.userData("fabbridge_uid")},
                         {"fab:11111111-aaaa-bbbb-cccc-000000000001|component", "fab:22222222-aaaa-bbbb-cccc-000000000002|component"})
        prims = set()
        for n in (n1, n2):
            top = [p.GetPath().pathString for p in top_prims(n)]
            self.assertEqual(len(top), 1, top)
            prims.add(top[0])
        self.assertEqual(len(prims), 2, prims)

    def test_same_asset_again_replaces_unless_duplicate_is_asked_for(self):
        a = asset("rock_c", "fab:33333333-aaaa-bbbb-cccc-000000000003")
        r1 = build(a)
        r2 = build(a)
        self.assertEqual(len(hou.node("/stage").children()), 1)                       # replaced
        r3 = build(a, duplicate=True)
        self.assertTrue(r3["ok"], r3)
        self.assertEqual(len(hou.node("/stage").children()), 2)                       # a real second instance
        self.assertNotEqual(r2["usd"], r3["usd"])                                     # its own files
        n_old, n_new = hou.node(r2["nodes"][0]) if hou.node(r2["nodes"][0]) else None, hou.node(r3["nodes"][0])
        prim_new = top_prims(n_new)
        self.assertTrue(any(p.GetName() == n_new.name() for p in prim_new), (n_new.name(), prim_new))
        prims = set()
        for n in hou.node("/stage").children():
            prims |= {p.GetName() for p in top_prims(n)}
        self.assertEqual(len(prims), 2)

    def test_display_name_is_kept_on_the_prim(self):
        a = asset("rock_d", "fab:44444444-aaaa-bbbb-cccc-000000000004", name="Mossy Rock!")
        r = build(a)
        self.assertTrue(r["ok"], r)
        n = hou.node(r["nodes"][0])
        stage = n.node("output0").stage()
        prim = top_prims(n)[0]
        self.assertEqual(prim.GetAttribute("quixel:displayName").Get(), "Mossy Rock!")
        self.assertEqual(n.userData("fabbridge_name"), "Mossy Rock!")


if __name__ == "__main__":
    unittest.main()
