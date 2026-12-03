"""Runs INSIDE Houdini (hython). Not collected by the normal test run.

    hython tests/hython/test_in_houdini.py

Builds real FBX/GLB/OBJ/USD files with Houdini's own exporters, then drives the real importer, and finally
runs the whole app<->Houdini round trip in one process (server + client + importer on the main thread).
"""
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import hou

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge import protocol as P
from fabbridge.backend.houdini_bridge.server import HoudiniBridgeServer
from fabbridge_houdini import importer
from fabbridge_houdini.client import CONNECTED, BridgeClient

TMP = Path(tempfile.mkdtemp(prefix="fb_hou_"))
FILES = {}


def build_sources():
    geo = hou.node("/obj").createNode("geo", "fb_src")
    box = geo.createNode("box")                       # 8 points, 6 prims
    for ext, kind, parm in (("obj", "rop_geometry", "sopoutput"), ("usd", "rop_geometry", "sopoutput"),
                            ("abc", "rop_geometry", "sopoutput"), ("fbx", "rop_fbx", "sopoutput"),
                            ("glb", "rop_gltf", "file")):
        p = (TMP / f"cube.{ext}").as_posix()
        r = geo.createNode(kind)
        r.setInput(0, box)
        pn = parm if r.parm(parm) else "outputfile"        # rop_gltf renamed 'file' -> 'outputfile' in H22
        r.parm(pn).set(p)
        r.parm("execute").pressButton()
        assert os.path.exists(p), f"could not create {p}"
        FILES[ext] = p
    geo.destroy()


def asset(fmt, name="Test Rock", lod=None, textures=()):
    return {"name": name, "meshes": [{"file": FILES[fmt], "format": fmt, "lod": lod}], "textures": list(textures)}


def children(path):
    return {c.name() for c in hou.node(path).children()}


def setUpModule():
    build_sources()                                   # once, before any test class (order-independent)


class ImporterInHoudini(unittest.TestCase):
    def setUp(self):
        hou.hipFile.clear(suppress_save_prompt=True)

    def test_every_supported_format_imports_to_obj(self):
        for fmt in ("obj", "fbx", "usd", "abc", "glb"):
            with self.subTest(fmt=fmt):
                before = children("/obj")
                r = importer.run_import(asset(fmt, f"cube {fmt}"), {"target": "obj"})
                self.assertTrue(r["ok"], r["message"])
                self.assertEqual(len(r["nodes"]), 1)
                geo = hou.node(r["nodes"][0])
                self.assertEqual(geo.type().name(), "geo")
                out = geo.node("OUT")
                self.assertEqual(len(out.geometry().points()), 8, fmt)      # editable polygons, not packed
                self.assertGreater(len(out.geometry().prims()), 0)
                self.assertTrue(out.isDisplayFlagSet() and out.isRenderFlagSet())
                self.assertIn("FabBridge", geo.comment())
                self.assertEqual(len(children("/obj")) - len(before), 1)

    def test_stage_target_sopimport_creates_prims(self):
        r = importer.run_import(asset("fbx", "stage fbx"), {"target": "stage"})
        self.assertTrue(r["ok"], r["message"])
        kinds = sorted(hou.node(p).type().name() for p in r["nodes"])
        self.assertEqual(kinds, ["subnet"])                     # ONE top-level node for the asset
        lop = hou.node(r["nodes"][0])
        prims = [str(p.GetPath()) for p in lop.stage().Traverse()]
        self.assertTrue(any(p.count("/") >= 1 for p in prims) and prims, prims)

    def test_stage_target_references_usd_directly(self):
        r = importer.run_import(asset("usd", "stage usd"), {"target": "stage"})
        self.assertTrue(r["ok"], r["message"])
        self.assertEqual([hou.node(p).type().name() for p in r["nodes"]], ["reference::2.0"])
        prims = [str(p.GetPath()) for p in hou.node(r["nodes"][0]).stage().Traverse()]
        self.assertTrue(any(p.startswith("/fab_stage_usd") for p in prims), prims)

    def test_unique_names_on_repeat_import(self):
        a = importer.run_import(asset("obj", "dup"))
        b = importer.run_import(asset("obj", "dup"))
        self.assertTrue(a["ok"] and b["ok"])
        self.assertEqual(a["nodes"], b["nodes"])                    # same asset again REPLACES the node, never fab_dup1
        self.assertIn("replaced", b["message"])
        self.assertEqual(len([c for c in hou.node("/obj").children() if c.name().startswith("fab_dup")]), 1)
        c = importer.run_import(asset("obj", "dup"), {"duplicate": True})   # an explicit duplicate is still possible
        self.assertNotEqual(a["nodes"], c["nodes"])

    def test_corrupt_file_fails_cleanly_and_leaves_no_nodes(self):
        bad = (TMP / "broken.fbx")
        bad.write_bytes(b"this is not an fbx file at all")
        before, stage_before = children("/obj"), children("/stage")
        r = importer.run_import({"name": "broken", "meshes": [{"file": str(bad), "format": "fbx", "lod": None}]})
        self.assertFalse(r["ok"])
        self.assertIn("broken.fbx", r["message"])
        self.assertEqual((children("/obj"), children("/stage")), (before, stage_before))
        r2 = importer.run_import({"name": "broken", "meshes": [{"file": str(bad), "format": "fbx", "lod": None}]},
                                 {"target": "stage"})
        self.assertFalse(r2["ok"])
        self.assertEqual((children("/obj"), children("/stage")), (before, stage_before))

    def test_import_is_one_undo_step(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        r = importer.run_import(asset("obj", "undoable"))
        self.assertTrue(r["ok"])
        self.assertTrue(any("FabBridge" in u for u in hou.undos.undoLabels()))

    def test_textures_reported_not_applied(self):
        r = importer.run_import(asset("obj", "tex", textures=[{"file": "a.png"}, {"file": "b.png"}]))
        self.assertTrue(r["ok"])
        self.assertIn("2 texture file(s) found but not applied", r["message"])
        self.assertEqual(len(hou.node(r["nodes"][0]).children()), 3)       # reader + unit-scale transform + OUT


class FullRoundTrip(unittest.TestCase):
    """FabBridge server <-> real client thread <-> importer on Houdini's main thread."""

    def test_app_to_houdini_import(self):
        hou.hipFile.clear(suppress_save_prompt=True)
        cfg = tempfile.mkdtemp(prefix="fb_cfg_")
        token = P.ensure_token(cfg)
        server = HoudiniBridgeServer(0, token)
        port = server.start()
        work = queue.Queue()

        def run_on_main(fn):                     # called from the client thread
            done, box = threading.Event(), {}
            work.put((fn, done, box))
            done.wait(30)
            return box.get("r")

        def info():
            return {"id": "e2e", "name": f"Houdini {hou.applicationVersionString()} · e2e",
                    "hip": hou.hipFile.path(), "houdini": hou.applicationVersionString(), "pid": os.getpid()}

        from fabbridge_houdini import importer as imp
        client = BridgeClient(info, lambda m: imp.run_import(m["asset"], m.get("options")), run_on_main,
                              port=port, token_dir=cfg, ping_interval=0.3, backoff=(0.05, 0.2))
        client.start()

        def pump(cond, secs=30):
            end = time.time() + secs
            while time.time() < end and not cond():
                try:
                    fn, done, box = work.get(timeout=0.05)
                    box["r"] = fn()               # runs on THIS (main) thread, as Houdini requires
                    done.set()
                except queue.Empty:
                    pass
            return cond()

        try:
            self.assertTrue(pump(lambda: client.status == CONNECTED and len(server.sessions()) == 1))
            self.assertIn("e2e", server.sessions()[0]["name"])
            job = server.send_import("e2e", {"name": "E2E Cube", "meshes": [
                {"file": FILES["fbx"], "format": "fbx", "lod": 0}], "textures": []}, {"target": "stage"}, asset_id=1)
            self.assertTrue(pump(lambda: server.job(job.id).state in ("done", "failed")))
            j = server.job(job.id)
            self.assertEqual(j.state, "done", j.message)
            self.assertEqual(sorted(hou.node(n).type().name() for n in j.nodes), ["subnet"])
            self.assertIn("8 points", j.message)
            comp = server.send_import("e2e", {"name": "E2E Component", "converted_dir": str(TMP / "converted"),
                                              "meshes": [{"file": FILES["obj"], "format": "obj", "lod": 0},
                                                         {"file": FILES["fbx"], "format": "fbx", "lod": 1}],
                                              "textures": []}, {"target": "component"}, asset_id=2)
            self.assertTrue(pump(lambda: server.job(comp.id).state in ("done", "failed")))
            cj = server.job(comp.id)
            self.assertEqual(cj.state, "done", cj.message)
            self.assertIn("2 LOD(s)", cj.message)
            self.assertTrue((TMP / "converted" / "usd" / "fab_E2E_Component" / "fab_E2E_Component.usd").is_file())
            bad = server.send_import("e2e", {"name": "Nope", "meshes": [
                {"file": str(TMP / "nope.fbx"), "format": "fbx"}]})
            self.assertTrue(pump(lambda: server.job(bad.id).state in ("done", "failed")))
            self.assertEqual(server.job(bad.id).state, "failed")
            self.assertIn("File not found", server.job(bad.id).message)
            self.assertEqual(client.status, CONNECTED)              # a failed import doesn't drop the link
        finally:
            client.stop()
            server.stop()


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=1).result
    sys.stdout.flush()
    hou.exit(0 if result.wasSuccessful() else 1)      # os._exit() crashes Houdini's shutdown handlers
