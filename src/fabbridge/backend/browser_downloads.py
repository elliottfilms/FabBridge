"""Downloading a Fab asset through the user's own Chrome (extension + native host), driven from FabBridge.

State of one request:  waiting_browser -> listing -> (needs_user) -> plan_sent -> downloading -> verifying -> registering -> done
                                                                                      \\-> failed (any step, with the reason)

Rules enforced here (the extension enforces its own side):
* nothing happens unless the user pressed Download in FabBridge for that listing: a listing page that was merely opened is ignored;
* one active request at a time; no bulk queue, nothing is bought or added to a library by us;
* the format comes from FabBridge's Houdini format ranking over the formats the page itself shows; if none can be used in Houdini
  nothing is downloaded and the reason is shown;
* a finished download is verified (exists, not empty, archives intact) before it is registered in the library;
* if anything cannot be automated, the request says what the user should do, and a file can always be supplied by hand.
No credentials are handled: the only things received from the browser are listing facts, progress and a finished file's path.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
import webbrowser
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .providers.fab_meta import annotate_options, choose_fab_download, default_format, default_option, describe, formats_of

log = logging.getLogger(__name__)

ACTIVE = ("waiting_browser", "listing", "needs_confirm", "choose", "needs_user", "plan_sent", "downloading", "verifying", "registering")
STAGE_TEXT = {"opening": "Opening the Fab listing in a background Chrome tab…", "loading": "Loading the Fab page…",
              "identifying": "Reading the available formats…", "selecting": "Selecting {label} on Fab…",
              "initiating": "Starting the download on Fab…", "acquiring": "Adding the free asset to your Fab library…",
              "acquired": "Added to your library. Continuing with the download…", "waiting_confirmation": "Waiting for your confirmation…", "no_dialog": "Waiting for Chrome to start the download…"}
LISTING_WAIT = 90.0
CONNECT_WAIT = 45.0
FILE_WAIT = 20.0


@dataclass
class Request:
    id: str
    uid: str
    url: str
    name: str
    listing_type: str = ""
    state: str = "waiting_browser"
    message: str = "Opening the Fab listing in a background Chrome tab…"
    open_msg: dict | None = None          # open_listing still to be delivered (extension not connected yet)
    stage: str = ""                       # opening / loading / identifying / selecting / initiating / downloading ...
    api_price: float | None = None        # Fab's catalogue price for this listing (None = unknown)
    api_discounted: bool | None = None
    fab_state: str = ""                   # owned | free_not_owned | paid_not_owned | ... as the page reported it
    acquire: bool = False                 # the user confirmed adding it to their library
    needs: str = ""                       # why the user is needed (sign_in, not_in_library, choose_format, ...)
    tab_visible: bool | None = None       # was the Fab tab in the foreground when it reported in (we want: False)
    options: list = field(default_factory=list)      # every format x quality Fab's download panel offered (annotated)
    sel_key: str = ""                     # the option the user has selected (nothing downloads until they press Download)
    chosen: dict | None = None            # the option that was sent to the browser
    label: str = ""                       # the format name FabBridge asked Fab for, as shown on Fab's page
    format: str = ""
    explanation: str = ""
    auto_quality: str | None = None       # batch download: pick this quality by itself, no per-asset choice
    fallback: str = ""                   # what the batch used instead when that quality was not offered
    path: str = ""
    received: int = 0
    total: int = 0
    started: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    history: list = field(default_factory=list)

    def set(self, state: str, message: str = "") -> None:
        self.state, self.updated = state, time.time()
        if message:
            self.message = message
        self.history.append((time.time(), state, message))
        logging.getLogger(__name__).info("Fab download %s [%s] -> %s %s", self.name, self.uid[:8], state, message[:300])

    @property
    def active(self) -> bool:
        return self.state in ACTIVE

    @property
    def fraction(self) -> float | None:
        return (self.received / self.total) if self.total else None


def verify_download(path: str, wait: float = FILE_WAIT) -> tuple[bool, str]:
    """The file Chrome says it finished: present, non-empty and, for archives, intact. Waits briefly for the file to appear
    (Chrome renames it from .crdownload just before reporting)."""
    p = Path(path)
    end = time.time() + wait
    while not p.is_file() and time.time() < end:
        time.sleep(0.2)
    if not p.is_file():
        return False, f"the file Chrome reported is not there: {path}"
    size = p.stat().st_size
    if size == 0:
        return False, "the downloaded file is empty"
    if p.suffix.lower() == ".zip":
        if not zipfile.is_zipfile(p):
            return False, "the download is not a valid zip archive (it may be an error page or an unfinished download)"
        try:
            with zipfile.ZipFile(p) as z:
                bad = z.testzip()
        except (zipfile.BadZipFile, OSError) as exc:
            return False, f"the zip archive is damaged: {exc}"
        if bad:
            return False, f"the zip archive is damaged (first bad file: {bad})"
    return True, f"{size / 1e6:.1f} MB"


def chrome_path() -> str | None:
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if p.is_file():
                return str(p)
    return shutil.which("chrome") or shutil.which("google-chrome")


def launch_chrome_background() -> bool:
    """Make sure Chrome is running WITHOUT opening any window (so the extension can connect), never in the foreground.
    ``--no-startup-window`` starts the browser process only; if Chrome is already running this changes nothing."""
    exe = chrome_path()
    if not exe:
        return False
    try:
        kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
        subprocess.Popen([exe, "--no-startup-window"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
        return True
    except OSError as exc:
        log.warning("Could not start Chrome in the background: %s", exc)
        return False


def launch_browser_background(browser: str = "chrome") -> bool:
    """Start the chosen browser WITHOUT a window (see launch_chrome_background). Chrome by default; another browser only if chosen."""
    if browser == "chrome":
        return launch_chrome_background()
    from .browser_integration import browser_exe, family
    exe = browser_exe(browser)
    if not exe:
        return False
    if family(browser) == "firefox":
        return False        # Firefox cannot start without a window (--headless is a separate, unusable instance): it must already be running
    try:
        kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
        subprocess.Popen([exe, "--no-startup-window"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        return True
    except OSError as exc:
        log.warning("Could not start %s in the background: %s", browser, exc)
        return False


def open_in_chrome(url: str) -> bool:
    """Open a URL in a VISIBLE Chrome window. Only ever used when the user explicitly asks for it ("Open in Chrome"),
    never as part of an ordinary download: starting Chrome with a URL from here would bring it to the foreground."""
    exe = chrome_path()
    try:
        if exe:
            subprocess.Popen([exe, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except OSError as exc:
        log.warning("Could not start Chrome: %s", exc)
    return webbrowser.open(url)


class BrowserDownloads:
    """Orchestrates requests. ``send(msg) -> bool`` talks to the extension; ``register(request, path)`` ingests a verified file
    (and must later call ``registered`` / ``register_failed``); ``changed(request)`` tells the UI. All calls happen on the
    thread that owns this object (the GUI thread), except verification which runs on a worker thread."""

    def __init__(self, send: Callable[[dict], bool], register: Callable[[Request, str], None],
                 changed: Callable[[Request], None] | None = None, open_url: Callable[[str], bool] = open_in_chrome,
                 run_async: Callable[[Callable, Callable], None] | None = None,
                 ask: Callable[[Request], None] | None = None,
                 start_browser: Callable[[], bool] = launch_chrome_background):
        self.start_browser = start_browser            # runs Chrome windowless if it is not running (never a visible window)
        self.send, self.register = send, register
        self.ask = ask or (lambda r: None)           # shows "add this free asset to your library?" and calls confirm_acquire
        self.changed = changed or (lambda r: None)
        self.open_url = open_url
        self.run_async = run_async or (lambda fn, done: done(fn()))
        self.requests: dict[str, Request] = {}
        self.browser_up = False
        self.dump: Callable[[str, Request], None] = lambda text, r: None       # where the panel outline goes (diagnostics file)

    # ------------------------------------------------------------------ user actions
    def active_request(self) -> Request | None:
        return next((r for r in self.requests.values() if r.active), None)

    def start(self, uid: str, url: str, name: str, listing_type: str = "", price: float | None = None,
              discounted: bool | None = None, auto_quality: str | None = None) -> Request:
        same = next((r for r in self.requests.values() if r.active and r.uid == uid.lower()), None)
        if same:                                                  # several different assets can run at once, not the same one twice
            raise RuntimeError(f"“{same.name}” is already being downloaded.")
        req = Request(uuid.uuid4().hex[:12], uid.lower(), url, name, listing_type, api_price=price, api_discounted=discounted,
                      auto_quality=auto_quality)
        req.history.append((time.time(), req.state, req.message))
        self.requests[req.id] = req
        req.open_msg = {"type": "open_listing", "request_id": req.id, "uid": req.uid, "url": url}
        if self.send(req.open_msg):
            req.open_msg = None
        else:
            # The extension is not connected (its service worker is asleep, or Chrome is not running). Do NOT open the
            # listing ourselves: that would put a Chrome window in front of FabBridge. Start Chrome without a window if it is
            # not running, and send the request the moment the extension connects (it reconnects at least every 30 s).
            self.start_browser()
            req.set("waiting_browser", "Waiting for the Chrome extension to connect (Chrome runs in the background)…")
        self.changed(req)
        return req

    def cancel(self, request_id: str) -> None:
        r = self.requests.get(request_id)
        if r and r.active:
            self.send({"type": "cancel", "request_id": r.id})
            r.set("failed", "Cancelled.")
            self.changed(r)

    def focus(self, request_id: str) -> None:
        """Bring the Fab tab to the front (for when the user is needed)."""
        r = self.requests.get(request_id)
        if r:
            if r.open_msg or not self.send({"type": "focus_tab", "request_id": r.id, "uid": r.uid}):
                self.open_url(r.url)                          # no extension link: the user explicitly asked, so show it

    def manual_file(self, request_id: str, path: str) -> None:
        """Fallback: the user points at the file they downloaded themselves."""
        r = self.requests.get(request_id)
        if r:
            r.path = path
            self._finish_download(r, path)

    def tick(self) -> None:
        """Called every second or so: time out requests nobody answered."""
        now = time.time()
        for r in self.requests.values():
            if r.state == "waiting_browser" and now - r.updated > (CONNECT_WAIT if r.open_msg else LISTING_WAIT):
                r.needs = "extension_unavailable" if r.open_msg else "no_answer"
                r.set("needs_user", ("The FabBridge Chrome extension is not connected. Check that Chrome is running with the extension "
                                     "(Settings > Browser Integration). “Open in Chrome” opens the listing visibly, or choose the file by hand.")
                      if r.open_msg else
                      "The Fab page did not answer in time. Check that you are signed in to Fab in Chrome, or choose the downloaded "
                      "file by hand.")
                self.changed(r)

    # ------------------------------------------------------------------ messages from the extension
    def on_browser(self, m: dict) -> None:
        t = m.get("type")
        if t == "_connected":
            self.browser_up = True
            for r in self.requests.values():                  # requests that were waiting for the extension to come online
                if r.active and r.open_msg and self.send(r.open_msg):
                    r.open_msg = None
                    r.set("waiting_browser", "Opening the Fab listing in a background Chrome tab…")
                    self.changed(r)
            return
        if t == "_disconnected":
            self.browser_up = False
            return
        r = self._match(m)
        if t not in ("progress", "listing", "panel_dump"):
            log.info("browser message %s %s", t, {k: v for k, v in m.items() if k in ("reason", "message", "name", "stage", "path", "bytes")})
        if r is None:
            log.debug("ignoring browser message %s (no matching request)", t)
            return
        if t == "listing":
            r.tab_visible = None if m.get("tab_visible") is None else bool(m.get("tab_visible"))
            self._listing(r, m)
        elif t == "needs_user":
            r.needs = str(m.get("reason") or "")
            if (r.needs == "no_download_started" and r.fab_state == "download_or_acquire" and not r.acquire
                    and r.api_price == 0.0 and r.api_discounted is False):
                # Fab showed both Download and Add to Library and Download did nothing: probably not in the library yet.
                r.set("needs_confirm", "This free asset isn't in your Fab library. Would you like to add it?")
                self.changed(r)
                self.ask(r)
                return
            r.set("needs_user", str(m.get("message") or "Action needed in the browser."))
        elif t == "progress":
            stage = m.get("stage")
            r.stage = stage or r.stage
            text = STAGE_TEXT.get(stage, "").format(label=m.get("label") or r.label or "the format")
            if stage in ("opening", "loading", "identifying") and r.state in ("waiting_browser", "listing", "needs_user"):
                r.set("listing" if stage == "identifying" else "waiting_browser", text)
            elif stage in ("selecting", "initiating", "no_dialog", "acquiring", "acquired") and r.state in ("plan_sent", "needs_user"):
                r.set("plan_sent", text)
            if stage == "downloading":
                r.received, r.total = int(m.get("received") or 0), int(m.get("total") or 0)
                r.set("downloading", "Downloading in Chrome…")
            elif stage == "format_chosen":
                r.set("plan_sent", f"Chose {m.get('label')} on Fab and confirmed.")
            elif stage == "options":
                r.history.append((time.time(), "options", ", ".join(m.get("options") or [])))
        elif t == "options":
            self._options(r, m)
        elif t == "options_failed":
            why = str(m.get("message") or m.get("reason") or "The download options could not be read.")
            if (m.get("reason") in ("panel_not_found", "no_download_button") and r.fab_state == "download_or_acquire" and not r.acquire
                    and r.api_price == 0.0 and r.api_discounted is False):
                # Fab showed both Download and Add to Library and Download opened nothing: probably not in the library yet.
                r.set("needs_confirm", "This free asset isn't in your Fab library. Would you like to add it?")
                self.changed(r)
                self.ask(r)
                return
            if m.get("reason") == "login_required":
                r.needs = "sign_in"
            r.set("failed", why + " Nothing was downloaded. You can download by hand on Fab and use “Choose downloaded file”.")
        elif t == "panel_dump":
            self.dump(str(m.get("text") or ""), r)
            return
        elif t == "download_started":
            r.set("downloading", f"Chrome is downloading {m.get('name') or 'the file'}…")
        elif t == "download_complete":
            r.path = str(m.get("path") or "")
            self._finish_download(r, r.path)
            return
        elif t == "download_failed":
            r.set("failed", str(m.get("message") or m.get("reason") or "The download failed."))
        self.changed(r)

    def _match(self, m: dict) -> Request | None:
        rid = m.get("request_id")
        if rid and rid in self.requests:
            return self.requests[rid]
        uid = str(m.get("uid") or "").lower()
        return next((r for r in self.requests.values() if r.active and r.uid == uid), None)

    PAID = "Paid asset — purchase not supported by FabBridge"

    def _listing(self, r: Request, m: dict) -> None:
        state = m.get("state") or ("owned" if m.get("can_download") else "paid_not_owned" if m.get("purchase_only")
                                   else "free_not_owned" if m.get("can_acquire") else "unavailable")
        if r.state == "plan_sent" and r.acquire and r.stage in ("acquiring", "acquired") and state == "owned":
            # the page reloaded while we were adding it to the library: the added asset is now owned, carry on downloading
            self._request_options(r)
            return
        if r.state not in ("waiting_browser", "listing", "needs_user"):
            return
        r.fab_state = state
        labels = [str(x) for x in m.get("formats") or []]
        ltype = str(m.get("listing_type") or r.listing_type or "")
        r.listing_type = ltype
        # --- safety first: nothing is bought, and nothing is assumed free --------------------------------------------------
        if state in ("paid_not_owned", "discounted"):
            r.set("failed", self.PAID + (" (it shows a discount, which is not treated as free)." if state == "discounted" else "."))
            return
        if state == "library_no_download":
            r.set("failed", "This asset is in your Fab library, but Fab offers no download for it with your licence"
                  + (f" ({m.get('why')})" if m.get("why") else "")
                  + ". Listings that show only “UEFN Reference” cannot be downloaded as FBX/USD/glTF with that licence. Nothing was downloaded.")
            return
        if state == "unknown_price":
            r.set("failed", "Fab shows no price for this listing, so FabBridge will not assume it is free and will not add it.")
            return
        if state == "unavailable":
            r.set("failed", f"This listing cannot be downloaded: {m.get('why') or 'no Download or Add to Library button was found'}.")
            return
        if state == "login_required":
            r.needs = "sign_in"
            r.set("needs_user", "Sign in to Fab in Chrome (the Fab tab is brought forward). FabBridge continues when you are signed in.")
            return
        r.set("listing", "Fab offers " + (", ".join(labels) or "downloads") + ". Reading the exact formats and quality levels…")
        if state == "download_or_acquire" and (r.api_price != 0.0 or r.api_discounted is not False):
            state = "owned"                       # cannot prove it is free: never offer to add it; just try the Download button
        if state == "free_not_owned":
            # Two independent sources must agree before we may even ask: the page says Free AND Fab's own catalogue says price 0
            # without a discount. Anything else (including "price unknown") is treated as not free.
            if r.api_price != 0.0 or r.api_discounted is not False:
                shown = "unknown" if r.api_price is None else f"{r.api_price:g}"
                r.set("failed", self.PAID + f" (the page says Free but Fab's catalogue lists price {shown}"
                      f"{', discounted' if r.api_discounted else ''}, so it is not treated as free).")
                return
            r.set("needs_confirm", "This free asset isn't in your Fab library. Would you like to add it?")
            self.ask(r)
            return
        self._request_options(r)

    def _request_options(self, r: Request) -> None:
        """Ask the extension to open Fab's download panel and READ it (it presses nothing inside the panel and downloads nothing)."""
        if self.send({"type": "read_options", "request_id": r.id, "uid": r.uid}):
            r.stage = "reading_options"
            r.set("listing", "Reading the download options from Fab…")
        else:
            r.set("needs_user", "Lost contact with the Chrome extension.")
        self.changed(r)

    def _send_plan(self, r: Request, acquire: bool) -> None:
        """acquire=True: add the (free, confirmed) asset to the library; the extension then reads the options by itself."""
        r.acquire = acquire
        if self.send({"type": "plan", "request_id": r.id, "uid": r.uid, "listing_type": r.listing_type, "acquire": acquire}):
            r.set("plan_sent", "Adding the free asset to your Fab library…")
        else:
            r.set("needs_user", "Lost contact with the Chrome extension.")
        self.changed(r)

    # ---- the options, and the user's choice ---------------------------------------------------------------------------
    def _options(self, r: Request, m: dict) -> None:
        if r.state not in ("listing", "plan_sent", "needs_user", "waiting_browser"):
            return
        opts = annotate_options([o for o in (m.get("options") or []) if isinstance(o, dict) and o.get("key")])
        if not opts:
            r.set("failed", "Fab's download panel listed no options. You can download one by hand and use “Choose downloaded file”.")
            return
        r.options = opts
        fmt = default_format(opts)
        if fmt is None:
            r.set("failed", "Nothing to download for Houdini. Fab offers: " + "; ".join(sorted({f"{o['format']} ({o['reason']})" for o in opts}))
                  + ". You can download one by hand and use “Choose downloaded file”.")
            return
        r.sel_key = (default_option(opts, fmt) or {}).get("key", "")
        r.needs = ""
        if r.auto_quality:                                       # part of a batch: the quality was chosen once, for all assets
            from .batch import pick_fab_option
            o, note = pick_fab_option(opts, r.auto_quality, fmt)
            if o is None:
                r.set("failed", f"No usable download option for this asset ({note}).")
                return
            r.sel_key, r.fallback = o["key"], note
            r.set("choose", "Quality chosen by the batch.")
            self.download_selected(r.id)
            return
        r.set("choose", "Choose the format and quality, then press Download.")

    def select_option(self, request_id: str, key: str) -> None:
        r = self.requests.get(request_id)
        if r and r.state == "choose" and any(o["key"] == key for o in r.options):
            r.sel_key = key
            self.changed(r)

    def select_format(self, request_id: str, fmt: str) -> None:
        r = self.requests.get(request_id)
        if r and r.state == "choose":
            o = default_option(r.options, fmt)
            if o:
                r.sel_key = o["key"]
                self.changed(r)

    def selected(self, r: Request) -> dict | None:
        return next((o for o in r.options if o["key"] == r.sel_key), None)

    def download_selected(self, request_id: str) -> None:
        """The user pressed Download: exactly the selected option goes to the extension, nothing else."""
        r = self.requests.get(request_id)
        if r is None or r.state != "choose":
            return
        o = self.selected(r)
        if o is None or not o["usable"]:
            r.message = "Select an available format and quality first."
            self.changed(r)
            return
        r.chosen = o
        r.label, r.format = f"{o['format']} · {o['quality']}".strip(" ·"), o["format"]
        want = {k: o.get(k) for k in ("format", "quality", "filename", "size", "size_bytes")}
        if self.send({"type": "plan", "request_id": r.id, "uid": r.uid, "listing_type": r.listing_type, "acquire": False,
                      "option_key": o["key"], "option": want}):
            r.set("plan_sent", f"Asking Fab for {describe(o)}…")
        else:
            r.set("needs_user", "Lost contact with the Chrome extension.")
        self.changed(r)

    def confirm_acquire(self, request_id: str, yes: bool) -> None:
        """The user's answer to "add this free asset to your library?". Only a yes ever lets the extension press Add to Library."""
        r = self.requests.get(request_id)
        if r is None or r.state != "needs_confirm":
            return
        if not yes:
            r.set("failed", "Not added to your Fab library (you declined), so it was not downloaded.")
            self.send({"type": "cancel", "request_id": r.id, "uid": r.uid})
            self.changed(r)
            return
        self._send_plan(r, acquire=True)

    # ------------------------------------------------------------------ after the browser finished
    def _finish_download(self, r: Request, path: str) -> None:
        r.set("verifying", "Verifying the downloaded files…")
        self.changed(r)

        def work():
            return verify_download(path)

        def done(res):
            ok, detail = res
            if not ok:
                r.set("failed", detail)
                self.changed(r)
                return
            r.set("registering", f"Verified ({detail}). Adding it to your library…")
            self.changed(r)
            self.register(r, path)
        self.run_async(work, done)

    def registered(self, uid: str, asset: dict | None = None) -> Request | None:
        r = next((x for x in self.requests.values() if x.uid == uid.lower() and x.state == "registering"), None)
        if r:
            r.set("done", "Downloaded and ready to import.")
            self.changed(r)
        return r

    def register_failed(self, uid: str, why: str) -> None:
        r = next((x for x in self.requests.values() if x.uid == uid.lower() and x.state == "registering"), None)
        if r:
            r.set("failed", why)
            self.changed(r)
