"""The import pipeline's reliability fixes: format choice, preflight, long imports, diagnostics, request ids."""
import json
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge.backend.houdini_bridge.import_log import ImportLog, ImportRecord
from fabbridge.backend.houdini_bridge.payload import verify_payload
from fabbridge.backend.houdini_bridge.server import HoudiniBridgeServer
from fabbridge.backend.providers.formats import choose_format, compatibility, houdini_readable
from fabbridge.protocol import ensure_token
from fabbridge_houdini import importer
from fabbridge_houdini.client import CONNECTED, BridgeClient


def wait_for(cond, secs=8):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class FormatChoiceTests(unittest.TestCase):
    def test_preference_order_usd_fbx_abc_obj_gltf(self):
        self.assertEqual(choose_format(["blend", "fbx", "usd", "gltf"]).format, "usd")
        self.assertEqual(choose_format(["blend", "gltf", "fbx"]).format, "fbx")
        self.assertEqual(choose_format(["obj", "abc", "gltf"]).format, "abc")
        self.assertEqual(choose_format(["gltf", "obj"]).format, "obj")
        self.assertEqual(choose_format(["glb"]).format, "glb")

    def test_blender_and_unreal_are_never_chosen_but_are_reported(self):
        c = choose_format(["blend", "uasset", "fbx"])
        self.assertEqual(c.format, "fbx")
        self.assertEqual({f for f, _ in c.excluded}, {"blend", "uasset"})
        self.assertIn("Blender", c.explain())
        for only in (["blend"], ["uasset"], ["blend", "uasset", "max"], []):
            c = choose_format(only)
            self.assertFalse(c.ok, only)
            self.assertIn("can be imported into Houdini", c.reason)

    def test_a_provider_can_veto_a_format_for_one_asset(self):
        c = choose_format(["usd", "fbx"], {"usd": "this USD export has no textures"})
        self.assertEqual(c.format, "fbx")
        self.assertIn("no textures", c.explain())

    def test_unknown_is_unknown_not_assumed(self):
        self.assertEqual(compatibility("xyz"), "unknown")
        self.assertEqual(compatibility("blend"), "incompatible")
        self.assertEqual(compatibility(".FBX"), "houdini")
        self.assertFalse(houdini_readable("xyz"))
        self.assertFalse(choose_format(["xyz"]).ok)


class PreflightTests(unittest.TestCase):
    def test_missing_empty_and_unusable_files_are_caught_before_sending(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            ok = d / "a.fbx"
            ok.write_bytes(b"x")
            empty = d / "b.png"
            empty.write_bytes(b"")
            good = verify_payload({"meshes": [{"file": str(ok), "format": "fbx"}], "textures": []})
            self.assertTrue(all(s["ok"] for s in good), good)
            bad = verify_payload({"meshes": [{"file": str(ok), "format": "fbx"}],
                                  "textures": [{"file": str(empty)}, {"file": str(d / "gone.png")}]})
            names = {s["stage"]: s for s in bad}
            self.assertFalse(names["files exist"]["ok"])
            self.assertIn("gone.png", names["files exist"]["detail"])
            self.assertFalse(names["files not empty"]["ok"])
            blend = d / "m.blend"
            blend.write_bytes(b"x")
            only_blend = verify_payload({"meshes": [{"file": str(blend), "format": "blend"}]})
            fmt = next(s for s in only_blend if "format" in s["stage"])
            self.assertFalse(fmt["ok"])
            self.assertIn("Blender project", fmt["detail"])

    def test_houdini_side_validation_names_what_it_cannot_see(self):
        st = importer.validate_request({"name": "x", "meshes": [{"file": r"Z:\nowhere\x.fbx", "format": "fbx"}]}, {"target": "obj"})
        self.assertFalse(st[0]["ok"])
        self.assertIn("x.fbx", st[0]["detail"])
        self.assertFalse(importer.validate_request({}, {})[0]["ok"])
        self.assertFalse(importer.validate_request({"name": "x"}, {"target": "bogus"})[1]["ok"])


class ImportLogTests(unittest.TestCase):
    def test_record_lifecycle_and_json_lines(self):
        with tempfile.TemporaryDirectory() as d:
            lg = ImportLog(Path(d) / "imports.jsonl")
            rec = lg.add(ImportRecord("abc123", 7, "polyhaven:rock", "Rock", "polyhaven", "C:/lib/Rock", "component", ["usd"],
                                      "s1", "Houdini 21"))
            rec.stage("files exist", True, "3 file(s)")
            lg.finish("abc123", False, "Houdini could not read x", {"stages": [{"stage": "nodes built", "ok": False, "detail": "boom"}]})
            line = json.loads((Path(d) / "imports.jsonl").read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual((line["request_id"], line["state"], line["provider"]), ("abc123", "failed", "polyhaven"))
            txt = lg.text()
            for needle in ("abc123", "Rock", "component", "FAIL houdini/nodes built", "boom", "Houdini could not read x"):
                self.assertIn(needle, txt)


class LongImportTests(unittest.TestCase):
    """A real client thread against the real server: an import that outlasts the server's heartbeat timeout."""

    def test_import_longer_than_the_heartbeat_timeout_still_completes_and_session_survives(self):
        with tempfile.TemporaryDirectory() as d:
            token = ensure_token(d)
            got = []
            srv = HoudiniBridgeServer(0, token, heartbeat_timeout=1.0, job_timeout=30.0)
            srv.on_job = lambda j: got.append((j.state, j.message))
            srv.start()
            self.addCleanup(srv.stop)

            def slow(msg):
                time.sleep(2.8)                                    # > 2x heartbeat_timeout, main thread "busy"
                return {"ok": True, "message": "built", "nodes": ["/stage/fab_x"],
                        "diagnostics": {"stages": [{"stage": "nodes built", "ok": True, "detail": "/stage/fab_x"}], "mode": "component"}}
            sid = uuid.uuid4().hex
            c = BridgeClient(lambda: {"id": sid, "name": "H", "hip": "", "houdini": "21", "pid": 1}, slow, port=srv.port,
                             token_dir=d, ping_interval=0.25, backoff=(0.05, 0.2))
            self.addCleanup(c.stop)
            c.start()
            self.assertTrue(wait_for(lambda: c.status == CONNECTED and srv.sessions()))
            job = srv.send_import(sid, {"name": "x"}, {}, 1, request_id="req-1")
            self.assertEqual(job.id, "req-1")                      # the caller's request id travels the whole way
            self.assertTrue(wait_for(lambda: srv.job("req-1").state in ("done", "failed"), 15))
            j = srv.job("req-1")
            self.assertEqual((j.state, j.message), ("done", "built"))
            self.assertEqual(j.diagnostics["mode"], "component")
            self.assertEqual(len(srv.sessions()), 1, "the session must survive a long import")
            self.assertEqual(c.status, CONNECTED)


if __name__ == "__main__":
    unittest.main()
