"""Houdini <-> FabBridge connection: dynamic port, endpoint file, auto-connect, activate/raise, reconnect, stale state."""
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "houdini" / "scripts" / "python"))

from fabbridge import protocol as P
from fabbridge.backend.houdini_bridge.server import HoudiniBridgeServer
from fabbridge_houdini import launcher
from fabbridge_houdini.client import CONNECTED, BridgeClient


def wait_for(cond, secs=8):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def info(sid=None, name="Houdini 21 · a.hip"):
    sid = sid or uuid.uuid4().hex
    return lambda: {"id": sid, "name": name, "hip": "a.hip", "houdini": "21.0", "pid": os.getpid()}


class EndpointTests(unittest.TestCase):
    def test_endpoint_roundtrip_and_ownership(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(P.read_endpoint(d))
            P.write_endpoint(4242, d)
            ep = P.read_endpoint(d)
            self.assertEqual((ep["port"], ep["pid"]), (4242, os.getpid()))
            P.clear_endpoint(d)
            self.assertIsNone(P.read_endpoint(d))
            Path(d, "bridge.json").write_text(json.dumps({"port": 99, "pid": os.getpid() + 123456}))
            P.clear_endpoint(d)                                     # someone else's: left alone
            self.assertIsNotNone(P.read_endpoint(d))
            Path(d, "bridge.json").write_text("{not json")
            self.assertIsNone(P.read_endpoint(d))
            Path(d, "bridge.json").write_text(json.dumps({"port": 0}))
            self.assertIsNone(P.read_endpoint(d))

    def test_pid_alive(self):
        self.assertTrue(P.pid_alive(os.getpid()))
        self.assertFalse(P.pid_alive(0))
        self.assertFalse(P.pid_alive(2 ** 22 + 12345))


class PortTests(unittest.TestCase):
    def test_busy_preferred_port_falls_back_instead_of_failing(self):
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        self.addCleanup(blocker.close)
        srv = HoudiniBridgeServer(busy, "t" * 64)
        port = srv.start_on_any_port(busy)
        self.addCleanup(srv.stop)
        self.assertNotEqual(port, busy)
        self.assertEqual(srv.port, port)


class AutoConnectTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.token = P.ensure_token(self.dir.name)
        self.raised = []

    def server(self, preferred=0):
        s = HoudiniBridgeServer(preferred, self.token, heartbeat_timeout=5, on_raise=lambda: self.raised.append(time.time()))
        port = s.start_on_any_port(preferred)
        P.write_endpoint(port, self.dir.name)
        self.addCleanup(s.stop)
        return s

    def client(self, **kw):
        c = BridgeClient(info(), lambda m: {"ok": True, "message": "", "nodes": []}, token_dir=self.dir.name,
                         ping_interval=0.2, backoff=(0.05, 0.2), **kw)
        self.addCleanup(c.stop)
        return c

    def test_scene_state_reaches_the_app_with_before_and_after(self):
        events = []
        srv = HoudiniBridgeServer(0, self.token, heartbeat_timeout=5, on_scene=lambda sid, before, after: events.append((before, after)))
        P.write_endpoint(srv.start_on_any_port(0), self.dir.name)
        self.addCleanup(srv.stop)
        c = self.client()
        c.start()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED and srv.sessions()))
        self.assertTrue(c.send_event({"type": "scene_state", "assets": {"fab:a": 1, "fab:b": 2}}))
        self.assertTrue(wait_for(lambda: len(events) == 1))
        self.assertEqual(events[0], ({}, {"fab:a": 1, "fab:b": 2}))
        c.send_event({"type": "scene_state", "assets": {"fab:b": 2, "bad": "x", "neg": -1}})        # junk values are dropped
        self.assertTrue(wait_for(lambda: len(events) == 2))
        self.assertEqual(events[1], ({"fab:a": 1, "fab:b": 2}, {"fab:b": 2}))

    def test_on_connect_runs_after_every_connection(self):
        calls = []
        srv = self.server()
        c = BridgeClient(info(), lambda m: {"ok": True, "message": "", "nodes": []}, token_dir=self.dir.name,
                         ping_interval=0.2, backoff=(0.05, 0.2), on_connect=lambda: calls.append(1))
        self.addCleanup(c.stop)
        c.start()
        self.assertTrue(wait_for(lambda: calls))

    def test_client_finds_the_port_from_the_endpoint_file(self):
        srv = self.server()
        c = self.client()                                          # no port given
        c.start()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED and srv.sessions()))
        self.assertEqual(c.port, srv.port)

    def test_client_started_before_the_app_connects_when_the_app_appears(self):
        c = self.client()
        c.start()                                                  # the shelf tool clicked first, app not running yet
        c.activate()                                               # ...and marked this session as the active one
        time.sleep(0.5)
        self.assertNotEqual(c.status, CONNECTED)
        srv = self.server()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED and srv.sessions()))
        self.assertTrue(wait_for(lambda: srv.sessions() and srv.sessions()[0]["active_at"] > 0),
                        "the pending activate must be delivered on connect")

    def test_reconnects_to_a_restarted_app_on_a_different_port(self):
        srv = self.server()
        c = self.client()
        c.start()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        first = srv.port
        srv.stop()
        self.assertTrue(wait_for(lambda: c.status != CONNECTED))
        blocker = socket.socket()                                  # make the old port unavailable to the new app
        blocker.bind(("127.0.0.1", first))
        blocker.listen(1)
        self.addCleanup(blocker.close)
        srv2 = self.server(preferred=first)
        self.assertNotEqual(srv2.port, first)
        self.assertTrue(wait_for(lambda: c.status == CONNECTED and srv2.sessions(), 10))
        self.assertEqual(c.port, srv2.port)

    def test_activate_prefers_the_session_the_user_just_clicked(self):
        srv = self.server()
        a, b = self.client(), self.client()
        for c in (a, b):
            c.start()
        self.assertTrue(wait_for(lambda: len(srv.sessions()) == 2))
        self.assertTrue(all(s["active_at"] == 0 for s in srv.sessions()))
        b.activate()
        self.assertTrue(wait_for(lambda: sum(1 for s in srv.sessions() if s["active_at"] > 0) == 1))
        newest = max(srv.sessions(), key=lambda s: s["active_at"])
        self.assertEqual(newest["id"], b.session_info()["id"])

    def test_raise_reaches_the_app(self):
        srv = self.server()
        c = self.client()
        c.start()
        self.assertTrue(wait_for(lambda: srv.sessions()))
        c.activate(raise_window=True)
        self.assertTrue(wait_for(lambda: self.raised))

    def test_app_running_detects_live_stale_and_impostor(self):
        d = self.dir.name
        self.assertIsNone(launcher.app_running(d))                 # nothing published
        srv = self.server()
        self.assertEqual(launcher.app_running(d)["port"], srv.port)
        srv.stop()
        self.assertIsNone(launcher.app_running(d))                 # port closed although the file is still there
        Path(d, "bridge.json").write_text(json.dumps({"port": srv.port, "pid": 2 ** 22 + 999}))
        self.assertIsNone(launcher.app_running(d))                 # dead pid: a crashed app's leftover
        imp = socket.socket()                                      # something else on the port that is not FabBridge
        imp.bind(("127.0.0.1", 0))
        imp.listen(1)
        self.addCleanup(imp.close)
        Path(d, "bridge.json").write_text(json.dumps({"port": imp.getsockname()[1], "pid": os.getpid()}))
        self.assertIsNone(launcher.app_running(d))

    def test_closing_the_app_does_not_hurt_the_client_and_it_keeps_trying(self):
        srv = self.server()
        c = self.client()
        c.start()
        self.assertTrue(wait_for(lambda: c.status == CONNECTED))
        srv.stop()
        self.assertTrue(wait_for(lambda: c.status != CONNECTED))
        self.assertTrue(c._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
