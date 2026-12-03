"""Fab downloads through Chrome: request state machine, the native-messaging host, and the chain up to the library."""
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fabbridge import protocol as P
from fabbridge.backend import browser_downloads as BD
from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.houdini_bridge.payload import build_import_payload, importable, verify_payload
from fabbridge.backend.houdini_bridge.server import HoudiniBridgeServer
from fabbridge.backend.ingest.archives import extract_zip
from fabbridge.database.db import Database

UID = "66f241e5-43fa-47c0-a475-07b2d1391f7e"
URL = f"https://www.fab.com/listings/{UID}"


def make_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return path


MEGASCANS_LIKE = {"Rock_Sandstone/Rock_Sandstone_LOD0.fbx": b"fbx-bytes" * 50,
                  "Rock_Sandstone/Textures/Rock_Sandstone_2K_BaseColor.jpg": b"jpg" * 100,
                  "Rock_Sandstone/Textures/Rock_Sandstone_2K_Roughness.jpg": b"jpg" * 100,
                  "Rock_Sandstone/Textures/Rock_Sandstone_2K_Normal.jpg": b"jpg" * 100}


def opt(fmt, quality, size, name=None, mb=None, original=False, availability="available"):
    name = name or f"Sword_{fmt}_{quality.split()[0]}.zip".replace(" ", "_")
    return {"format": fmt, "quality": quality, "filename": name, "size": size,
            "size_bytes": int(float(size.split()[0]) * (1 << 20)), "original": original, "availability": availability,
            "key": f"{fmt}|{quality}|{name}|{size}".lower()}


SWORD = [opt("FBX", "Raw", "354.11 MB", original=True), opt("FBX", "High quality", "58.09 MB"),
         opt("FBX", "Medium quality", "14.57 MB"), opt("FBX", "Low quality", "1.74 MB"),
         opt("USDZ", "High quality", "40.2 MB"), opt("ZBrush", "Raw", "900 MB", original=True),
         opt("Unreal Engine", "Raw", "400 MB", original=True)]


class Fixture:
    def make(self):
        self.sent, self.opened, self.changes, self.registered_calls = [], [], [], []
        self.up = True
        self.bd = BD.BrowserDownloads(send=lambda m: (self.sent.append(m), self.up)[1],
                                      register=lambda r, p: self.registered_calls.append((r, p)),
                                      changed=lambda r: self.changes.append((r.state, r.message)),
                                      open_url=lambda u: (self.opened.append(u), True)[1])
        return self.bd


class StateMachineTests(unittest.TestCase, Fixture):
    def setUp(self):
        self.make()
        self._wait = BD.FILE_WAIT

    def listing(self, **kw):
        base = {"type": "listing", "uid": UID, "formats": ["ZBrush", "FBX", "GLB", "USDZ", "GLTF"], "listing_type": "3d-model",
                "signed_in": True, "can_download": True, "can_acquire": False, "purchase_only": False}
        base.update(kw)
        return base

    def test_start_asks_the_extension_to_open_the_listing_and_never_opens_chrome_itself(self):
        r = self.bd.start(UID, URL, "Rock Sandstone")
        self.assertEqual(self.sent[0]["type"], "open_listing")
        self.assertEqual((self.sent[0]["uid"], self.sent[0]["url"]), (UID, URL))
        self.assertEqual(self.opened, [])
        self.assertIsNone(r.open_msg)

    def test_without_the_extension_chrome_is_started_windowless_and_the_request_is_sent_when_it_connects(self):
        started = []
        self.bd.start_browser = lambda: started.append(1) or True
        self.up = False
        r = self.bd.start(UID, URL, "Rock Sandstone")
        self.assertEqual(self.opened, [], "FabBridge must not open a visible Chrome window by itself")
        self.assertEqual(started, [1])
        self.assertEqual(r.state, "waiting_browser")
        self.assertIsNotNone(r.open_msg)
        self.up = True                                                          # the extension's keep-alive reconnects the host
        self.bd.on_browser({"type": "_connected"})
        self.assertEqual(self.sent[-1]["type"], "open_listing")
        self.assertIsNone(r.open_msg)

    def test_extension_that_never_connects_is_explained_not_worked_around_with_a_foreground_window(self):
        self.bd.start_browser = lambda: True
        self.up = False
        r = self.bd.start(UID, URL, "A")
        r.updated -= BD.CONNECT_WAIT + 1
        self.bd.tick()
        self.assertEqual((r.state, r.needs), ("needs_user", "extension_unavailable"))
        self.assertEqual(self.opened, [])
        self.bd.focus(r.id)                                                     # only an explicit click may show a window
        self.assertEqual(self.opened, [URL])

    def test_several_assets_run_at_once_but_never_the_same_one_twice(self):
        a = self.bd.start(UID, URL, "A")
        U2 = "11111111-2222-3333-4444-555555555555"
        b = self.bd.start(U2, URL, "B")
        self.assertTrue(a.active and b.active and a.id != b.id)
        with self.assertRaisesRegex(RuntimeError, "already being downloaded"):
            self.bd.start(UID, URL, "A again")
        # each one's messages reach only its own request
        self.bd.on_browser({"type": "progress", "request_id": b.id, "uid": U2, "stage": "downloading", "received": 5, "total": 10})
        self.assertEqual((b.received, a.received), (5, 0))

    def to_choose(self, r, options=None):
        self.bd.on_browser(self.listing(request_id=r.id, state="owned"))
        self.assertEqual(self.sent[-1]["type"], "read_options")
        self.bd.on_browser({"type": "options", "request_id": r.id, "uid": UID, "options": options or SWORD})

    def test_batch_request_picks_the_quality_itself_and_asks_the_browser_without_a_prompt(self):
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False, auto_quality="1k")
        self.to_choose(r)
        plan = [m for m in self.sent if m["type"] == "plan"]
        self.assertEqual(len(plan), 1, "a batch asset downloads without waiting for the user to choose")
        self.assertEqual((plan[0]["option"]["format"], plan[0]["option"]["quality"]), ("FBX", "Low quality"))
        self.assertEqual(r.state, "plan_sent")
        self.assertEqual(r.fallback, "")

    def test_batch_request_falls_back_to_the_nearest_lower_quality_and_says_so(self):
        no_raw = [o for o in SWORD if not (o["format"] == "FBX" and o["quality"] == "Raw")]
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False, auto_quality="8k")
        self.to_choose(r, no_raw)
        plan = [m for m in self.sent if m["type"] == "plan"]
        self.assertEqual(plan[0]["option"]["quality"], "High quality")             # no Original offered: the top one below it
        self.assertIn("8K / Original not offered, used 4K / High", r.fallback)

    def test_batch_request_can_ask_for_the_original_when_it_is_offered(self):
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False, auto_quality="8k")
        self.to_choose(r)
        plan = [m for m in self.sent if m["type"] == "plan"]
        self.assertEqual((plan[0]["option"]["format"], plan[0]["option"]["quality"]), ("FBX", "Raw"))
        self.assertEqual(r.fallback, "")

    def test_every_option_is_presented_and_nothing_is_picked_or_downloaded_without_the_user(self):
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False)
        self.to_choose(r)
        self.assertEqual(r.state, "choose")
        self.assertFalse([m for m in self.sent if m["type"] == "plan"], "no download before the user presses Download")
        self.assertEqual(len(r.options), 7)
        sel = self.bd.selected(r)
        self.assertEqual((sel["format"], sel["quality"], sel["size"]), ("FBX", "High quality", "58.09 MB"))   # FBX preselected, not Raw
        self.assertEqual(BD.formats_of(r.options)[:2], ["FBX", "USDZ"])
        self.assertFalse(next(o for o in r.options if o["format"] == "ZBrush")["usable"])

    def test_the_user_can_switch_quality_and_format_and_exactly_that_option_is_requested(self):
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False)
        self.to_choose(r)
        medium = next(o for o in r.options if o["quality"] == "Medium quality")
        self.bd.select_option(r.id, medium["key"])
        self.bd.download_selected(r.id)
        plan = next(m for m in self.sent if m["type"] == "plan")
        self.assertEqual((plan["option_key"], plan["option"]["filename"], plan["option"]["size"]),
                         (medium["key"], medium["filename"], "14.57 MB"))
        self.assertEqual(len([m for m in self.sent if m["type"] == "plan"]), 1)
        self.assertEqual(r.state, "plan_sent")
        self.bd.requests.clear()
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False)
        self.to_choose(r)
        self.bd.select_format(r.id, "USDZ")
        self.assertEqual(self.bd.selected(r)["format"], "USDZ")
        self.bd.select_option(r.id, "not-a-real-key")                       # unknown keys are ignored
        self.assertEqual(self.bd.selected(r)["format"], "USDZ")

    def test_an_unusable_or_unavailable_option_cannot_be_downloaded(self):
        r = self.bd.start(UID, URL, "Sword", price=0.0, discounted=False)
        self.to_choose(r, [opt("FBX", "High quality", "58 MB", availability="expired"), opt("OBJ", "Low quality", "2 MB"),
                           opt("ZBrush", "Raw", "9 MB")])
        self.assertEqual(self.bd.selected(r)["format"], "OBJ")             # the expired FBX is skipped, OBJ is the best usable
        self.bd.select_option(r.id, next(o["key"] for o in r.options if o["format"] == "ZBrush"))
        self.bd.download_selected(r.id)
        self.assertFalse([m for m in self.sent if m["type"] == "plan"])

    def test_only_unsuitable_formats_means_nothing_to_download(self):
        r = self.bd.start(UID, URL, "X", price=0.0, discounted=False)
        self.to_choose(r, [opt("ZBrush", "Raw", "9 MB"), opt("Unreal Engine", "Raw", "9 MB")])
        self.assertEqual(r.state, "failed")
        self.assertIn("Nothing to download for Houdini", r.message)

    def test_option_reading_failures_are_reported_not_retried(self):
        r = self.bd.start(UID, URL, "X", price=0.0, discounted=False)
        self.bd.on_browser(self.listing(request_id=r.id, state="owned"))
        n = len(self.sent)
        self.bd.on_browser({"type": "options_failed", "request_id": r.id, "uid": UID, "reason": "no_panel",
                            "message": "Fab's download panel did not open."})
        self.assertEqual(r.state, "failed")
        self.assertIn("did not open", r.message)
        self.assertEqual(len(self.sent), n, "nothing more is sent to the browser")

    def test_panel_dump_goes_to_the_diagnostic_hook(self):
        got = []
        self.bd.dump = lambda text, req: got.append(text)
        r = self.bd.start(UID, URL, "X")
        self.bd.on_browser({"type": "panel_dump", "request_id": r.id, "uid": UID, "text": "outline"})
        self.assertEqual(got, ["outline"])

    def free(self, state="free_not_owned", price=0.0, discounted=False, **kw):
        asked = []
        self.bd.ask = lambda req: asked.append(req.id)
        r = self.bd.start(UID, URL, "Rock Sandstone", price=price, discounted=discounted)
        self.bd.on_browser(self.listing(request_id=r.id, state=state, can_download=False, can_acquire=True, **kw))
        return r, asked

    def test_free_not_owned_asks_and_only_a_yes_lets_the_extension_add_it(self):
        r, asked = self.free()
        self.assertEqual((r.state, asked), ("needs_confirm", [r.id]))
        self.assertIn("isn't in your Fab library. Would you like to add it?", r.message)
        self.assertEqual([m for m in self.sent if m["type"] == "plan"], [], "nothing is sent before the user answers")
        self.bd.confirm_acquire(r.id, True)
        plan = next(m for m in self.sent if m["type"] == "plan")
        self.assertTrue(plan["acquire"])

    def test_declining_cancels_without_a_plan(self):
        r, asked = self.free()
        self.bd.confirm_acquire(r.id, False)
        self.assertEqual(r.state, "failed")
        self.assertFalse([m for m in self.sent if m["type"] == "plan"])
        self.assertTrue(any(m["type"] == "cancel" for m in self.sent))

    def test_nothing_is_added_unless_free_is_confirmed_by_page_and_catalogue(self):
        for kw, why in (({"price": 13.99}, "catalogue lists price 13.99"), ({"price": None, "discounted": None}, "catalogue lists price unknown"),
                        ({"discounted": True}, "discounted")):
            self.bd.requests.clear()
            r, asked = self.free(**kw)
            self.assertEqual((r.state, asked), ("failed", []), kw)
            self.assertIn("Paid asset", r.message)
            self.assertIn(why, r.message)
        for state in ("paid_not_owned", "discounted"):
            self.bd.requests.clear()
            r, asked = self.free(state=state)
            self.assertEqual((r.state, asked), ("failed", []))
            self.assertTrue(r.message.startswith("Paid asset — purchase not supported by FabBridge"))
        for state in ("unknown_price", "unavailable"):
            self.bd.requests.clear()
            r, asked = self.free(state=state)
            self.assertEqual((r.state, asked), ("failed", []))

    def test_free_not_owned_still_asks_before_adding_even_when_formats_are_unknown(self):
        r, asked = self.free(formats=["Unreal Engine"])
        self.assertEqual((r.state, asked), ("needs_confirm", [r.id]))

    def test_signed_out_waits_for_the_user_then_continues_when_the_page_reports_again(self):
        r = self.bd.start(UID, URL, "A", price=0.0, discounted=False)
        self.bd.on_browser(self.listing(request_id=r.id, state="login_required"))
        self.assertEqual((r.state, r.needs), ("needs_user", "sign_in"))
        self.bd.on_browser(self.listing(request_id=r.id, state="owned"))        # after signing in the page announces itself again
        self.assertEqual(self.sent[-1]["type"], "read_options")

    def test_owned_reads_the_options_without_any_question(self):
        asked = []
        self.bd.ask = lambda req: asked.append(req)
        r = self.bd.start(UID, URL, "A", price=0.0, discounted=False)
        self.bd.on_browser(self.listing(request_id=r.id, state="owned"))
        self.assertEqual((asked, r.state, self.sent[-1]["type"]), ([], "listing", "read_options"))

    def test_both_buttons_read_the_options_first_and_adding_needs_a_yes(self):
        asked = []
        self.bd.ask = lambda req: asked.append(req.id)
        r = self.bd.start(UID, URL, "A", price=0.0, discounted=False)
        self.bd.on_browser(self.listing(request_id=r.id, state="download_or_acquire"))
        self.assertEqual((r.state, asked, self.sent[-1]["type"]), ("listing", [], "read_options"))
        self.assertFalse([m for m in self.sent if m["type"] == "plan"])
        self.bd.on_browser({"type": "needs_user", "request_id": r.id, "uid": UID, "reason": "no_download_started", "message": "x"})
        self.assertEqual((r.state, asked), ("needs_confirm", [r.id]))
        self.bd.confirm_acquire(r.id, True)
        self.assertTrue([m for m in self.sent if m["type"] == "plan"][-1]["acquire"])
        # the page reloads after adding: FabBridge resumes by reading the options, never by clicking blindly
        self.bd.on_browser({"type": "progress", "request_id": r.id, "stage": "acquired"})
        self.bd.on_browser(self.listing(request_id=r.id, state="owned"))
        self.assertEqual(self.sent[-1]["type"], "read_options")
        self.assertEqual(len([m for m in self.sent if m["type"] == "plan"]), 1)

    def test_background_stages_are_reported_in_order_and_visibility_is_recorded(self):
        r = self.bd.start(UID, URL, "Rock Sandstone")
        seen = []
        self.bd.changed = lambda req: seen.append(req.message)
        for stage in ("opening", "loading", "identifying"):
            self.bd.on_browser({"type": "progress", "request_id": r.id, "stage": stage})
        self.bd.on_browser(self.listing(request_id=r.id, tab_visible=False))
        self.assertIn("background Chrome tab", seen[0])
        self.assertIn("Loading the Fab page", seen[1])
        self.assertIn("Reading the available formats", seen[2])
        self.assertIn("Reading the download options", " ".join(seen))
        self.assertIn("Reading the download options", seen[-1])
        self.assertIs(r.tab_visible, False)

    def test_focus_asks_the_extension_to_show_the_tab(self):
        r = self.bd.start(UID, URL, "A")
        self.bd.focus(r.id)
        self.assertEqual(self.sent[-1], {"type": "focus_tab", "request_id": r.id, "uid": UID})

    def test_unreal_or_blender_only_options_are_not_downloaded(self):
        for fmts in (["Unreal Engine"], ["Blender", "Unreal Engine"], ["ZBrush"]):
            self.bd.requests.clear()
            self.sent.clear()
            r = self.bd.start(UID, URL, "X", price=0.0, discounted=False)
            self.to_choose(r, [opt(f, "Raw", "9 MB") for f in fmts])
            self.assertEqual(r.state, "failed", fmts)
            self.assertIn("Nothing to download for Houdini", r.message)
            self.assertFalse([m for m in self.sent if m["type"] == "plan"], "no download may be started silently")

    def test_texture_set_for_materials(self):
        r = self.bd.start(UID, URL, "Grass", price=0.0, discounted=False)
        self.to_choose(r, [opt("Texture Set", "2K", "80 MB"), opt("GLTF", "Low", "3 MB"), opt("Additional Files", "Raw", "1 MB")])
        self.assertEqual(self.bd.selected(r)["format"], "GLTF")             # GLTF outranks a texture set for geometry

    def test_saved_in_library_without_a_download_button_is_explained_not_retried(self):
        r = self.bd.start(UID, URL, "Forest Rock", price=0.0, discounted=False)
        n = len(self.sent)
        self.bd.on_browser(self.listing(request_id=r.id, state="library_no_download",
                                        why="This format is not included with a UEFN - Reference only license"))
        self.assertEqual(r.state, "failed")
        self.assertIn("in your Fab library", r.message)
        self.assertIn("UEFN - Reference only", r.message)
        self.assertEqual(len(self.sent), n, "nothing is pressed or requested")

    def test_purchase_only_is_refused_and_nothing_is_bought(self):
        r = self.bd.start(UID, URL, "Paid")
        self.bd.on_browser(self.listing(request_id=r.id, purchase_only=True, can_download=False))
        self.assertEqual(r.state, "failed")
        self.assertTrue(r.message.startswith("Paid asset — purchase not supported by FabBridge"))

    def test_messages_for_unknown_requests_or_unrequested_listings_are_ignored(self):
        self.bd.on_browser(self.listing())                                    # user merely browsed to a listing: nothing happens
        self.assertEqual(self.sent, [])
        r = self.bd.start(UID, URL, "A")
        self.bd.on_browser({"type": "download_complete", "request_id": "nope", "uid": "other", "path": "x"})
        self.assertEqual(r.state, "waiting_browser")

    def test_needs_user_is_surfaced(self):
        r = self.bd.start(UID, URL, "A")
        self.bd.on_browser({"type": "needs_user", "request_id": r.id, "uid": UID, "message": "Press Add to My Library"})
        self.assertEqual((r.state, r.message), ("needs_user", "Press Add to My Library"))

    def test_finished_download_is_verified_then_registered_then_done(self):
        with tempfile.TemporaryDirectory() as d:
            z = make_zip(Path(d) / "rock.zip", MEGASCANS_LIKE)
            r = self.bd.start(UID, URL, "Rock Sandstone")
            self.bd.on_browser({"type": "download_started", "request_id": r.id, "name": "rock.zip", "host": "cdn.example"})
            self.assertEqual(r.state, "downloading")
            self.bd.on_browser({"type": "download_complete", "request_id": r.id, "uid": UID, "path": str(z), "bytes": z.stat().st_size})
            self.assertEqual(self.registered_calls[0][1], str(z))
            self.assertEqual(r.state, "registering")
            self.bd.registered(UID)
            self.assertEqual(r.state, "done")
            self.assertEqual([s for s, _ in self.changes][-1], "done")

    def test_bad_downloads_fail_with_a_reason_and_are_never_registered(self):
        BD.FILE_WAIT = 0.3
        verify = lambda p: BD.verify_download(p, 0.3)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            empty = d / "e.zip"
            empty.write_bytes(b"")
            html = d / "page.zip"
            html.write_bytes(b"<html>Access denied</html>")
            damaged = make_zip(d / "dmg.zip", {"a.fbx": b"x" * 5000})
            raw = bytearray(damaged.read_bytes())
            raw[40] ^= 0xFF
            damaged.write_bytes(bytes(raw))
            for path, needle in ((str(d / "missing.zip"), "not there"), (str(empty), "empty"), (str(html), "not a valid zip"),
                                 (str(damaged), "damaged")):
                ok, why = verify(path)
                self.assertFalse(ok, path)
                self.assertIn(needle, why)
            r = self.bd.start(UID, URL, "A")
            self.bd.on_browser({"type": "download_complete", "request_id": r.id, "uid": UID, "path": str(html)})
            self.assertEqual(r.state, "failed")
            self.assertEqual(self.registered_calls, [])

    def test_manual_file_is_the_fallback(self):
        BD.FILE_WAIT = 0.3
        with tempfile.TemporaryDirectory() as d:
            z = make_zip(Path(d) / "mine.zip", MEGASCANS_LIKE)
            r = self.bd.start(UID, URL, "A")
            self.bd.manual_file(r.id, str(z))
            self.assertEqual(self.registered_calls[0][1], str(z))

    def test_silence_from_the_extension_times_out_into_a_clear_instruction(self):
        r = self.bd.start(UID, URL, "A")
        r.updated -= BD.LISTING_WAIT + 1
        self.bd.tick()
        self.assertEqual(r.state, "needs_user")
        self.assertIn("did not answer", r.message)
        self.assertIn("by hand", r.message)

    def tearDown(self):
        BD.FILE_WAIT = self._wait


def chrome_frame(msg: dict) -> bytes:
    b = json.dumps(msg).encode()
    return struct.pack("=I", len(b)) + b


class FrameReaderThread:
    """Reads Chrome-framed messages from a host's stdout on a thread."""

    def __init__(self, stream):
        self.q, self.stream = [], stream
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        try:
            while True:
                h = self.stream.read(4)
                if len(h) < 4:
                    return
                (n,) = struct.unpack("=I", h)
                self.q.append(json.loads(self.stream.read(n)))
        except (OSError, ValueError):
            return

    def wait(self, pred, secs=10):
        end = time.time() + secs
        while time.time() < end:
            for m in list(self.q):
                if pred(m):
                    return m
            time.sleep(0.02)
        return None


class HostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = self.tmp.name
        self.token = P.ensure_token(self.cfg)
        self.got = []
        self.procs = []

    def server(self):
        s = HoudiniBridgeServer(0, self.token, on_browser=self.got.append)
        port = s.start_on_any_port(0)
        P.write_endpoint(port, self.cfg)
        self.addCleanup(s.stop)
        return s

    def host(self):
        env = dict(os.environ, FABBRIDGE_CONFIG_DIR=self.cfg)
        p = subprocess.Popen([sys.executable, str(ROOT / "src" / "fabbridge" / "native_host" / "host.py")], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p, FrameReaderThread(p.stdout)

    def waitfor(self, cond, secs=10):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.02)
        return cond()

    def test_messages_flow_both_ways_through_the_host(self):
        srv = self.server()
        p, out = self.host()
        self.assertIsNotNone(out.wait(lambda m: m["type"] == "app_connected"))
        self.assertTrue(self.waitfor(srv.browser_connected))
        p.stdin.write(chrome_frame({"type": "listing", "uid": UID, "formats": ["FBX"]}))
        p.stdin.flush()
        self.assertTrue(self.waitfor(lambda: any(m.get("type") == "listing" for m in self.got)))
        self.assertTrue(srv.send_browser({"type": "plan", "request_id": "r1", "label": "FBX"}))
        plan = out.wait(lambda m: m["type"] == "plan")
        self.assertEqual((plan["request_id"], plan["label"]), ("r1", "FBX"))

    def test_host_started_before_the_app_queues_and_delivers_when_it_appears(self):
        p, out = self.host()
        self.assertIsNotNone(out.wait(lambda m: m["type"] == "app_unavailable"))
        p.stdin.write(chrome_frame({"type": "listing", "uid": UID}))
        p.stdin.flush()
        time.sleep(0.4)
        self.server()
        self.assertIsNotNone(out.wait(lambda m: m["type"] == "app_connected", 15))
        self.assertTrue(self.waitfor(lambda: any(m.get("type") == "listing" for m in self.got), 10))

    def test_only_known_message_types_pass_and_garbage_is_survived(self):
        srv = self.server()
        p, out = self.host()
        out.wait(lambda m: m["type"] == "app_connected")
        for m in ({"type": "import", "asset": {}}, {"type": "evil"}, {"nope": 1}):
            p.stdin.write(chrome_frame(m))
        p.stdin.write(chrome_frame({"type": "download_complete", "request_id": "r", "path": "C:/x.zip"}))
        p.stdin.flush()
        self.assertTrue(self.waitfor(lambda: any(m.get("type") == "download_complete" for m in self.got)))
        self.assertEqual([m["type"] for m in self.got if not m["type"].startswith("_")], ["download_complete"])
        self.assertEqual(srv.sessions(), [], "a browser link never appears as a Houdini session")

    def test_host_without_the_token_cannot_join(self):
        srv = self.server()
        os.remove(Path(self.cfg) / "bridge_token")
        p, out = self.host()
        self.assertIsNotNone(out.wait(lambda m: m["type"] == "app_unavailable"))
        time.sleep(0.5)
        self.assertFalse(srv.browser_connected())

    def test_closing_chrome_ends_the_host(self):
        self.server()
        p, out = self.host()
        out.wait(lambda m: m["type"] == "app_connected")
        p.stdin.close()
        self.assertTrue(self.waitfor(lambda: p.poll() is not None, 10))


class WholeChainTests(unittest.TestCase):
    """Simulated extension -> real host -> real bridge -> request state machine -> real library -> Houdini payload."""

    def test_download_arrives_in_the_library_as_an_importable_asset_without_visiting_my_library(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            d = Path(d)
            cfg = d / "cfg"
            token = P.ensure_token(cfg)
            lib = Library(d / "lib", Database(d / "db.sqlite"))
            events = []
            bd_holder = {}
            srv = HoudiniBridgeServer(0, token, on_browser=lambda m: (events.append(m), bd_holder["bd"].on_browser(m)))
            port = srv.start_on_any_port(0)
            P.write_endpoint(port, cfg)
            self.addCleanup(srv.stop)

            def register(req, path):
                tmp = d / "x"
                ex = extract_zip(Path(path), tmp)
                row = lib.add_from_directory(ex, req.name, "browser", move=True, listing_url=req.url)
                lib.db.upsert_asset(row["uid"], row["name"], row["origin"], provider="fab", provider_id=req.uid)
                bd_holder["row"] = lib.db.get_asset_by_provider("fab", req.uid)
                bd.registered(req.uid)
            bd = BD.BrowserDownloads(send=srv.send_browser, register=register, open_url=lambda u: True)
            bd_holder["bd"] = bd
            env = dict(os.environ, FABBRIDGE_CONFIG_DIR=str(cfg))
            p = subprocess.Popen([sys.executable, str(ROOT / "src" / "fabbridge" / "native_host" / "host.py")], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
            self.addCleanup(lambda: (p.kill(), p.wait()))
            out = FrameReaderThread(p.stdout)
            self.assertIsNotNone(out.wait(lambda m: m["type"] == "app_connected"))
            end = time.time() + 5
            while not srv.browser_connected() and time.time() < end:
                time.sleep(0.02)

            req = bd.start(UID, URL, "Rock Sandstone")
            opened = out.wait(lambda m: m["type"] == "open_listing")        # the extension is told to open the listing
            self.assertEqual(opened["uid"], UID)
            send = lambda m: (p.stdin.write(chrome_frame(m)), p.stdin.flush())
            send({"type": "listing", "uid": UID, "request_id": req.id, "formats": ["ZBrush", "FBX", "GLB", "USDZ", "GLTF"],
                  "listing_type": "3d-model", "signed_in": True, "can_download": True, "can_acquire": False})
            self.assertIsNotNone(out.wait(lambda m: m["type"] == "read_options"))
            send({"type": "options", "uid": UID, "request_id": req.id, "options": SWORD})
            end = time.time() + 5
            while req.state != "choose" and time.time() < end:
                time.sleep(0.02)
            self.assertEqual(req.state, "choose")
            self.assertIsNone(out.wait(lambda m: m["type"] == "plan", 0.3), "nothing downloads before the user presses Download")
            medium = next(o for o in req.options if o["quality"] == "Medium quality")
            bd.select_option(req.id, medium["key"])
            bd.download_selected(req.id)
            plan = out.wait(lambda m: m["type"] == "plan")
            self.assertEqual((plan["option_key"], plan["option"]["size"]), (medium["key"], "14.57 MB"))
            z = make_zip(d / "Rock_Sandstone_FBX.zip", MEGASCANS_LIKE)
            send({"type": "download_started", "request_id": req.id, "uid": UID, "name": z.name, "host": "cdn.fab.example"})
            send({"type": "download_complete", "request_id": req.id, "uid": UID, "path": str(z), "bytes": z.stat().st_size})
            end = time.time() + 15
            while req.state != "done" and time.time() < end:
                time.sleep(0.05)
                bd.tick()
            self.assertEqual(req.state, "done", (req.state, req.message))
            row = bd_holder["row"]
            self.assertEqual(row["provider"], "fab")
            ok, why = importable(row)
            self.assertTrue(ok, why)
            payload = build_import_payload(row, lib.root)
            self.assertTrue(payload["meshes"] and payload["meshes"][0]["format"] == "fbx")
            self.assertGreaterEqual(len(payload["textures"]), 3)
            self.assertTrue(all(s["ok"] for s in verify_payload(payload)))


if __name__ == "__main__":
    unittest.main()
