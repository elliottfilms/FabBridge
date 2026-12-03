"""The browser integration as the user sees it: is Chrome installed, is the native-messaging host registered correctly, is the
extension loaded, are they talking, and what to do next. Chrome is the default; Edge, Chromium and Firefox (Linux) are optional
targets and are never used unless chosen.

Three separate components, verified separately (installing one never implies the other):
  1. the browser itself            (chrome.exe found, version)
  2. the native-messaging host     (registry value -> manifest JSON -> launcher .bat -> python + host.py, allowed extension id)
  3. the extension                 (found in a Chrome profile's Preferences; and, definitively, connected to FabBridge)
"Connected" is only claimed when the extension itself has said hello over the authenticated bridge.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from functools import lru_cache
from dataclasses import dataclass, field
from pathlib import Path

from ..native_host import install as nh, registry

LINUX = nh.LINUX
BROWSERS = {
    "chrome": {"label": "Google Chrome", "exe": ("Google", "Chrome", "Application", "chrome.exe"), "data": ("Google", "Chrome", "User Data"),
               "key": nh.REG_KEY, "beacon": r"HKCU\Software\Google\Chrome\BLBeacon", "family": "chromium",
               "bins": ("google-chrome", "google-chrome-stable", "chrome"), "linux_data": (".config", "google-chrome"),
               "page": "chrome://extensions"},
    "edge": {"label": "Microsoft Edge", "exe": ("Microsoft", "Edge", "Application", "msedge.exe"), "data": ("Microsoft", "Edge", "User Data"),
             "key": nh.EDGE_KEY, "beacon": r"HKCU\Software\Microsoft\Edge\BLBeacon", "family": "chromium",
             "bins": ("microsoft-edge", "microsoft-edge-stable"), "linux_data": (".config", "microsoft-edge"),
             "page": "edge://extensions"},
}
if LINUX:                                                    # Linux-only targets (no Windows install locations to describe)
    BROWSERS["chromium"] = {"label": "Chromium", "family": "chromium", "bins": ("chromium", "chromium-browser"),
                            "linux_data": (".config", "chromium"), "page": "chrome://extensions"}
    BROWSERS["firefox"] = {"label": "Mozilla Firefox", "family": "firefox", "bins": ("firefox", "firefox-esr"),
                           "linux_data": (".mozilla", "firefox"), "page": "about:debugging#/runtime/this-firefox"}


def family(browser: str) -> str:
    return BROWSERS.get(browser, BROWSERS["chrome"]).get("family", "chromium")


def browser_exe(browser: str = "chrome") -> str | None:
    spec = BROWSERS[browser]
    if LINUX:
        for name in spec["bins"]:
            found = shutil.which(name)
            if found:
                return found
        return None
    if "exe" not in spec:
        return None
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base and (Path(base).joinpath(*spec["exe"])).is_file():
            return str(Path(base).joinpath(*spec["exe"]))
    for hive in ("HKLM", "HKCU"):
        p = registry.read(rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{spec['exe'][-1]}", "", hive)
        if p and Path(p.strip('"')).is_file():
            return p.strip('"')
    return shutil.which(spec["exe"][-1])


@lru_cache(maxsize=8)
def _linux_version(exe: str) -> str:
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"\d+(?:\.\d+)+", out)
    return m.group(0) if m else ""


def browser_version(browser: str = "chrome") -> str:
    if LINUX:
        exe = browser_exe(browser)
        return _linux_version(exe) if exe else ""
    if sys.platform != "win32" or "beacon" not in BROWSERS[browser]:
        return ""
    return registry.read(BROWSERS[browser]["beacon"].split("\\", 1)[1], "version") or ""


def user_data_dir(browser: str = "chrome") -> Path | None:
    if LINUX:
        return Path.home().joinpath(*BROWSERS[browser]["linux_data"])
    base = os.environ.get("LOCALAPPDATA")
    return Path(base).joinpath(*BROWSERS[browser]["data"]) if base and "data" in BROWSERS[browser] else None


def _firefox_profiles(root: Path, ext_id: str) -> list[dict]:
    """Firefox keeps installed add-ons in <profile>/extensions.json. (A temporary add-on from about:debugging is not written
    there, so it is only known once it has said hello over the bridge.)"""
    out: list[dict] = []
    for prof in sorted(p for p in root.iterdir() if p.is_dir()):
        f = prof / "extensions.json"
        if not f.is_file():
            continue
        try:
            addons = json.loads(f.read_text(encoding="utf-8")).get("addons", [])
        except (OSError, ValueError):
            continue
        for a in addons:
            if a.get("id") == ext_id:
                out.append({"profile": prof.name, "enabled": bool(a.get("active")) and not a.get("userDisabled"),
                            "path": a.get("path", ""), "version": str(a.get("version") or "")})
    return out


def extension_in_profiles(ext_id: str, browser: str = "chrome", data_dir: Path | None = None) -> list[dict]:
    """Where the browser's own profile files say the extension is installed: [{profile, enabled, path, version}].
    Only the extension's own entry is read from Preferences (never cookies, logins or history)."""
    root = data_dir or user_data_dir(browser)
    out: list[dict] = []
    if not root or not root.is_dir():
        return out
    if family(browser) == "firefox":
        return _firefox_profiles(root, nh.FIREFOX_ID)
    for prof in sorted(p for p in root.iterdir() if p.is_dir() and (p.name == "Default" or p.name.startswith("Profile "))):
        for fn in ("Secure Preferences", "Preferences"):
            f = prof / fn
            if not f.is_file():
                continue
            try:
                ent = json.loads(f.read_text(encoding="utf-8")).get("extensions", {}).get("settings", {}).get(ext_id)
            except (OSError, ValueError):
                continue
            if ent:
                out.append({"profile": prof.name, "enabled": not ent.get("disable_reasons") and ent.get("state", 1) != 0,
                            "path": ent.get("path", ""), "version": (ent.get("manifest") or {}).get("version", "")})
                break
    return out


def host_checks(browser: str = "chrome", directory: Path | None = None) -> list[tuple[str, bool, str]]:
    """Every link of the registration chain, so a failure says WHICH part is wrong."""
    out: list[tuple[str, bool, str]] = []
    try:
        reg = nh.registered_for(browser)
    except OSError as exc:
        reg = None
        out.append(("Registry", False, f"could not read the registry: {exc}"))
    missing = (str(nh.linux_manifest_path(browser)) if LINUX else BROWSERS[browser].get("key", "")) + " is missing"
    out.append(("Manifest registration" if LINUX else "Registry entry", bool(reg), reg or missing))
    if not reg:
        return out
    mp = Path(reg)
    out.append(("Manifest file", mp.is_file(), str(mp)))
    if not mp.is_file():
        return out
    try:
        mf = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        out.append(("Manifest JSON", False, f"unreadable: {exc}"))
        return out
    out.append(("Host name", mf.get("name") == nh.HOST_NAME, str(mf.get("name"))))
    if family(browser) == "firefox":
        out.append(("Allowed add-on id", nh.FIREFOX_ID in (mf.get("allowed_extensions") or []),
                    ", ".join(mf.get("allowed_extensions") or []) or "none"))
    else:
        want = f"chrome-extension://{nh.extension_id()}/"
        out.append(("Allowed extension id", want in (mf.get("allowed_origins") or []), ", ".join(mf.get("allowed_origins") or []) or "none"))
    out.append(("Message protocol", mf.get("type") == "stdio", f"type {mf.get('type')}"))
    launcher = Path(mf.get("path", ""))
    out.append(("Launcher", launcher.is_file(), str(launcher)))
    if launcher.is_file():
        text = launcher.read_text(encoding="utf-8" if LINUX else "ascii", errors="replace")
        if LINUX:
            out.append(("Launcher is executable", os.access(launcher, os.X_OK), str(launcher)))
            parts = re.findall(r'"([^"]+)"', text)
            files = [Path(x) for x in parts if x.startswith("/")]            # the interpreter and host.py ("$@" is not a file)
        else:
            parts = [p for p in text.replace("%*", "").split('"') if p.strip() and not p.strip().startswith("@")]
            files = [Path(x) for x in parts if x.lower().endswith((".exe", ".py"))]
        for f in files:
            out.append(("Launcher target", f.is_file(), str(f)))
    return out


@dataclass
class Link:
    browser: str = ""
    browser_version: str = ""
    extension_version: str = ""
    since: float = 0.0


@dataclass
class Integration:
    """Runtime state: fed with the extension's messages, asked for a status snapshot by the Settings page."""
    browser: str = "chrome"
    links: dict[str, Link] = field(default_factory=dict)       # browser name -> its live link
    last_ok: float = 0.0                                       # last message that proves the extension answered
    login: bool | None = None                                  # Fab sign-in seen by the extension (None = not checked)
    login_checked: float = 0.0
    login_why: str = ""
    last_error: str = ""
    store: Path | None = None                                  # where last_ok survives a restart of FabBridge

    def load(self) -> None:
        try:
            self.last_ok = float(json.loads(self.store.read_text(encoding="utf-8")).get("last_ok", 0)) if self.store else 0.0
        except (OSError, ValueError, AttributeError):
            pass

    def _mark(self) -> None:
        self.last_ok = time.time()
        if self.store:
            try:
                self.store.write_text(json.dumps({"last_ok": self.last_ok}), encoding="utf-8")
            except OSError:
                pass

    def on_browser(self, m: dict) -> None:
        t, b = m.get("type"), m.get("_browser") or ""
        if t == "_connected":
            self._mark()
        elif t == "hello":
            b = str(m.get("browser") or b or "chromium").lower()
            self.links[b] = Link(b, str(m.get("browser_version") or ""), str(m.get("extension_version") or ""), time.time())
            self._mark()
            self.last_error = ""
        elif t == "login_state":
            self.login, self.login_checked, self.login_why = m.get("signed_in"), time.time(), str(m.get("why") or "")
            self._mark()
        elif t in ("listing", "progress", "download_started", "download_complete", "download_failed", "needs_user"):
            self._mark()

    # -- the snapshot the Settings page shows ---------------------------------------------------------------------------
    def status(self, links_now: list[dict] | None = None, data_dir: Path | None = None) -> dict:
        b = self.browser
        spec = BROWSERS.get(b, BROWSERS["chrome"])
        exe = browser_exe(b)
        checks = host_checks(b)
        host_ok = bool(checks) and all(ok for _, ok, _ in checks)
        ext = extension_in_profiles(nh.extension_id(), b, data_dir)
        live = {x["browser"] for x in (links_now or [])}
        link = self.links.get(b) if (b in live or links_now is None) else None
        other = sorted(x for x in live if x != b and x)
        if not exe:
            state, text = "not_installed", f"{spec['label']} is not installed."
        elif link:
            state, text = "connected", f"Connected to {spec['label']}."
        elif not host_ok:
            state, text = "error" if any(ok for _, ok, _ in checks) else "installed", \
                "The native-messaging host is not (correctly) registered. Press Install or Repair."
        elif not ext:
            state, text = "installed", f"The extension is not loaded in {spec['label']} yet. Press Install, then follow the steps."
        else:
            en = [e for e in ext if e["enabled"]]
            state = "installed"
            text = (f"The extension is loaded but not connected: {spec['label']} may not be running, or the extension was just added. "
                    "Press Connect or Test Connection." if en else f"The extension is installed but switched off in {spec['label']}.")
        if other and not link:
            text += f" (A different browser, {', '.join(other)}, is connected but {spec['label']} is selected, so it is not used.)"
        return {"browser": b, "label": spec["label"], "state": state, "text": text, "exe": exe or "", "version": browser_version(b) if exe else "",
                "host_installed": host_ok, "host_checks": checks, "extension_profiles": ext,
                "extension_version": link.extension_version if link else (ext[0]["version"] if ext else ""),
                "extension_expected": json.loads((nh.EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))["version"],
                "extension_id": nh.FIREFOX_ID if family(b) == "firefox" else nh.extension_id(),
                "connected": bool(link), "last_ok": self.last_ok, "login": self.login, "login_checked": self.login_checked,
                "login_why": self.login_why, "other_connected": other}


def firefox_manifest(chrome_manifest: dict) -> dict:
    """The same extension for Firefox: Firefox has no service worker (it uses an event page), ignores Chrome's "key", and wants an
    add-on id for native messaging. Everything else (nativeMessaging, downloads, scripting, alarms, storage.session) is the same."""
    m = dict(chrome_manifest)
    m.pop("key", None)
    m.pop("minimum_chrome_version", None)
    m["background"] = {"scripts": ["background.js"]}
    m["browser_specific_settings"] = {"gecko": {"id": nh.FIREFOX_ID, "strict_min_version": "115.0"}}
    return m


def stage_extension(dest: Path | None = None, browser: str = "chrome") -> Path:
    """Copy the extension to a stable folder (the browser remembers an unpacked extension by path: the repo folder may move).
    For Firefox the copy gets a Firefox-flavoured manifest.json and an .xpi next to it."""
    ff = family(browser) == "firefox"
    dest = dest or (nh.native_dir().parent / ("firefox-extension" if ff else "chrome-extension"))
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(nh.EXTENSION_DIR, dest, ignore=shutil.ignore_patterns("*.map", "__pycache__", "tests"))
    if ff:
        mf = dest / "manifest.json"
        mf.write_text(json.dumps(firefox_manifest(json.loads(mf.read_text(encoding="utf-8"))), indent=2), encoding="utf-8")
        xpi = dest.parent / "fabbridge-firefox.xpi"
        with zipfile.ZipFile(xpi, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(dest.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(dest).as_posix())
    return dest


def open_extensions_page(browser: str = "chrome") -> bool:
    """Open the browser's extensions page (visible: this is a step the user has to do themselves)."""
    exe = browser_exe(browser)
    if not exe:
        return False
    try:
        subprocess.Popen([exe, BROWSERS[browser]["page"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def install_host(browser: str = "chrome") -> Path:
    """Write manifest + launcher and register for the chosen browser ONLY (the others are not touched)."""
    return nh.install(browsers=(browser,))


def uninstall_host(browser: str = "chrome") -> None:
    nh.remove(browsers=(browser,))


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Prepare the FabBridge browser extension folder for a browser.")
    ap.add_argument("--stage", choices=sorted(BROWSERS), required=True)
    a = ap.parse_args(argv)
    d = stage_extension(browser=a.stage)
    print(f"extension folder: {d}")
    if family(a.stage) == "firefox":
        print(f"add-on package:   {d.parent / 'fabbridge-firefox.xpi'}  (unsigned: see INSTALL.txt for how Firefox accepts it)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
