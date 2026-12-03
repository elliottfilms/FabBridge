import json
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))
sys.path.insert(0, str(ROOT / "houdini" / "package"))

from fabbridge import protocol as P
from fabbridge.backend.houdini_bridge.payload import build_import_payload, importable
from fabbridge.backend.houdini_bridge.server import BridgeError, HoudiniBridgeServer
from fabbridge_houdini import importer
from fabbridge_houdini.client import AUTH_FAILED, CONNECTED, BridgeClient, NO_TOKEN
import install_package


def wait_for(cond, secs=6.0):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


class ProtocolTests(unittest.TestCase):
    def test_roundtrip_unicode_partial_and_multiple(self):
        a, b = {"type": "x", "v": "Ünïcode ✔"}, {"type": "y", "n": [1, 2]}
        data = P.encode(a) + P.encode(b)
        r = P.FrameReader()
        out = []
        for i in range(0, len(data), 3):               # dribble in 3 bytes at a time
            out += r.feed(data[i:i + 3])
        self.assertEqual(out, [a, b])

    def test_rejects_bad_frames(self):
        with self.assertRaises(P.ProtocolError):
            P.FrameReader().feed(struct.pack(">I", P.MAX_FRAME + 1))
        with self.assertRaises(P.ProtocolError):
            P.FrameReader().feed(struct.pack(">I", 3) + b"{x}")
        with self.assertRaises(P.ProtocolError):
            P.FrameReader().feed(P.HEADER.pack(2) + b"[]")
        with self.assertRaises(P.ProtocolError):
            P.FrameReader().feed(P.HEADER.pack(2) + b"{}")      # no 'type'
        with self.assertRaises(P.ProtocolError):
            P.encode({"type": "big", "d": "x" * (P.MAX_FRAME + 10)})

    def test_proof(self):
        t = "a" * 64
        p = P.proof(t, "n1", "client")
        self.assertTrue(P.check_proof(t, "n1", "client", p))
        self.assertFalse(P.check_proof(t, "n1", "server", p))     # role bound
        self.assertFalse(P.check_proof(t, "n2", "client", p))     # nonce bound
        self.assertFalse(P.check_proof("b" * 64, "n1", "client", p))
        self.assertFalse(P.check_proof(t, "n1", "client", None))

    def test_token_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(P.read_token(d))
            t = P.ensure_token(d)
            self.assertEqual(len(t), 64)
            self.assertEqual(P.ensure_token(d), t)              # stable
            self.assertEqual(P.read_token(d), t)

    def test_both_protocol_copies_identical(self):
        a = (ROOT / "src/fabbridge/protocol.py").read_bytes()
        b = (ROOT / "houdini/scripts/python/fabbridge_houdini/protocol.py").read_bytes()
        self.assertEqual(a, b, "copy src/fabbridge/protocol.py over the houdini copy")


class BridgeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.token = P.ensure_token(self.dir)
        self.sessions_log, self.jobs_log = [], []
        self.server = HoudiniBridgeServer(0, self.token, on_sessions=lambda s: self.sessions_log.append(s),
                                          on_job=lambda j: self.jobs_log.append((j.id, j.state, j.message)),
                                          heartbeat_timeout=2.0, handshake_timeout=1.0)
        self.port = self.server.start()
        self.clients = []

    def tearDown(self):
        for c in self.clients:
            c.stop()
        self.server.stop()
        self.tmp.cleanup()

    def client(self, name="Houdini A", sid=None, handler=None, token_dir=None, port=None, **kw):
        sid = sid or name
        received = []

        def default_handler(msg):
            received.append(msg)
            return {"ok": True, "message": f"{name} imported {msg['asset']['name']}", "nodes": ["/obj/x"]}

        c = BridgeClient(lambda: {"id": sid, "name": name, "hip": "/p/a.hip", "houdini": "21.0", "pid": 1},
                         handler or default_handler, port=port or self.port, token_dir=token_dir or self.dir,
                         ping_interval=0.2, backoff=(0.05, 0.2), **kw)
        c.received = received
        self.clients.append(c)
        c.start()
        return c


class ServerClientTests(BridgeBase):
    def test_connect_register_and_import_roundtrip(self):
        c = self.client()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        self.assertEqual([s["name"] for s in self.server.sessions()], ["Houdini A"])
        job = self.server.send_import("Houdini A", {"name": "Rock"}, {"target": "obj"}, asset_id=7)
        self.assertTrue(wait_for(lambda: self.server.job(job.id).state == "done"))
        j = self.server.job(job.id)
        self.assertEqual((j.message, j.nodes), ("Houdini A imported Rock", ["/obj/x"]))
        self.assertEqual(c.received[0]["options"], {"target": "obj"})
        states = [s for jid, s, _ in self.jobs_log if jid == job.id]
        self.assertEqual(states, ["queued", "sent", "done"])

    def test_multiple_sessions_and_selection(self):
        a, b = self.client("Houdini A"), self.client("Houdini B")
        self.assertTrue(wait_for(lambda: len(self.server.sessions()) == 2))
        job = self.server.send_import("Houdini B", {"name": "Tree"})
        self.assertTrue(wait_for(lambda: self.server.job(job.id).state == "done"))
        self.assertEqual(len(a.received), 0)                     # only the chosen session got it
        self.assertEqual(len(b.received), 1)
        with self.assertRaises(BridgeError):
            self.server.send_import("nope", {"name": "x"})

    def test_batch_is_one_message_and_each_asset_gets_its_own_result(self):
        calls = []

        def fake_batch(items, merge, run_one, emit):          # stands in for batch.run_batch (needs hou)
            calls.append((len(items), merge))
            for it in items:
                emit(it, run_one(it))
            return {}
        c = self.client(handle_batch=fake_batch)
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        hold = []
        jobs = [self.server.send_import("Houdini A", {"name": n}, {"target": "component"}, asset_id=i, hold=hold)
                for i, n in enumerate(("Rock", "Tree", "Fern"))]
        self.assertEqual(c.received, [])                       # held: nothing is sent one by one
        self.server.send_batch("Houdini A", hold, merge=True)
        self.assertTrue(wait_for(lambda: all(self.server.job(j.id).state == "done" for j in jobs)))
        self.assertEqual(calls, [(3, True)])
        self.assertEqual([m["asset"]["name"] for m in c.received], ["Rock", "Tree", "Fern"])

    def test_validate_roundtrip_answers_even_without_pxr(self):
        got = []
        self.server.on_validate = got.append
        c = self.client()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        self.assertTrue(self.server.send_validate("Houdini A", "r1", str(Path(self.dir) / "nope.usd")))
        self.assertTrue(wait_for(lambda: bool(got)))
        self.assertEqual(got[0]["request_id"], "r1")
        self.assertFalse(got[0]["ok"])
        self.assertTrue(got[0]["text"])                           # either 'file not found' or 'could not run' (no pxr here)
        self.assertFalse(self.server.send_validate("nope", "r2", "x"))

    def test_batch_to_a_gone_session_fails_every_job(self):
        c = self.client()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        hold = []
        jobs = [self.server.send_import("Houdini A", {"name": "x"}, hold=hold) for _ in range(2)]
        self.server.send_batch("nope", hold)
        self.assertTrue(all(self.server.job(j.id).state == "failed" for j in jobs))

    def test_failed_import_reported_and_connection_survives(self):
        def boom(msg):
            raise RuntimeError("kaboom")
        c = self.client(handler=boom)
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        job = self.server.send_import("Houdini A", {"name": "x"})
        self.assertTrue(wait_for(lambda: self.server.job(job.id).state == "failed"))
        self.assertIn("kaboom", self.server.job(job.id).message)
        self.assertEqual(c.status, CONNECTED)

    def test_wrong_token_is_rejected(self):
        with tempfile.TemporaryDirectory() as other:
            P.ensure_token(other)
            c = self.client(token_dir=other)
            self.assertTrue(wait_for(lambda: c.status == AUTH_FAILED))
            self.assertEqual(self.server.sessions(), [])

    def test_missing_token_reported(self):
        with tempfile.TemporaryDirectory() as empty:
            c = self.client(token_dir=empty)
            self.assertTrue(wait_for(lambda: c.status == NO_TOKEN))

    def test_client_refuses_impostor_server(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        handled = []

        def fake():
            conn, _ = srv.accept()
            conn.sendall(P.encode({"type": "challenge", "nonce": "abc"}))
            r = P.FrameReader()
            msgs = []
            while not msgs:
                msgs = r.feed(conn.recv(4096))
            conn.sendall(P.encode({"type": "welcome", "proof": "00" * 32}))      # cannot know the token
            conn.sendall(P.encode({"type": "import", "job_id": "j", "asset": {"name": "evil"}}))
            time.sleep(0.5)
            conn.close()
        threading.Thread(target=fake, daemon=True).start()
        c = self.client(port=srv.getsockname()[1], handler=lambda m: handled.append(m) or {"ok": True})
        self.assertTrue(wait_for(lambda: c.status == AUTH_FAILED))
        time.sleep(0.3)
        self.assertEqual(handled, [])                           # never ran the impostor's import
        srv.close()

    def test_reconnects_after_app_restart(self):
        c = self.client()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        self.server.stop()
        self.assertTrue(wait_for(lambda: c.status != CONNECTED))
        self.server = HoudiniBridgeServer(self.port, self.token, heartbeat_timeout=2.0)
        self.server.start()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED and len(self.server.sessions()) == 1, 10))

    def test_disconnect_fails_inflight_job(self):
        gate = threading.Event()
        c = self.client(handler=lambda m: gate.wait(5) and {"ok": True, "message": "late"})
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        job = self.server.send_import("Houdini A", {"name": "x"})
        self.assertTrue(wait_for(lambda: self.server.job(job.id).state == "sent"))
        for s in list(self.server._sessions.values()):
            self.server._close(s.conn)
        self.assertTrue(wait_for(lambda: self.server.job(job.id).state == "failed"))
        self.assertIn("disconnected", self.server.job(job.id).message)
        gate.set()

    def test_hip_path_updates_via_heartbeat(self):
        info = {"id": "A", "name": "Houdini A", "hip": "/p/one.hip", "houdini": "21", "pid": 1}
        c = BridgeClient(lambda: dict(info), lambda m: {"ok": True}, port=self.port, token_dir=self.dir,
                         ping_interval=0.1, backoff=(0.05, 0.2))
        self.clients.append(c)
        c.start()
        self.assertTrue(wait_for(lambda: self.server.sessions() and self.server.sessions()[0]["hip"] == "/p/one.hip"))
        info["hip"] = "/p/two.hip"
        self.assertTrue(wait_for(lambda: self.server.sessions()[0]["hip"] == "/p/two.hip"))

    def test_same_session_reconnect_replaces_old_connection(self):
        c1 = self.client("Houdini A", sid="same")
        self.assertTrue(wait_for(lambda: c1.status == CONNECTED))
        c2 = self.client("Houdini A2", sid="same")
        self.assertTrue(wait_for(lambda: any(s["name"] == "Houdini A2" for s in self.server.sessions())))
        self.assertEqual(len(self.server.sessions()), 1)


class HostileClientTests(BridgeBase):
    def raw(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        self.addCleanup(s.close)
        r = P.FrameReader()
        msgs = []
        while not msgs:
            msgs = r.feed(s.recv(4096))
        return s, r, msgs[0]

    def test_no_hello_times_out_and_server_survives(self):
        s, _, ch = self.raw()
        self.assertEqual(ch["type"], "challenge")
        time.sleep(1.4)
        self.assertEqual(s.recv(10), b"")                       # server hung up
        self.assertEqual(self.server.sessions(), [])
        c = self.client()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))

    def test_oversize_frame_drops_connection_only(self):
        c = self.client()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        s, _, _ = self.raw()
        s.sendall(struct.pack(">I", 200 << 20))
        time.sleep(0.3)
        self.assertEqual(s.recv(10), b"")
        self.assertEqual(len(self.server.sessions()), 1)        # the legitimate session is unaffected

    def test_silent_session_times_out_and_fails_its_job(self):
        s, r, ch = self.raw()
        s.sendall(P.encode({"type": "hello", "nonce": "n", "proof": P.proof(self.token, ch["nonce"], "client"),
                            "session": {"id": "quiet", "name": "Quiet"}}))
        self.assertTrue(wait_for(lambda: len(self.server.sessions()) == 1))
        self.server.job_timeout = 3.0
        job = self.server.send_import("quiet", {"name": "x"})
        # heartbeat_timeout is 2 s, but a session with an import in flight gets the longer job_timeout: Houdini's main
        # thread may be busy cooking. It used to be dropped here and the job reported as failed while Houdini finished it.
        time.sleep(2.6)
        self.assertEqual(len(self.server.sessions()), 1)
        self.assertEqual(self.server.job(job.id).state, "sent")
        self.assertTrue(wait_for(lambda: self.server.sessions() == [], 6))
        self.assertEqual(self.server.job(job.id).state, "failed")

    def test_idle_silent_session_times_out_at_the_heartbeat(self):
        s, r, ch = self.raw()
        s.sendall(P.encode({"type": "hello", "nonce": "n", "proof": P.proof(self.token, ch["nonce"], "client"),
                            "session": {"id": "idle", "name": "Idle"}}))
        self.assertTrue(wait_for(lambda: len(self.server.sessions()) == 1))
        self.assertTrue(wait_for(lambda: self.server.sessions() == [], 6))


class PayloadAndPlanTests(unittest.TestCase):
    def make_asset(self, root: Path, meshes, textures=(), state="downloaded"):
        (root / "source").mkdir(parents=True)
        for m in meshes:
            (root / "source" / m["file"]).write_bytes(b"x")
        return {"uid": "u1", "name": "Rock Pile", "asset_type": "model", "local_path": str(root), "state": state,
                "meta": {"inventory": {"meshes": list(meshes), "textures": list(textures)},
                         "listing": {"uid": "L", "title": "T", "seller": "S", "url": "U", "tags": ["x"]}}}

    def test_payload_has_absolute_paths_and_listing(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.make_asset(Path(d), [{"file": "R_LOD0.fbx", "format": "fbx", "lod": 0}],
                                [{"file": "R_BaseColor.png", "role": "base_color", "colorspace": "sRGB"}])
            p = build_import_payload(a)
            self.assertTrue(Path(p["meshes"][0]["file"]).is_absolute())
            self.assertEqual(p["textures"][0]["role"], "base_color")
            self.assertEqual(p["listing"], {"uid": "L", "title": "T", "seller": "S", "url": "U", "tags": ["x"],
                                            "licenses": None, "category": None})
            json.dumps(p)

    def test_importable_reasons(self):
        self.assertFalse(importable({"state": "missing", "meta": {}})[0])
        ok, why = importable({"state": "downloaded", "meta": {"inventory": {"meshes": []}}})
        self.assertFalse(ok)
        self.assertIn("no geometry, texture or environment", why)
        ok, _ = importable({"state": "downloaded", "meta": {"inventory": {"meshes": [], "textures": [{"file": "a.png"}]}}})
        self.assertTrue(ok)                                           # texture-only asset = a material import

    def asset(self, d, meshes, **extra):
        files = []
        for m in meshes:
            p = Path(d) / m["file"]
            p.write_bytes(b"x")
            files.append({**m, "file": str(p)})
        return {"name": "My Rock!", "meshes": files, **extra}

    def test_plan_picks_best_lod_and_format(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.asset(d, [{"file": "r_LOD1.fbx", "format": "fbx", "lod": 1},
                               {"file": "r_LOD0.obj", "format": "obj", "lod": 0},
                               {"file": "r_LOD0.fbx", "format": "fbx", "lod": 0},
                               {"file": "r.blend", "format": "blend", "lod": None}],
                           textures=[{"file": "t.png"}])
            p = importer.plan_import(a)
            self.assertEqual((p.mesh_format, p.lod, p.reader, p.target), ("fbx", 0, "file", "obj"))
            self.assertTrue(any("not imported" in n for n in p.notes))
            self.assertTrue(any("not applied" in n for n in p.notes))
            self.assertEqual(importer.plan_import(a, {"lod": 1}).lod, 1)
            with self.assertRaisesRegex(importer.ImportPlanError, "no LOD3"):
                importer.plan_import(a, {"lod": 3})

    def test_plan_readers_targets_and_errors(self):
        with tempfile.TemporaryDirectory() as d:
            glb = self.asset(d, [{"file": "r.glb", "format": "glb", "lod": None}])
            self.assertEqual(importer.plan_import(glb).reader, "gltf")
            usd = self.asset(d, [{"file": "r.usd", "format": "usd", "lod": None}])
            self.assertEqual(importer.plan_import(usd, {"target": "stage"}).reader, "reference")
            self.assertEqual(importer.plan_import(usd, {"target": "obj"}).reader, "file")
            with self.assertRaisesRegex(importer.ImportPlanError, "target"):
                importer.plan_import(usd, {"target": "nowhere"})
            with self.assertRaisesRegex(importer.ImportPlanError, "does not support"):
                importer.plan_import(self.asset(d, [{"file": "r.blend", "format": "blend", "lod": None}]))
            with self.assertRaisesRegex(importer.ImportPlanError, "no geometry"):
                importer.plan_import({"name": "x", "meshes": []})
            with self.assertRaisesRegex(importer.ImportPlanError, "not absolute"):
                importer.plan_import({"name": "x", "meshes": [{"file": "rel.obj", "format": "obj"}]})
            with self.assertRaisesRegex(importer.ImportPlanError, "not found"):
                importer.plan_import({"name": "x", "meshes": [{"file": str(Path(d) / "gone.obj"), "format": "obj"}]})

    def test_node_names_are_houdini_safe(self):
        self.assertEqual(importer.node_name("My Rock!"), "fab_My_Rock")
        self.assertEqual(importer.node_name("3D Wall"), "fab__3D_Wall")
        self.assertEqual(importer.node_name("!!!"), "fab_asset")

    def test_run_import_without_houdini_reports_plan_errors_cleanly(self):
        r = importer.run_import({"name": "x", "meshes": []})
        self.assertEqual((r["ok"], r["nodes"]), (False, []))


class InstallerTests(unittest.TestCase):
    def test_install_remove_and_no_silent_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            prefs = Path(d) / "houdini21.0"
            prefs.mkdir()
            self.assertEqual(install_package.main([str(prefs)]), 0)
            f = prefs / "packages" / "fabbridge.json"
            data = json.loads(f.read_text())
            self.assertEqual(data["path"], "$FABBRIDGE_HOUDINI")
            self.assertTrue((Path(data["env"][0]["FABBRIDGE_HOUDINI"]) / "scripts/python/fabbridge_houdini").is_dir())
            self.assertTrue((Path(data["env"][0]["FABBRIDGE_HOUDINI"]) / "toolbar/fabbridge.shelf").is_file())
            f.write_text('{"different": true}')
            self.assertEqual(install_package.main([str(prefs)]), 3)           # refuses
            self.assertEqual(json.loads(f.read_text()), {"different": True})
            self.assertEqual(install_package.main([str(prefs), "--force"]), 0)
            self.assertEqual(install_package.main([str(prefs), "--remove"]), 0)
            self.assertFalse(f.exists())
            self.assertEqual(install_package.main([str(Path(d) / "missing")]), 2)


class InstallerSpecTests(unittest.TestCase):
    UNC = "//bournemouth.ac.uk/data/student/home/MST/s5811443/houdini22.0"

    def test_both_variables_are_written(self):
        d = install_package.package_json(Path("C:/Apps/Fab Bridge/houdini"), Path("C:/Apps/Fab Bridge/FabBridge.pyw"))
        env = {k: v for e in d["env"] for k, v in e.items()}
        self.assertEqual(env, {"FABBRIDGE_HOUDINI": "C:/Apps/Fab Bridge/houdini",
                               "FABBRIDGE_APP": "C:/Apps/Fab Bridge/FabBridge.pyw"})
        json.dumps(d)

    def test_default_app_sits_beside_houdini_dir(self):
        env = {k: v for e in install_package.package_json()["env"] for k, v in e.items()}
        self.assertTrue(env["FABBRIDGE_APP"].endswith("/FabBridge.pyw"))
        self.assertTrue(Path(env["FABBRIDGE_APP"]).is_file())

    def test_unc_pref_dir_override_is_used_verbatim(self):
        c = install_package.prefs_candidates("22.0", Path("/h"), "win32", {"HOUDINI_USER_PREF_DIR": self.UNC})
        self.assertEqual(c[0].as_posix().lstrip("/"), self.UNC.lstrip("/"))

    def test_hver_placeholder_and_version_parsing(self):
        c = install_package.prefs_candidates("21.0", Path("/h"), "linux", {"HOUDINI_USER_PREF_DIR": "/x/houdini__HVER__"})
        self.assertEqual(c[0], Path("/x/houdini21.0"))
        self.assertEqual(install_package.version_of(Path("C:/Program Files/Side Effects Software/Houdini 22.0.466")), "22.0")
        self.assertEqual(install_package.version_of(Path("/opt/hfs21.0.512")), "21.0")
        self.assertIsNone(install_package.version_of(Path("C:/x/Houdini Engine")))

    def test_install_dirs_found_under_program_files(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("Houdini 20.5.370", "Houdini 22.0.466", "Houdini Engine"):
                (Path(d) / "Side Effects Software" / n).mkdir(parents=True)
            vs = {install_package.version_of(p) for p in install_package.install_dirs("win32", {"ProgramFiles": d})}
            self.assertEqual(vs - {None}, {"20.5", "22.0"})

    def test_env_pref_dir_beats_guessed_documents_folder(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / "home"
            (home / "Documents" / "houdini22.0").mkdir(parents=True)
            real = Path(d) / "share" / "houdini22.0"
            real.mkdir(parents=True)
            got = install_package.find_prefs("22.0", home=home, platform="win32", env={"HOUDINI_USER_PREF_DIR": str(real)})
            self.assertEqual(got, real)

    def test_reinstall_from_a_new_folder_updates_our_own_old_package(self):
        with tempfile.TemporaryDirectory() as d:
            prefs = Path(d) / "houdini22.0"
            (prefs / "packages").mkdir(parents=True)
            old = {"env": [{"FABBRIDGE_HOUDINI": "/old/FabBridge-RedHat-Linux/houdini"}], "path": "$FABBRIDGE_HOUDINI"}
            f = prefs / "packages" / "fabbridge.json"
            f.write_text(json.dumps(old))
            self.assertEqual(install_package.main([str(prefs)]), 0)            # no --force needed: it is our own file
            env = {k: v for e in json.loads(f.read_text())["env"] for k, v in e.items()}
            self.assertNotIn("/old/", env["FABBRIDGE_HOUDINI"])
            self.assertIn("FABBRIDGE_APP", env)
            f.write_text(json.dumps({"env": [{"SOMETHING_ELSE": "x"}]}))
            self.assertEqual(install_package.main([str(prefs)]), 3)            # someone else's file is still protected

    def test_path_with_spaces_installs(self):
        with tempfile.TemporaryDirectory() as d:
            prefs = Path(d) / "my docs" / "houdini22.0"
            prefs.mkdir(parents=True)
            self.assertEqual(install_package.main([str(prefs), "--app", str(Path(d) / "a b" / "FabBridge.pyw")]), 0)
            data = json.loads((prefs / "packages" / "fabbridge.json").read_text())
            self.assertIn("a b/FabBridge.pyw", data["env"][1]["FABBRIDGE_APP"])


if __name__ == "__main__":
    unittest.main()
