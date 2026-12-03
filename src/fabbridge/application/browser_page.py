"""Settings > Browser Integration.

The chain is FabBridge app -> native-messaging host -> browser extension -> fab.com, and each link is reported on its own row;
one green "Connected" would hide which part is broken. Nothing blocks the UI thread: every check (registry, manifest files, the
browser's profile files) runs in ONE background probe at a time, results are cached, and a request that arrives while a probe is
running is coalesced into a single follow-up. Installing is a guarded, single background job: it can never run twice at once,
never restarts itself, and spawns no console windows (the registry is accessed in-process, not through reg.exe).
"""
from __future__ import annotations

import sys
import threading
import time

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from .. import perf
from ..backend import browser_integration as bi
from . import theme

_INSTALL_LOCK = threading.Lock()                     # process-wide: at most one installation, whichever window started it


def ago(t: float) -> str:
    if not t:
        return "Never"
    s = max(0, int(time.time() - t))
    return "just now" if s < 5 else f"{s} s ago" if s < 90 else f"{s // 60} min ago" if s < 5400 else time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class BrowserApi:
    """What the page needs from the running app (so it can be tested without a Houdini bridge)."""

    def __init__(self, integration: bi.Integration, send, links, start_browser=None):
        self.integration, self.send, self.links = integration, send, links
        self.start_browser = start_browser or (lambda browser: False)


class _Job(QRunnable):
    def __init__(self, fn, done):
        super().__init__()
        self.fn, self.done = fn, done

    def run(self):
        try:
            res = (True, self.fn())
        except Exception as exc:                      # reported in the UI, never swallowed
            res = (False, f"{type(exc).__name__}: {exc}")
        self.done(res)


class _Bus(QObject):
    status = Signal(object, float)                   # status dict, how long the probe took (ms)
    installed = Signal(bool, object)                 # ok, (log lines | error text)


class BrowserPage(QWidget):
    def __init__(self, api: BrowserApi, settings, parent=None, data_dir=None):
        super().__init__(parent)
        self.api, self.s, self.data_dir = api, settings, data_dir
        self.browser = settings.browser if settings.browser in bi.BROWSERS else "chrome"
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.pool.setExpiryTimeout(300)
        self.bus = _Bus()
        self.bus.status.connect(self._got_status)
        self.bus.installed.connect(self._install_done)
        self.cache: dict | None = None
        self.probing = self.again = self.closed = False
        self.installing = False
        self.test: dict | None = None
        self.opened_ext_page = False
        self._build()
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self._tick)
        self.probe()                                  # first answer arrives a moment after the page is shown, never before

    # ---- layout ----------------------------------------------------------------------------------------------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        top = QHBoxLayout()
        top.addWidget(QLabel("Browser used for Fab", objectName="secondary"))
        self.choice = QComboBox()
        self.choice.addItem("Google Chrome (default)", "chrome")
        if "chromium" in bi.BROWSERS:
            self.choice.addItem("Chromium (optional)", "chromium")
        self.choice.addItem("Microsoft Edge (optional)", "edge")
        if "firefox" in bi.BROWSERS:
            self.choice.addItem("Mozilla Firefox (optional)", "firefox")
        self.choice.setCurrentIndex(self.choice.findData(self.browser))
        self.choice.currentIndexChanged.connect(self._chosen)
        top.addWidget(self.choice)
        top.addStretch(1)
        lay.addLayout(top)
        card = QFrame(objectName="card")
        grid = QGridLayout(card)
        grid.setContentsMargins(16, 6, 16, 6)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(0)
        self.rows: dict[str, tuple[QLabel, QLabel]] = {}
        for i, (key, title) in enumerate((("browser", "Browser detected"), ("ext", "Extension installed"), ("enabled", "Extension enabled"),
                                          ("host", "Native messaging host registered"), ("link", "Native messaging connection"),
                                          ("login", "Fab login detected"))):
            dot = QLabel("●")
            val = QLabel(wordWrap=True, objectName="secondary")
            name = QLabel(title)
            name.setMinimumHeight(34)
            grid.addWidget(dot, i, 0)
            grid.addWidget(name, i, 1)
            grid.addWidget(val, i, 2)
            self.rows[key] = (dot, val)
        grid.setColumnStretch(2, 1)
        grid.setColumnMinimumWidth(1, 210)
        lay.addWidget(card)
        self.summary = QLabel(wordWrap=True, objectName="secondary")
        lay.addWidget(self.summary)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.b_install = QPushButton("Install integration")
        self.b_install.setObjectName("primary")
        self.b_test = QPushButton("Test connection")
        self.b_repair = QPushButton("Repair integration")
        self.b_details = QPushButton("View troubleshooting details")
        self.b_details.setObjectName("flat")
        self.b_details.setCheckable(True)
        for b, fn in ((self.b_install, self.install), (self.b_test, self.run_test), (self.b_repair, self.repair),
                      (self.b_details, self._toggle_details)):
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.guide = QLabel(wordWrap=True)
        self.guide.setObjectName("banner")
        self.guide.hide()
        lay.addWidget(self.guide)
        self.progress = QLabel(objectName="muted", wordWrap=True)
        lay.addWidget(self.progress)
        self.details = QWidget()
        d = QVBoxLayout(self.details)
        d.setContentsMargins(0, 0, 0, 0)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMinimumHeight(180)
        d.addWidget(self.log)
        self.b_disc = QPushButton("Unregister the host (disconnect)")
        self.b_disc.setObjectName("flat")
        self.b_disc.clicked.connect(self.disconnect)
        d.addWidget(self.b_disc)
        self.details.hide()
        lay.addWidget(self.details)
        lay.addWidget(QLabel("FabBridge never sees your password, cookies or tokens. The extension works inside your own signed-in browser, "
                             "opens Fab in an inactive tab and reports only progress and the finished file. FabBridge uses the browser selected "
                             "above and never falls back to a different one.", objectName="muted", wordWrap=True))
        lay.addStretch(1)

    @property
    def label(self) -> str:
        return bi.BROWSERS[self.browser]["label"]

    def say(self, text: str) -> None:
        self.log.appendPlainText(time.strftime("%H:%M:%S ") + text)

    def _toggle_details(self) -> None:
        self.details.setVisible(self.b_details.isChecked())
        if self.b_details.isChecked() and self.cache:
            self._fill_details(self.cache)

    def selected(self) -> str:
        return self.browser

    def showEvent(self, e):                           # the poll runs only while this page is on screen
        super().showEvent(e)
        self.timer.start()
        self.probe()

    def hideEvent(self, e):
        super().hideEvent(e)
        self.timer.stop()

    def shutdown(self) -> None:
        """Called when Settings closes: stop timers, drop late results, wait for the (short) probe to end."""
        self.closed = True
        self.timer.stop()
        self.test = None
        self.pool.waitForDone(2000)

    # ---- the probe: one at a time, off the UI thread --------------------------------------------------------------------
    def probe(self) -> None:
        if self.closed:
            return
        if self.probing:
            self.again = True                         # coalesce: one follow-up probe, not one per request
            return
        self.probing = True
        self.api.integration.browser = self.browser
        links = self.api.links()
        i, data_dir = self.api.integration, self.data_dir
        # NB: the closures below capture plain objects only (never `self`).

        def work():
            with perf.timed("browser.status.probe", budget_ms=1e9):
                t = time.perf_counter()
                st = i.status(links, data_dir)
                return st, (time.perf_counter() - t) * 1000
        bus = self.bus                                # jobs must not hold the widget: dropping the last reference to a QWidget
        self.pool.start(_Job(work, lambda res: bus.status.emit(res[1][0], res[1][1]) if res[0] else bus.status.emit(     # on a worker thread crashes Qt
            {"error": res[1]}, 0.0)))

    def _got_status(self, st: dict, ms: float) -> None:
        self.probing = False
        if self.closed:
            return
        if "error" in st:
            self.summary.setText("Could not check the integration: " + st["error"])
        else:
            self.cache = st
            self.cache_ms = ms
            self._show(st)
        if self.again:
            self.again = False
            QTimer.singleShot(250, self.probe)

    def _tick(self) -> None:
        if self.closed or not self.isVisible():
            return
        self.probe()
        self._advance_test()

    def _chosen(self) -> None:
        self.browser = self.choice.currentData()
        self.guide.hide()
        self.cache = None
        self.probe()

    # ---- display (cheap: only sets text from the cached dict) ---------------------------------------------------------------
    def _set(self, key: str, state: str, text: str) -> None:
        dot, val = self.rows[key]
        colour = {"ok": theme.OK, "bad": theme.BAD, "warn": theme.WARN, "off": theme.MUTED}[state]
        dot.setStyleSheet(f"color: {colour}; font-size: 11px;")
        val.setText(text)

    def _show(self, st: dict) -> None:
        short = {"chrome": "Chrome", "chromium": "Chromium", "edge": "Edge", "firefox": "Firefox"}.get(self.browser, self.browser)
        self.b_install.setText(f"Install {short} integration")
        prof = st["extension_profiles"]
        self._set("browser", "ok" if st["exe"] else "bad",
                  f"{st['label']} {st['version']}".strip() if st["exe"] else f"{st['label']} was not found on this computer")
        self._set("ext", "ok" if prof else "bad",
                  f"Loaded in profile “{prof[0]['profile']}” (version {prof[0]['version'] or '?'})" if prof else "Not loaded in the browser yet")
        self._set("enabled", "off" if not prof else "ok" if prof[0]["enabled"] else "bad",
                  "—" if not prof else "Enabled" if prof[0]["enabled"] else "Switched off on the extensions page")
        bad = [f"{n}: {d}" for n, ok, d in st["host_checks"] if not ok]
        self._set("host", "ok" if st["host_installed"] else "bad", "Registered and verified" if st["host_installed"] else
                  ("Not registered" if not st["host_checks"] or not st["host_checks"][0][1] else "; ".join(bad)))
        if st["connected"]:
            ver = st["extension_version"]
            stale = ver and ver != st["extension_expected"]
            self._set("link", "warn" if stale else "ok", f"Working, extension {ver or '?'} answered " + ago(st["last_ok"]) +
                      (f" (FabBridge ships {st['extension_expected']}: Repair, then reload the extension)" if stale else ""))
        else:
            self._set("link", "bad" if st["host_installed"] and prof else "off", "No answer from the extension" if st["host_installed"] else "—")
        lg = st["login"]
        self._set("login", "ok" if lg else "bad" if lg is False else "off",
                  "Signed in to Fab" if lg else "Not signed in to Fab in this browser" if lg is False else
                  ("Not checked yet (Test connection checks it)" if not st["login_checked"] else f"Could not tell. {st['login_why']}"))
        self.summary.setText(st["text"] + (f"  Last successful communication: {ago(st['last_ok'])}." if st["last_ok"] else ""))
        have = bool(st["exe"])
        busy = self.installing
        self.b_install.setEnabled(have and not busy)
        self.b_repair.setEnabled(have and not busy)
        self.b_test.setEnabled(have and not busy and not self.test)
        self.b_disc.setEnabled(st["host_installed"] or st["connected"])
        if self.b_details.isChecked():
            self._fill_details(st)

    def _fill_details(self, st: dict) -> None:
        marker = "— checks —"
        txt = self.log.toPlainText().split(marker)[0].rstrip()
        lines = [f"{marker}", f"browser: {st['exe'] or 'not found'} {st['version']}",
                 f"extension id: {st['extension_id']} (version expected {st['extension_expected']})"]
        lines += [("OK    " if ok else "FAIL  ") + f"{n}: {d}" for n, ok, d in st["host_checks"]]
        lines += [f"profile {e['profile']}: {e['path']} v{e['version']} {'enabled' if e['enabled'] else 'OFF'}" for e in st["extension_profiles"]]
        lines += [f"status probe took {getattr(self, 'cache_ms', 0):.0f} ms (off the UI thread)"]
        self.log.setPlainText((txt + "\n" if txt else "") + "\n".join(lines))

    # ---- installation: exactly one background job ----------------------------------------------------------------------
    def install(self) -> None:
        if self.installing or not _INSTALL_LOCK.acquire(blocking=False):
            self.progress.setText("An installation is already running.")
            return
        self.installing = True
        self.opened_ext_page = False
        self.b_install.setEnabled(False)
        self.b_repair.setEnabled(False)
        self.progress.setText(f"Installing for {self.label}…")
        browser = self.browser

        def work():
            lines = []
            with perf.timed("browser.install", budget_ms=1e9):
                if sys.platform != "win32" and not sys.platform.startswith("linux"):
                    raise OSError("the browser integration is for Windows and Linux")
                exe = bi.browser_exe(browser)
                if not exe:
                    raise OSError(f"{bi.BROWSERS[browser]['label']} was not found. Install it, or choose another browser above.")
                lines.append(f"Found {bi.BROWSERS[browser]['label']}: {exe}")
                m = bi.install_host(browser)
                lines.append(f"Registered the native-messaging host: {m}")
                bad = [f"{n}: {d}" for n, ok, d in bi.host_checks(browser) if not ok]
                if bad:
                    raise OSError("registration did not verify: " + "; ".join(bad))
                lines.append("Host registration verified (registry, manifest, extension id, launcher).")
                ext = bi.stage_extension(browser=browser)
                lines.append(f"Prepared the extension folder: {ext}")
                return lines, str(ext)

        bus = self.bus

        def done(res):
            _INSTALL_LOCK.release()                    # released by the worker itself: it cannot be lost with a closed window
            bus.installed.emit(res[0], res[1])
        self.repairing = False
        self.pool.start(_Job(work, done))

    def _install_done(self, ok: bool, payload) -> None:
        self.installing = False
        if self.closed:
            return
        if getattr(self, "repairing", False):
            self.repairing = False
            if not ok:
                self.say("Repair failed: " + str(payload))
                self.progress.setText("Repair failed: " + str(payload))
            else:
                self.say(f"Repaired. Extension folder: {payload[1]}")
                self.progress.setText("Repaired. If the extension was already loaded, press its reload arrow on the extensions page.")
            self.probe()
            return
        if not ok:
            self.progress.setText("Installation failed: " + str(payload) + "  Press Install integration to retry.")
            self.say("Installation failed: " + str(payload))
            self.probe()
            return
        lines, ext = payload
        for ln in lines:
            self.say(ln)
        QGuiApplication.clipboard().setText(ext)
        opened = False
        if not self.opened_ext_page:                  # once per installation, never from a refresh or a callback
            self.opened_ext_page = True
            opened = bi.open_extensions_page(self.browser)
        scheme = bi.BROWSERS[self.browser]["page"].split("#")[0]
        if bi.family(self.browser) == "firefox":
            self.progress.setText("The host is registered. The add-on still has to be loaded by you: it is NOT verified yet.")
            self.guide.setText(
                "<b>One step is left, and only you can do it.</b> Firefox does not let a program add an add-on without your approval."
                f"<br>1. On {scheme} {'(opened for you)' if opened else '(open it yourself)'} press <b>Load Temporary Add-on…</b>"
                f"<br>2. Choose <b>manifest.json</b> inside this folder (its path is on your clipboard):<br><b>{ext}</b>"
                "<br>3. Allow the fab.com access it asks for (Firefox: Add-ons &amp; themes, then FabBridge, then Permissions)."
                "<br>A temporary add-on is removed when Firefox closes. To keep it, use Firefox Developer Edition / ESR / Nightly with "
                "<i>xpinstall.signatures.required</i> = false in about:config and open <b>fabbridge-firefox.xpi</b> from the folder above, "
                "or have it signed on addons.mozilla.org (self-distribution)."
                "<br>4. This page updates by itself: “Extension installed” and “Native messaging connection” turn green when it works.")
        else:
            self.progress.setText("The host is registered. The extension still has to be loaded by you: it is NOT verified yet.")
            self.guide.setText(
                f"<b>One step is left, and only you can do it.</b> {self.label} does not let a program add an extension without your approval."
                f"<br>1. On {scheme} {'(opened for you)' if opened else '(open it yourself)'} switch on <b>Developer mode</b> (top right)."
                f"<br>2. Press <b>Load unpacked</b> and choose this folder (its path is on your clipboard):<br><b>{ext}</b>"
                "<br>3. This page updates by itself: “Extension installed” and “Native messaging connection” turn green when it works.")
        self.guide.show()
        self.test = {"phase": "connect", "since": time.time(), "wait": 600, "quiet": True}
        self.probe()

    # ---- test connection / repair / disconnect --------------------------------------------------------------------------------
    def run_test(self) -> None:
        if self.test:
            return
        self.log.clear()
        self.details.show()
        self.b_details.setChecked(True)
        self.say("Testing the chain…")
        st = self.cache or {}
        if not st.get("connected"):
            self.say(f"Not connected yet: asking {self.label} to start without a window so the extension can answer.")
            self.api.start_browser(self.browser)
        self.test = {"phase": "connect", "since": time.time(), "wait": 45}
        self.b_test.setEnabled(False)
        self.probe()

    def _advance_test(self) -> None:
        t, st = self.test, self.cache
        if not t or not st:
            return
        i = self.api.integration
        quiet = t.get("quiet")
        if t["phase"] == "connect":
            if st["connected"]:
                if not quiet:
                    self.say("The extension answered: connected.")
                t.update(phase="ping", t0=time.time())
                self.api.send({"type": "hello_request"}, self.browser)
            elif time.time() - t["since"] > t["wait"]:
                if not quiet:
                    self.say("No answer from the extension. " + self._why_not(st))
                self.test = None
                self.b_test.setEnabled(True)
        elif t["phase"] == "ping":
            if i.last_ok >= t["t0"]:
                if quiet:                              # finishing an install: the link works, nothing more to do
                    self.say("The extension is loaded and connected: verified.")
                    self.progress.setText("Verified: the extension answered FabBridge.")
                    self.guide.hide()
                    self.test = None
                    return
                self.say(f"Round trip FabBridge → host → extension → FabBridge: {int((i.last_ok - t['t0']) * 1000)} ms.")
                t.update(phase="login", t1=time.time())
                self.api.send({"type": "check_login", "request_id": "settings"}, self.browser)
                self.say("Checking whether you are signed in to Fab (an inactive tab opens for a moment)…")
            elif time.time() - t["t0"] > 8:
                self.say("The extension is connected but did not answer a test message.")
                self.test = None
                self.b_test.setEnabled(True)
        elif t["phase"] == "login":
            if i.login_checked >= t["t1"]:
                self.say("Fab login: " + ("signed in." if i.login else "NOT signed in: sign in to Fab in " + self.label + " first."
                                          if i.login is False else "could not be determined. " + i.login_why))
                self.test = None
                self.b_test.setEnabled(True)
            elif time.time() - t["t1"] > 60:
                self.say("The Fab login check timed out.")
                self.test = None
                self.b_test.setEnabled(True)

    def _why_not(self, st: dict) -> str:
        if not st["exe"]:
            return f"{self.label} is not installed."
        if not st["host_installed"]:
            return "The native-messaging host is not correctly registered: press Repair."
        if not st["extension_profiles"]:
            return f"The extension is not loaded in {self.label}: press Install and follow the steps."
        if not st["extension_profiles"][0]["enabled"]:
            return "The extension is switched off on the extensions page."
        return f"Is {self.label} running? If you only just added the extension, restart {self.label} once."

    def repair(self) -> None:
        if self.installing or not _INSTALL_LOCK.acquire(blocking=False):
            self.progress.setText("An installation is already running.")
            return
        self.installing = True
        self.log.clear()
        self.details.show()
        self.b_details.setChecked(True)
        self.say("Repairing: rewriting the host files, re-registering, preparing a fresh copy of the extension…")
        browser = self.browser

        def work():
            bi.uninstall_host(browser)
            bi.install_host(browser)
            return [], str(bi.stage_extension(browser=browser))
        bus = self.bus

        def done(res):
            _INSTALL_LOCK.release()
            bus.installed.emit(res[0], res[1])
        self.repairing = True
        self.pool.start(_Job(work, done))

    def disconnect(self) -> None:
        bi.uninstall_host(self.browser)
        self.api.send({"type": "disconnect"}, self.browser)
        self.say(f"Unregistered the host for {self.label}. The extension can no longer start it and FabBridge will not use {self.label}. "
                 "Press Install to set it up again. (The extension itself stays in the browser.)")
        self.test = None
        self.probe()
