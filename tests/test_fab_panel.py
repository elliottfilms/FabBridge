"""The Fab download-panel reader (chrome-extension/fabpage.js) against several different panel layouts, run in a real
(headless Edge/Chrome) DOM. Layouts differ on purpose: the reader must not depend on one markup."""
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "src"))
FABPAGE = (ROOT / "chrome-extension" / "fabpage.js").read_text(encoding="utf-8")


def browser():
    import os
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"), os.environ.get("LOCALAPPDATA")):
        for rel in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            if base and (Path(base) / rel).is_file():
                return str(Path(base) / rel)
    return shutil.which("msedge") or shutil.which("chrome")


SWORD = [("FBX", [("Raw", "Sword_Raw_FBX.zip", "354.11 MB"), ("High quality", "Sword_High_FBX.zip", "58.09 MB"),
                  ("Medium quality", "Sword_Medium_FBX.zip", "14.57 MB"), ("Low quality", "Sword_Low_FBX.zip", "1.74 MB")]),
         ("Unreal Engine", [("High quality", "Sword_UE.zip", "120.4 MB")]),
         ("ZBrush", [("Raw", "Sword_ZB.zip", "2.1 GB")])]

DL = '<svg width="16" height="16"><path d="M0 0"/></svg>'


def layout_sections():          # headings + rows: label, filename, size, icon button
    h = "<div role='dialog' aria-label='Download'><h2>Download</h2>"
    for fmt, rows in SWORD:
        h += f"<section><h3>{fmt}</h3>"
        for q, f, s in rows:
            h += f"<div class='row'><div><div>{q}</div><div>{f}</div></div><span>{s}</span><button aria-label='Download {f}'>{DL}</button></div>"
        h += "</section>"
    return h + "</div>"


def layout_table():             # a table; format as a heading row; button with text
    h = "<div role='dialog'><table>"
    for fmt, rows in SWORD:
        h += f"<tr><th colspan=3>{fmt}</th></tr>"
        for q, f, s in rows:
            h += f"<tr><td>{q}</td><td>{f}</td><td>{s}</td><td><a href='#x' download='{f}'>Download</a></td></tr>"
    return h + "</table></div>"


def layout_accordion():         # format summary + rows that are themselves buttons
    h = "<div role='dialog'>"
    for fmt, rows in SWORD:
        h += f"<details open><summary>{fmt}</summary>"
        for q, f, s in rows:
            h += f"<button class='opt' title='{f}'><span>{q}</span><small>{s}</small></button>"
        h += "</details>"
    return h + "</div>"


def layout_tabs():              # tabs choose the format; one list is visible
    h = "<div role='dialog'><div role='tablist'><button role='tab' aria-selected='true'>FBX</button><button role='tab'>GLB</button></div><ul>"
    for q, f, s in SWORD[0][1]:
        h += f"<li><span>{q}</span> <span>{s}</span> <em>{f}</em> <button>Download</button></li>"
    return h + "</ul></div>"


HARNESS = """<!doctype html><meta charset=utf-8><body>%s<script>%s</script><script>
const post = (o) => fetch('http://127.0.0.1:%d/r', {method: 'POST', mode: 'no-cors', body: JSON.stringify(o)});
try {
  const P = globalThis.FabPage;
  const root = document.querySelector('[role=dialog]') || document.body;
  const opts = P.readOptions(root).map(o => { const {control, ...r} = o; r.hasControl = !!control; r.controlText = control ? (control.getAttribute('aria-label')||control.textContent||'').trim().slice(0,40) : ''; return r; });
  post({opts, busy: P.panelBusy(root, opts.length), cls: P.classify(document), phase: P.pageState(document).phase});
} catch (e) { post({error: String(e && e.stack || e)}); }
</script>"""


class _Catch(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


def run(html: str) -> dict:
    exe = browser()
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Catch)
    srv.body = None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            f = Path(d) / "p.html"
            f.write_text(HARNESS % (html, FABPAGE, srv.server_address[1]), encoding="utf-8")
            p = subprocess.Popen([exe, "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={d}/u", f.as_uri()],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            end = time.time() + 40
            while srv.body is None and time.time() < end:
                time.sleep(0.05)
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            p.wait(10)
            time.sleep(0.3)                                  # let the browser release the profile folder
    finally:
        srv.shutdown()
        srv.server_close()
    assert srv.body, "the page never reported"
    res = json.loads(srv.body)
    assert "error" not in res, res["error"]
    return res


@unittest.skipUnless(browser(), "no Chromium browser installed")
class PanelReader(unittest.TestCase):
    def check_sword(self, res, formats=("FBX", "Unreal Engine", "ZBrush")):
        by = {}
        for o in res["opts"]:
            by.setdefault(o["format"], []).append(o)
        fbx = by.get("FBX", [])
        self.assertEqual([(o["quality"], o["size"], o["size_bytes"]) for o in fbx],
                         [("Raw", "354.11 MB", 354110000), ("High quality", "58.09 MB", 58090000),
                          ("Medium quality", "14.57 MB", 14570000), ("Low quality", "1.74 MB", 1740000)], fbx)
        self.assertEqual([o["original"] for o in fbx], [True, False, False, False])
        self.assertTrue(all(o["availability"] == "available" and o["hasControl"] for o in fbx))
        for f in formats:
            self.assertIn(f, by)
        self.assertEqual(len({o["key"] for o in res["opts"]}), len(res["opts"]), "every option needs a unique key")
        return by

    def test_sections_with_headings_and_icon_buttons(self):
        res = run(layout_sections())
        by = self.check_sword(res)
        self.assertEqual([o["filename"] for o in by["FBX"]], ["Sword_Raw_FBX.zip", "Sword_High_FBX.zip", "Sword_Medium_FBX.zip", "Sword_Low_FBX.zip"])
        self.assertIn("Sword_High_FBX.zip", by["FBX"][1]["controlText"], "the control must belong to its own row")
        self.assertEqual(len(res["opts"]), 6)

    def test_table_layout(self):
        res = run(layout_table())
        by = self.check_sword(res)
        self.assertEqual(by["FBX"][2]["filename"], "Sword_Medium_FBX.zip")

    def test_rows_that_are_buttons_in_details_sections(self):
        res = run(layout_accordion())
        by = self.check_sword(res)
        self.assertEqual(by["FBX"][1]["filename"], "Sword_High_FBX.zip")        # found from the button's title attribute

    def test_format_from_the_selected_tab(self):
        res = run(layout_tabs())
        self.assertEqual({o["format"] for o in res["opts"]}, {"FBX"})
        self.assertEqual(len(res["opts"]), 4)

    def test_missing_size_label_and_filename_are_tolerated(self):
        html = "<div role=dialog><h3>FBX</h3><div><span>High quality</span><span>58.09 MB</span><button>Download</button></div>" \
               "<div><span>58.09 MB</span><button>Download</button></div></div>"
        res = run(html)
        self.assertEqual(len(res["opts"]), 2)
        self.assertEqual(res["opts"][0]["quality"], "High quality")
        self.assertEqual(res["opts"][0]["filename"], "")
        self.assertEqual(len({o["key"] for o in res["opts"]}), 2)               # identical-looking rows still get distinct keys

    def test_disabled_and_expired_options_are_flagged_not_available(self):
        html = "<div role=dialog><h3>FBX</h3><div><span>Raw</span><span>1.00 GB</span><button disabled>Download</button></div>" \
               "<div><span>High</span><span>1.00 MB</span><span>Link expired</span><button>Download</button></div></div>"
        res = run(html)
        self.assertEqual([o["availability"] for o in res["opts"]], ["unavailable", "unavailable"])

    def test_loading_panel_reports_busy_and_no_options(self):
        res = run("<div role=dialog><div role=progressbar></div><p>Loading…</p></div>")
        self.assertEqual(res["opts"], [])
        self.assertTrue(res["busy"])

    def test_duplicate_filenames_get_distinct_keys(self):
        html = "<div role=dialog><h3>FBX</h3>" + "".join(
            f"<div><span>High quality</span><em>a.zip</em><span>5.00 MB</span><button>Download</button></div>" for _ in range(2)) + "</div>"
        res = run(html)
        self.assertEqual(len({o["key"] for o in res["opts"]}), 2)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(browser(), "no Chromium browser installed")
class RealFabPanel(unittest.TestCase):
    """The structure captured from the REAL fab.com download panel (Nordic Beach Rock Formation, a Quixel Megascans asset) by the
    extension's own diagnostic, rebuilt as HTML. Everything the page showed that is not in the capture (CSS, scripts) is absent."""

    @classmethod
    def setUpClass(cls):
        from fab_outline import to_html
        text = (ROOT / "tests" / "fixtures" / "fab_panel_nordic_beach.txt").read_text(encoding="utf-8")
        cls.res = run("<div role='dialog'>" + to_html(text) + "</div>")
        cls.opts = cls.res["opts"]

    def of(self, fmt):
        return [(o["quality"], o["size"], o["filename"]) for o in self.opts if o["format"] == fmt and "_ue_" not in o["filename"]]

    def test_every_row_is_found_with_its_own_control(self):
        self.assertEqual(len(self.opts), 22)
        self.assertTrue(all(o["hasControl"] and o["availability"] == "available" for o in self.opts))
        self.assertEqual(len({o["key"] for o in self.opts}), 22)

    def test_fbx_has_raw_high_medium_low_with_real_sizes_and_names(self):
        self.assertEqual(self.of("FBX"), [("Raw", "442.61 MB", "nordic_beach_rock_formation_vjvicjgva_raw.zip"),
                                          ("High quality", "68.33 MB", "nordic_beach_rock_formation_vjvicjgva_high.zip"),
                                          ("Medium quality", "15.94 MB", "nordic_beach_rock_formation_vjvicjgva_mid.zip"),
                                          ("Low quality", "3.82 MB", "nordic_beach_rock_formation_vjvicjgva_low.zip")])

    def test_converted_files_take_the_format_of_their_own_row_not_the_section(self):
        self.assertEqual([q for q, _, _ in self.of("GLB")], ["Raw", "High quality", "Medium quality", "Low quality"])
        self.assertEqual([q for q, _, _ in self.of("USDZ")], ["Raw", "High quality", "Medium quality", "Low quality"])
        self.assertFalse([o for o in self.opts if o["format"] == "Converted Files"])

    def test_the_unreal_flavoured_gltf_is_flagged(self):
        ue = [o for o in self.opts if o["format"] == "GLTF" and "_ue_" in o["filename"]]
        self.assertEqual(len(ue), 4)
        self.assertTrue(all(o["unreal"] for o in ue))
        self.assertFalse([o for o in self.opts if o["unreal"] and "_ue_" not in o["filename"]])

    def test_zbrush_and_additional_files_are_identified_so_they_can_be_refused(self):
        self.assertEqual([o["format"] for o in self.opts if "zbrush" in o["filename"]], ["ZBrush"])
        self.assertEqual([o["format"] for o in self.opts if "_exr_" in o["filename"]], ["Additional Files"])

    def test_houdini_selection_on_this_asset(self):
        from fabbridge.backend.providers import fab_meta as M
        opts = M.annotate_options([{k: v for k, v in o.items() if k not in ("hasControl", "controlText")} for o in self.opts])
        self.assertEqual(M.default_format(opts), "FBX")
        d = M.default_option(opts)
        self.assertEqual((d["quality"], d["size"]), ("High quality", "68.33 MB"))
        g = M.default_option(opts, "GLTF")
        self.assertNotIn("_ue_", g["filename"])
        self.assertEqual(M.default_option(opts, "ZBrush"), None)
        # GLTF but no FBX: GLB/GLTF/USDZ are offered, never the ZBrush archive
        no_fbx = [o for o in opts if o["format"] != "FBX"]
        self.assertEqual(M.default_format(no_fbx), "USDZ")


SAVED_PAGE = """<nav aria-label="Main site navigation"><a href="/">Fab</a></nav><main><aside><h1>Forest Rock</h1>
<div><h2>Saved in My Library</h2><div>Access it and open it from Unreal Editor for Fortnite.</div></div>
<h3>Included formats</h3><div aria-label="Listing Forest Rock includes the UEFN Reference format"><div>UEFN Reference</div></div>
<div aria-label="Listing Forest Rock includes the FBX format"><div>fbx</div></div><div aria-label="Listing Forest Rock includes the GLB format"><div>glb</div></div>
<button>Changelog</button><button>Share</button></aside></main>"""
NOT_OWNED_FREE = """<nav aria-label="Main site navigation"><a href="/">Fab</a></nav><main><aside><h1>Plank Bar Wood Weathered 04</h1><h2>Free</h2>
<button><span>Download</span></button><button><span>Add to My Library</span></button><h3>Included formats</h3>
<div aria-label="Listing X includes the FBX format"><div>fbx</div></div><button>Changelog</button><button>Share</button></aside></main>"""


@unittest.skipUnless(browser(), "no Chromium browser installed")
class RealFabPageStates(unittest.TestCase):
    """Page states as seen on the real fab.com in a signed-in Chrome (Forest Rock saved with a UEFN-reference-only licence; a free
    Quixel asset that is not in the library)."""

    def test_saved_with_no_download_button_is_recognised_not_unavailable(self):
        r = run(SAVED_PAGE)
        self.assertEqual(r["cls"]["state"], "library_no_download")
        self.assertEqual(r["phase"], "in_library_no_files")

    def test_free_asset_with_download_and_add_buttons(self):
        r = run(NOT_OWNED_FREE)
        self.assertEqual(r["cls"]["state"], "download_or_acquire")

    def test_a_digit_heading_is_not_a_price_and_never_makes_a_free_asset_paid(self):
        """Regression: "1 additional file" (a heading in the page body) was read as a price, so UEFN-only saved assets were called paid."""
        page = SAVED_PAGE.replace("</aside></main>", "</aside><h3>1 additional fileShow details</h3></main>")
        self.assertEqual(run(page)["cls"]["state"], "library_no_download")
        self.assertEqual(run(SAVED_PAGE.replace("<h2>Saved in My Library</h2>", "<h2>3 products</h2>"))["cls"]["state"] != "paid_not_owned", True)

    def test_real_prices_are_still_prices(self):
        page = NOT_OWNED_FREE.replace("<h2>Free</h2>", "<h2>$12.99</h2>").replace("<button><span>Download</span></button>", "")
        self.assertEqual(run(page)["cls"]["state"], "paid_not_owned")
