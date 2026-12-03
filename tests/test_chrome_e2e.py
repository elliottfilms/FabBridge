"""REAL Chrome + the REAL extension + the REAL native host + the real app-side logic, against a local page that mimics
Fab's listing layout (anonymous Fab pages were inspected to build it: aside panel, "Download" / "Add to My Library"
buttons, "Included formats" aria-labels).

What this proves: FabBridge -> Chrome opens the listing -> the extension reports it -> FabBridge picks the Houdini format ->
the extension presses Download and chooses that format in the page's dialog -> Chrome downloads the file -> the extension
reports the finished path -> FabBridge verifies and registers it -> the asset is a valid Houdini import payload.
What it cannot prove: that fab.com's own signed-in markup matches the mock. That last hop needs your Chrome (see README).

Skipped unless Windows + Chrome are present. It temporarily registers the native-messaging host for the current user and
restores whatever was registered before.
"""
import http.server
import json
import os
import shutil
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
sys.path.insert(0, str(ROOT / "tests"))

from fabbridge import protocol as P
from fabbridge.backend import browser_downloads as BD
from fabbridge.backend.asset_manager.library import Library
from fabbridge.backend.houdini_bridge.payload import build_import_payload, importable, verify_payload
from fabbridge.backend.houdini_bridge.server import HoudiniBridgeServer
from fabbridge.backend.ingest.archives import extract_zip
from fabbridge.database.db import Database
from fabbridge.native_host import install as nh
import winfocus

def _edge():
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES")):
        if base and (Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe").is_file():
            return str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    return None


# Branded Google Chrome (137+) ignores --load-extension, so an unattended test cannot load an unpacked extension into it.
# Edge is Chromium with the same extension, native-messaging and downloads APIs and still honours the flag, so the
# automated test drives Edge; loading the same folder into Chrome by hand is the remaining manual check.
CHROME = _edge()
UID_OWNED = "66f241e5-43fa-47c0-a475-07b2d1391f7e"
UID_NOT_OWNED = "df267342-f013-4d44-a9b7-8148eed754e5"
UID_UNREAL = "487c351c-6100-41de-bc5f-0176d3346b5a"
UID_PAID = "80eabaf1-e19b-4a63-a178-6f15706822aa"
UID_DISCOUNT = "8b55ff8e-9d1c-43d8-9078-6aa03a4ffcd7"
UID_LOGIN = "4fe59fa6-7416-41d6-97bf-3692bdb75d05"
UID_BOTH = "d1777536-668e-47c7-8506-e600d0900eed"
UID_LICENSE = "f186c225-178a-482b-a122-5508a318a4f0"
UID_REAL = "45c88b6a-1609-40e9-85f6-e3b65de9293a"        # the asset whose live panel was captured (Nordic Beach Rock Formation)
FILES = {"Rock/Rock_LOD0.fbx": b"fbx" * 400, "Rock/Textures/Rock_2K_BaseColor.jpg": b"j" * 300,
         "Rock/Textures/Rock_2K_Roughness.jpg": b"j" * 300, "Rock/Textures/Rock_2K_Normal.jpg": b"j" * 300}

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Mock Fab listing</title></head><body>
<nav aria-label="Main site navigation"><a href="/">Fab</a><a href="/library">My Library</a>__SIGNIN__</nav>
<main><aside id="panel"><a href="/sellers/Quixel%20Megascans">Quixel Megascans</a>
<h1>Rock Sandstone</h1>
<nav aria-label="breadcrumb"><ol><li><a href="/category/3d-model">3D</a></li><li><a href="/c/rocks">Rocks &amp; Stones</a></li></ol></nav>
__PRICE__
<div id="actions">__ACTIONS__</div>
<h3>Included formats</h3>__FORMATS__
</aside></main>
<script>
const log = (what) => fetch('/log?what=' + encodeURIComponent(what));
let hasAccess = __OWNED__;
function showDialog() {
  log('clicked Download');
  const d = document.createElement('div'); d.setAttribute('role', 'dialog');
  let h = '<h2>Download</h2>';
  const by = {};
  __OPTIONS__.forEach(o => (by[o[0]] = by[o[0]] || []).push(o));
  for (const f in by) {
    h += '<section><h3>' + f + '</h3>' + by[f].map(o => '<div class="row"><span class="q">' + o[1] + '</span><span class="n">' + o[2]
       + '</span><span class="s">' + o[3] + '</span><button class="get" data-k="' + o[0] + '|' + o[1] + '|' + o[2] + '" aria-label="Download">&#8681;</button></div>').join('') + '</section>';
  }
  d.innerHTML = h + '<button class="cancel" aria-label="Close">Close</button>';
  document.body.appendChild(d);
  d.querySelectorAll('.get').forEach(b => b.onclick = () => { const k = b.dataset.k; log('downloaded ' + k);
    const name = k.split('|')[2];
    const a = document.createElement('a'); a.href = '/files/' + name; a.download = ''; document.body.appendChild(a); a.click(); });
  d.querySelector('.cancel').onclick = () => d.remove();
}
function owned() {
  hasAccess = true;
  document.getElementById('actions').innerHTML = '<button id="dl"><span>Download</span></button>'; bind();
}
function bind() {
  const dl = document.getElementById('dl');
  if (dl) dl.onclick = () => { if (hasAccess) showDialog(); else log('clicked Download (no access yet)'); };
  const acq = document.getElementById('acq');
  if (acq) acq.onclick = () => {
    log('CLICKED Add to My Library');
    if (__LICENSE__) {
      const d = document.createElement('div'); d.setAttribute('role', 'dialog');
      d.innerHTML = '<h4>Choose a license</h4><button class="lic">Personal</button><button class="lic2">Professional</button>';
      document.body.appendChild(d);
      d.querySelectorAll('button').forEach(b => b.onclick = () => { log('USER chose license'); d.remove(); owned(); });
    } else { setTimeout(owned, 300); }
  };
  document.querySelectorAll('.buy').forEach(b => b.onclick = () => log('CLICKED BUY ' + b.textContent));
}
bind();
__SCRIPT__
</script></body></html>"""


DL = '<button id="dl"><span>Download</span></button>'
ACQ = '<button id="acq"><span>Add to My Library</span></button>'
ALL = ["ZBrush", "FBX", "GLB", "USDZ", "GLTF"]
LISTINGS = {
    UID_OWNED: {"price": "<h2>Free</h2>", "actions": DL, "labels": ALL, "options": ALL},                                    # A
    UID_NOT_OWNED: {"price": "<h2>Free</h2>", "actions": ACQ, "labels": ALL, "options": ["FBX", "GLB"], "access": False},    # B
    UID_UNREAL: {"price": "<h2>Free</h2>", "actions": DL, "labels": ["Unreal Engine"], "options": ["Unreal Engine"]},
    UID_PAID: {"price": "<h2>License</h2>", "labels": ["FBX"], "options": ["FBX"], "access": False,                         # C (real Fab markup)
               "actions": '<button class="buy"><span>Select a License</span><span>(From £12.88 to £23.04)</span></button>'
                          '<button class="buy"><span>Buy now</span></button><button class="buy"><span>Add to cart</span></button>'},
    UID_DISCOUNT: {"price": "<h2>Free</h2><s>£9.99</s><span>100% off sale</span>", "actions": ACQ, "labels": ALL, "options": ALL, "access": False},
    UID_LOGIN: {"price": "<h2>Free</h2>", "actions": DL + ACQ, "labels": ALL, "options": ALL, "signed_in": False},
    UID_BOTH: {"price": "<h2>Free</h2>", "actions": DL + ACQ, "labels": ALL, "options": ["FBX", "GLB"], "access": False},    # unclear
    UID_LICENSE: {"price": "<h2>Free</h2>", "actions": ACQ, "labels": ALL, "options": ["FBX", "GLB"], "access": False, "license": True},
}


SIZES = [("Raw", "354.11 MB"), ("High quality", "58.09 MB"), ("Medium quality", "14.57 MB"), ("Low quality", "1.74 MB")]


def rows_for(formats):
    """What Fab's dialog lists for each format: an original plus converted quality levels, each with its own file name and size."""
    return [[f, q, f"Rock_{f.replace(' ', '')}_{q.split()[0]}.zip", sz] for f in formats for q, sz in SIZES]


def real_layout_page() -> str:
    """A listing page whose right-hand column is the structure captured from the real fab.com: plain divs (no <aside> / <main>),
    no single Download button, every file its own row with its own "Download FBX asset" button. See tests/fixtures."""
    from fab_outline import to_html
    body = to_html((ROOT / "tests" / "fixtures" / "fab_panel_nordic_beach.txt").read_text(encoding="utf-8"))
    return ("<!doctype html><meta charset=utf-8><title>Real-layout listing</title><nav aria-label='Main site navigation'><a href='/'>Fab</a></nav>"
            f"<div id='col'>{body}</div><script>"
            "const log=(w)=>fetch('/log?what='+encodeURIComponent(w));"
            "document.querySelectorAll('button[aria-label^=Download]').forEach(b=>b.onclick=()=>{"
            "const li=b.closest('li'); const name=[...li.querySelectorAll('div')].map(d=>d.firstChild&&d.firstChild.nodeType==3?d.firstChild.nodeValue.trim():'')"
            ".find(t=>/\.(zip|glb|usdz)$/i.test(t)); log('downloaded '+b.getAttribute('aria-label')+' | '+name);"
            "const a=document.createElement('a');a.href='/files/'+name;a.download='';document.body.appendChild(a);a.click();});"
            "</script>")


def fmt_html(labels):
    return "".join(f'<div aria-label="Listing Rock Sandstone includes the {l} format"><span>{l.lower()}</span></div>' for l in labels)


class MockFab(http.server.ThreadingHTTPServer):
    def __init__(self):
        self.log: list[str] = []
        self.files_served: list[str] = []
        self.zip_bytes = b""
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path, _, q = self.path.partition("?")
                if path == "/log":
                    outer.log.append(__import__("urllib.parse").parse.unquote(q.split("what=", 1)[1]))
                    self.send_response(204)
                    self.end_headers()
                    return
                if path.startswith("/files/"):
                    outer.log.append("download " + path)
                    outer.files_served.append(path.rsplit("/", 1)[1])
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", f'attachment; filename="{path.rsplit("/", 1)[1]}"')
                    self.send_header("Content-Length", str(len(outer.zip_bytes)))
                    self.end_headers()
                    self.wfile.write(outer.zip_bytes)
                    return
                if path.startswith("/listings/") and path.rsplit("/", 1)[1] == UID_REAL:
                    body = real_layout_page().encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path.startswith("/listings/"):
                    uid = path.rsplit("/", 1)[1]
                    cfg = LISTINGS.get(uid, LISTINGS[UID_OWNED])
                    html = (PAGE.replace("__SIGNIN__", "" if cfg.get("signed_in", True) else "<button>Sign in</button>")
                            .replace("__PRICE__", cfg["price"]).replace("__ACTIONS__", cfg["actions"])
                            .replace("__FORMATS__", fmt_html(cfg["labels"])).replace("__OPTIONS__", json.dumps(rows_for(cfg["options"])))
                            .replace("__OWNED__", "true" if cfg.get("access", True) else "false")
                            .replace("__LICENSE__", "true" if cfg.get("license") else "false").replace("__SCRIPT__", cfg.get("script", "")))
                    body = html.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()
        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


@unittest.skipUnless(sys.platform == "win32" and CHROME, "needs Windows and a Chromium browser (Edge)")
class ChromeEndToEnd(unittest.TestCase):
    headed = False

    @classmethod
    def setUpClass(cls):
        d = cls.d = Path(tempfile.mkdtemp(prefix="fb_e2e_"))
        cls.prev_reg = {k: nh.registered(k) for k in (nh.REG_KEY, nh.EDGE_KEY)}
        # extension copy for the mock origin: same code, plus 127.0.0.1 in the match patterns
        ext = d / "ext"
        shutil.copytree(ROOT / "chrome-extension", ext)
        m = json.loads((ext / "manifest.json").read_text(encoding="utf-8"))
        m["host_permissions"].append("http://127.0.0.1/*")
        m["content_scripts"][0]["matches"].append("http://127.0.0.1/listings/*")
        (ext / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        bg = (ext / "background.js").read_text(encoding="utf-8")
        bg = bg.replace(r"/^https:\/\/www\.fab\.com\/listings\//", r"/^http:\/\/127\.0\.0\.1:\d+\/listings\//")
        bg = bg.replace('url: "https://www.fab.com/listings/" + m.uid + "*"', 'url: "http://127.0.0.1/listings/" + m.uid + "*"')
        bg = bg.replace("const MIN_GAP_MS = 15 * 1000;", "const MIN_GAP_MS = 0;").replace("const NO_DOWNLOAD_MS = 45 * 1000;", "const NO_DOWNLOAD_MS = 5 * 1000;")        # the 15 s politeness gap is for real Fab
        (ext / "background.js").write_text(bg, encoding="utf-8")
        # app side
        cls.cfg = d / "cfg"
        cls.token = P.ensure_token(cls.cfg)
        cls.lib = Library(d / "lib", Database(d / "db.sqlite"))
        cls.rows = {}
        cls.mock = MockFab()
        z = d / "payload.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for n, data in FILES.items():
                zf.writestr(n, data)
        cls.mock.zip_bytes = z.read_bytes()
        if os.environ.get("FABBRIDGE_E2E_ZIP"):                       # use a real asset package instead of the synthetic one
            cls.mock.zip_bytes = Path(os.environ["FABBRIDGE_E2E_ZIP"]).read_bytes()

        def register(req, path):
            ex = extract_zip(Path(path), d / f"x_{req.id}")
            row = cls.lib.add_from_directory(ex, req.name, "browser", move=True, listing_url=req.url)
            cls.lib.db.upsert_asset(row["uid"], row["name"], row["origin"], provider="fab", provider_id=req.uid)
            cls.rows[req.uid] = cls.lib.db.get_asset_by_provider("fab", req.uid)
            cls.bd.registered(req.uid)
        cls.events = []
        cls.srv = HoudiniBridgeServer(0, cls.token, on_browser=lambda m: (cls.events.append(m), cls.bd.on_browser(m)))
        cls.port = cls.srv.start_on_any_port(0)
        P.write_endpoint(cls.port, cls.cfg)
        cls.bd = BD.BrowserDownloads(send=cls.srv.send_browser, register=register, open_url=lambda u: False)
        # native host registration (restored in tearDownClass)
        nh.write_files(d / "native")
        for key in (nh.REG_KEY, nh.EDGE_KEY):
            r = subprocess.run(["reg", "add", key, "/ve", "/t", "REG_SZ", "/d", str(d / "native" / f"{nh.HOST_NAME}.json"), "/f"],
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
        # Chrome with its own profile, downloads going to a folder we control
        prof = d / "profile"
        (prof / "Default").mkdir(parents=True)
        cls.dl = d / "downloads"
        cls.dl.mkdir()
        (prof / "Default" / "Preferences").write_text(json.dumps({"download": {"default_directory": str(cls.dl), "prompt_for_download": False},
                                                                  "profile": {"default_content_setting_values": {}}}), encoding="utf-8")
        env = dict(os.environ, FABBRIDGE_CONFIG_DIR=str(cls.cfg))
        cls.chrome = subprocess.Popen(
            [CHROME, *(["--start-minimized"] if cls.headed else ["--headless=new"]), "--no-first-run", "--no-default-browser-check", "--disable-gpu", f"--user-data-dir={prof}",
             f"--load-extension={ext}", "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        end = time.time() + 40
        while not cls.srv.browser_connected() and time.time() < end:
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.chrome.kill()
            cls.chrome.wait(10)
        except Exception:
            pass
        cls.srv.stop()
        for key, prev in cls.prev_reg.items():
            if prev:
                subprocess.run(["reg", "add", key, "/ve", "/t", "REG_SZ", "/d", prev, "/f"], capture_output=True)
            else:
                subprocess.run(["reg", "delete", key, "/f"], capture_output=True)
        time.sleep(1)
        shutil.rmtree(cls.d, ignore_errors=True)

    def setUp(self):
        for r in list(self.bd.requests.values()):                 # nothing left over from the previous scenario
            if r.active:
                self.bd.cancel(r.id)
        self.bd.requests.clear()
        self.bd.ask = lambda r: None

    def wait(self, cond, secs=60):
        end = time.time() + secs
        while time.time() < end and not cond():
            self.bd.tick()
            time.sleep(0.1)
        return cond()

    def test_01_extension_and_host_are_connected_to_the_app(self):
        self.assertTrue(self.srv.browser_connected(), "Chrome never connected through the native host (extension not loaded?)")

    def test_02_owned_listing_offers_every_option_and_downloads_only_the_chosen_one(self):
        self.assertTrue(self.srv.browser_connected())
        url = f"{self.mock.base}/listings/{UID_OWNED}"
        req = self.bd.start(UID_OWNED, url, "Rock Sandstone", price=0.0, discounted=False)
        self.assertTrue(self.wait(lambda: req.state in ("choose", "failed"), 90), (req.state, req.message, self.mock.log, req.history[-4:]))
        self.assertEqual(req.state, "choose", (req.message, self.mock.log))
        # reading the panel downloaded nothing and pressed nothing inside it
        self.assertEqual(self.mock.files_served, [])
        self.assertFalse([l for l in self.mock.log if l.startswith("downloaded")])
        fbx = {o["quality"]: o for o in req.options if o["format"] == "FBX"}
        self.assertEqual({q: o["size"] for q, o in fbx.items()},
                         {"Raw": "354.11 MB", "High quality": "58.09 MB", "Medium quality": "14.57 MB", "Low quality": "1.74 MB"})
        self.assertEqual(fbx["High quality"]["filename"], "Rock_FBX_High.zip")
        self.assertTrue(fbx["Raw"]["original"])
        self.assertEqual(self.bd.selected(req)["format"], "FBX")                  # preselected, not ZBrush / GLB
        self.assertEqual(self.bd.selected(req)["quality"], "High quality")
        self.assertFalse(next(o for o in req.options if o["format"] == "ZBrush")["usable"])
        # the user picks Medium in FabBridge
        self.bd.select_option(req.id, fbx["Medium quality"]["key"])
        self.bd.download_selected(req.id)
        self.assertTrue(self.wait(lambda: req.state in ("done", "failed"), 90), (req.state, req.message, self.mock.log))
        self.assertEqual(req.state, "done", (req.message, self.mock.log))
        self.assertEqual([l for l in self.mock.log if l.startswith("downloaded")], ["downloaded FBX|Medium quality|Rock_FBX_Medium.zip"])
        self.assertEqual(self.mock.files_served, ["Rock_FBX_Medium.zip"], "no other quality may be downloaded")
        self.assertFalse([l for l in self.mock.log if "Add to My Library" in l], "must never press Add to My Library")
        self.assertIs(req.tab_visible, False, "the listing must open in a BACKGROUND tab (the user stays in FabBridge)")
        saved = list(self.dl.glob("*.zip"))
        self.assertEqual([f.name for f in saved], ["Rock_FBX_Medium.zip"])
        self.assertEqual(Path(req.path).resolve(), saved[0].resolve())
        row = self.rows[UID_OWNED]
        ok, why = importable(row)
        self.assertTrue(ok, why)
        payload = build_import_payload(row, self.lib.root)
        self.assertEqual(payload["meshes"][0]["format"], "fbx")
        self.assertGreaterEqual(len(payload["textures"]), 3)
        self.assertTrue(all(s["ok"] for s in verify_payload(payload)), verify_payload(payload))
        if os.environ.get("FABBRIDGE_E2E_KEEP"):                      # leave the library for the Houdini hop (tests/hython/test_library_import.py)
            keep = Path(os.environ["FABBRIDGE_E2E_KEEP"])
            shutil.rmtree(keep, ignore_errors=True)
            self.lib.db._conn.commit()
            shutil.copytree(self.lib.root, keep / "library")

    # helpers ---------------------------------------------------------------------------------------------------------
    answers = []

    def run_listing(self, uid, name, price=0.0, discounted=False, answer=True, secs=90, quality="Medium quality", fmt=None, choose=True):
        self.mock.log.clear()
        self.mock.files_served.clear()
        for f in self.dl.glob("*"):
            f.unlink()
        asked = []
        self.bd.ask = lambda r: (asked.append(r.id), self.bd.confirm_acquire(r.id, answer))
        req = self.bd.start(uid, f"{self.mock.base}/listings/{uid}", name, price=price, discounted=discounted)
        self.wait(lambda: req.state in ("choose", "done", "failed"), secs)
        if req.state == "choose" and choose:                      # what the user does in FabBridge's panel
            if fmt:
                self.bd.select_format(req.id, fmt)
            o = next(x for x in req.options if x["format"] == (fmt or self.bd.selected(req)["format"]) and x["quality"] == quality)
            self.bd.select_option(req.id, o["key"])
            self.bd.download_selected(req.id)
            self.wait(lambda: req.state in ("done", "failed"), secs)
        return req, asked

    def test_02b_two_assets_download_at_the_same_time_each_its_own_chosen_file(self):
        self.mock.log.clear()
        self.mock.files_served.clear()
        for f in self.dl.glob("*"):
            f.unlink()
        U2 = "77f241e5-43fa-47c0-a475-07b2d1391f7e"                            # an unknown id is served with the owned layout
        a = self.bd.start(UID_OWNED, f"{self.mock.base}/listings/{UID_OWNED}", "Rock A", price=0.0, discounted=False)
        b = self.bd.start(U2, f"{self.mock.base}/listings/{U2}", "Rock B2", price=0.0, discounted=False)
        self.assertTrue(self.wait(lambda: a.state == "choose" and b.state == "choose", 120), (a.state, b.state, a.message, b.message))
        for r, q in ((a, "High quality"), (b, "Low quality")):
            o = next(x for x in r.options if x["format"] == "FBX" and x["quality"] == q)
            self.bd.select_option(r.id, o["key"])
            self.bd.download_selected(r.id)
        self.assertTrue(self.wait(lambda: a.state in ("done", "failed") and b.state in ("done", "failed"), 180), (a.state, b.state, a.message, b.message))
        self.assertEqual((a.state, b.state), ("done", "done"), (a.message, b.message, self.mock.log))
        got = sorted(l for l in self.mock.log if l.startswith("downloaded"))
        self.assertEqual(got, ["downloaded FBX|High quality|Rock_FBX_High.zip", "downloaded FBX|Low quality|Rock_FBX_Low.zip"])
        self.assertIn("High", Path(a.path).name)
        self.assertIn("Low", Path(b.path).name)

    def test_03_B_free_not_in_library_asks_then_adds_then_downloads_automatically(self):
        req, asked = self.run_listing(UID_NOT_OWNED, "Rock B")
        self.assertEqual(len(asked), 1, "the user must be asked exactly once")
        self.assertEqual(req.state, "done", (req.message, self.mock.log, req.history[-5:]))
        self.assertEqual(self.mock.log.count("CLICKED Add to My Library"), 1)
        got = [l for l in self.mock.log if l.startswith("downloaded")]
        self.assertEqual(got, ["downloaded FBX|Medium quality|Rock_FBX_Medium.zip"])
        self.assertLess(self.mock.log.index("CLICKED Add to My Library"), self.mock.log.index(got[0]))
        self.assertTrue(any("Adding the free asset" in m for _, _, m in req.history))
        self.assertTrue(any(s == "needs_confirm" for _, s, _ in req.history))

    def test_04_B_declining_adds_nothing_and_downloads_nothing(self):
        req, asked = self.run_listing(UID_NOT_OWNED, "Rock B no", answer=False, secs=60)
        self.assertEqual(req.state, "failed")
        self.assertIn("you declined", req.message)
        time.sleep(1)
        self.assertEqual([l for l in self.mock.log if "CLICKED" in l or "download" in l], [])

    def test_05_C_paid_asset_never_purchases(self):
        req, asked = self.run_listing(UID_PAID, "Paid castle", price=13.99, discounted=False, secs=60)
        self.assertEqual(req.state, "failed")
        self.assertEqual(req.message.rstrip("."), "Paid asset — purchase not supported by FabBridge")
        time.sleep(1)
        self.assertEqual(asked, [])
        self.assertEqual([l for l in self.mock.log if "BUY" in l or "Add to My Library" in l or "download" in l.lower()], [])

    def test_06_free_looking_but_discounted_is_not_treated_as_free(self):
        req, asked = self.run_listing(UID_DISCOUNT, "Discounted", price=0.0, discounted=False, secs=60)
        self.assertEqual(req.state, "failed")
        self.assertIn("Paid asset", req.message)
        self.assertEqual(asked, [])
        self.assertFalse([l for l in self.mock.log if "CLICKED" in l])

    def test_07_catalogue_price_must_agree_with_the_page(self):
        req, asked = self.run_listing(UID_NOT_OWNED, "Says free, catalogue says paid", price=13.99, secs=60)
        self.assertEqual(req.state, "failed")
        self.assertIn("catalogue lists price 13.99", req.message)
        self.assertEqual(asked, [])
        self.assertFalse([l for l in self.mock.log if "CLICKED" in l])

    def test_08_unknown_catalogue_price_is_never_assumed_free(self):
        req, asked = self.run_listing(UID_NOT_OWNED, "Unknown price", price=None, discounted=None, secs=60)
        self.assertEqual(req.state, "failed")
        self.assertEqual(asked, [])
        self.assertFalse([l for l in self.mock.log if "CLICKED" in l])

    def test_09_signed_out_asks_the_user_to_sign_in_and_does_nothing_else(self):
        self.mock.log.clear()
        req = self.bd.start(UID_LOGIN, f"{self.mock.base}/listings/{UID_LOGIN}", "Signed out", price=0.0, discounted=False)
        self.assertTrue(self.wait(lambda: req.state == "needs_user", 60), (req.state, req.history))
        self.assertEqual(req.needs, "sign_in")
        self.assertFalse([l for l in self.mock.log if "CLICKED" in l])
        self.bd.cancel(req.id)

    def test_10_a_license_question_is_left_to_the_user(self):
        self.mock.log.clear()
        asked = []
        self.bd.ask = lambda r: (asked.append(r.id), self.bd.confirm_acquire(r.id, True))
        req = self.bd.start(UID_LICENSE, f"{self.mock.base}/listings/{UID_LICENSE}", "License", price=0.0, discounted=False)
        self.assertTrue(self.wait(lambda: any(n == "acquire_dialog" for n in [req.needs]) or req.state == "needs_user", 60), (req.state, req.history))
        self.assertEqual(req.needs, "acquire_dialog")
        self.assertNotIn("USER chose license", self.mock.log, "the extension must not pick a license for the user")
        self.bd.cancel(req.id)

    def test_11_both_buttons_read_options_first_then_ask_before_adding(self):
        asked = []
        req, asked = self.run_listing(UID_BOTH, "Ambiguous", price=0.0, discounted=False, secs=120)
        self.assertEqual(req.state, "done", (req.state, req.message, self.mock.log, [(s, m[:60]) for _, s, m in req.history]))
        self.assertEqual(len(asked), 1)
        self.assertLess(self.mock.log.index("clicked Download (no access yet)"), self.mock.log.index("CLICKED Add to My Library"))
        self.assertEqual([l for l in self.mock.log if l.startswith("downloaded")], ["downloaded FBX|Medium quality|Rock_FBX_Medium.zip"])

    def test_13_real_fab_layout_without_a_download_button_is_read_and_the_chosen_file_downloaded(self):
        """The failure seen on real Fab: "no recognisable Download / Add to Library / price on the page"."""
        self.mock.log.clear()
        self.mock.files_served.clear()
        for f in self.dl.glob("*"):
            f.unlink()
        req = self.bd.start(UID_REAL, f"{self.mock.base}/listings/{UID_REAL}", "Nordic Beach Rock Formation", price=0.0, discounted=False)
        self.assertTrue(self.wait(lambda: req.state in ("choose", "failed"), 90), (req.state, req.message, req.history[-4:]))
        self.assertEqual(req.state, "choose", (req.message, self.mock.log))
        self.assertEqual(len(req.options), 22)
        self.assertEqual(self.mock.files_served, [], "reading downloads nothing")
        fbx = {o["quality"]: o for o in req.options if o["format"] == "FBX"}
        self.assertEqual({q: o["size"] for q, o in fbx.items()},
                         {"Raw": "442.61 MB", "High quality": "68.33 MB", "Medium quality": "15.94 MB", "Low quality": "3.82 MB"})
        self.assertEqual(self.bd.selected(req)["quality"], "High quality")
        self.bd.select_option(req.id, fbx["Medium quality"]["key"])
        self.bd.download_selected(req.id)
        self.assertTrue(self.wait(lambda: req.state in ("done", "failed"), 90), (req.state, req.message, self.mock.log))
        self.assertEqual(self.mock.files_served, ["nordic_beach_rock_formation_vjvicjgva_mid.zip"], "only the chosen file")
        self.assertEqual([l for l in self.mock.log if l.startswith("downloaded")],
                         ["downloaded Download FBX asset | nordic_beach_rock_formation_vjvicjgva_mid.zip"])

    def test_12_unreal_only_listing_is_refused_and_nothing_downloads(self):
        self.mock.log.clear()
        self.mock.files_served.clear()
        req = self.bd.start(UID_UNREAL, f"{self.mock.base}/listings/{UID_UNREAL}", "UE Pack", price=0.0, discounted=False)
        self.assertTrue(self.wait(lambda: req.state in ("done", "failed"), 60), (req.state, req.history))
        self.assertEqual(req.state, "failed")
        self.assertIn("Nothing to download for Houdini", req.message)
        self.assertEqual(self.mock.files_served, [])




@unittest.skipUnless(sys.platform == "win32" and CHROME, "needs Windows and a Chromium browser (Edge)")
class BrowserStaysInTheBackground(ChromeEndToEnd):
    """The same flows with a VISIBLE (but minimised) browser, watching which program owns the Windows foreground.
    FabBridge (or whatever the user is doing) must stay in front; the browser must never become the foreground window."""
    headed = True

    def foreground_scenario(self, run):
        base = winfocus.settle_background(self.chrome.pid)
        tree = winfocus.process_tree(self.chrome.pid)
        self.assertNotIn(base.get("pid"), tree, "test setup: the browser must not already be in front")
        with winfocus.ForegroundWatch() as w:
            result = run()
            time.sleep(1.5)
        tree = winfocus.process_tree(self.chrome.pid)
        stolen = [(f["cls"], f["title"][:50]) for f in w.seen[1:] if f["pid"] in tree]
        self.assertEqual(stolen, [], f"the browser took the foreground: {stolen}")
        return result

    def test_a_owned_download_runs_without_the_browser_ever_coming_forward(self):
        req, _ = self.foreground_scenario(lambda: self.run_listing(UID_OWNED, "Owned", secs=90))
        self.assertEqual(req.state, "done", (req.message, req.history[-4:]))
        self.assertIs(req.tab_visible, False)

    def test_b_adding_a_free_asset_after_confirmation_stays_in_the_background(self):
        req, asked = self.foreground_scenario(lambda: self.run_listing(UID_NOT_OWNED, "Free B", secs=90))
        self.assertEqual((req.state, len(asked)), ("done", 1), (req.message, req.history[-4:]))

    def test_c_things_that_need_the_user_are_reported_not_forced_forward(self):
        def run():
            req = self.bd.start(UID_LOGIN, f"{self.mock.base}/listings/{UID_LOGIN}", "Signed out", price=0.0, discounted=False)
            self.wait(lambda: req.state == "needs_user", 60)
            time.sleep(2)
            return req
        req = self.foreground_scenario(run)
        self.assertEqual((req.state, req.needs), ("needs_user", "sign_in"))

    def test_d_paid_asset_is_refused_in_the_background(self):
        req, _ = self.foreground_scenario(lambda: self.run_listing(UID_PAID, "Paid", price=13.99, secs=60))
        self.assertEqual(req.state, "failed")
        self.assertEqual([l for l in self.mock.log if "BUY" in l], [])

    def test_e_show_in_chrome_is_the_only_thing_that_brings_it_forward(self):
        req = self.bd.start(UID_LOGIN, f"{self.mock.base}/listings/{UID_LOGIN}", "Signed out", price=0.0, discounted=False)
        self.wait(lambda: req.state == "needs_user", 60)
        winfocus.settle_background(self.chrome.pid)
        tree = winfocus.process_tree(self.chrome.pid)
        self.bd.focus(req.id)                                                     # the user pressed "Show in Chrome"
        deadline = time.time() + 6
        while time.time() < deadline and winfocus.foreground().get("pid") not in tree:
            time.sleep(0.1)
        self.assertIn(winfocus.foreground().get("pid"), tree, "an explicit Show in Chrome should bring the tab forward")
        winfocus.minimize(winfocus.windows_of(tree))
        self.bd.cancel(req.id)


for _n in [n for n in dir(ChromeEndToEnd) if n.startswith("test_")]:       # the inherited headless scenarios run in their own class
    setattr(BrowserStaysInTheBackground, _n, None)


if __name__ == "__main__" and False:
    pass


if __name__ == "__main__":
    unittest.main()
