"""The browser integration as the user sees it: is Chrome installed, is the native-messaging host registered correctly, is the
extension loaded, are they talking, and what to do next. Chrome is the default; Edge is an optional second target and is never
used unless chosen.

Three separate components, verified separately (installing one never implies the other):
  1. the browser itself            (chrome.exe found, version)
  2. the native-messaging host     (registry value -> manifest JSON -> launcher .bat -> python + host.py, allowed extension id)
  3. the extension                 (found in a Chrome profile's Preferences; and, definitively, connected to FabBridge)
"Connected" is only claimed when the extension itself has said hello over the authenticated bridge.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..native_host import install as nh, registry

BROWSERS = {
    "chrome": {"label": "Google Chrome", "exe": ("Google", "Chrome", "Application", "chrome.exe"), "data": ("Google", "Chrome", "User Data"),
               "key": nh.REG_KEY, "beacon": r"HKCU\Software\Google\Chrome\BLBeacon"},
    "edge": {"label": "Microsoft Edge", "exe": ("Microsoft", "Edge", "Application", "msedge.exe"), "data": ("Microsoft", "Edge", "User Data"),
             "key": nh.EDGE_KEY, "beacon": r"HKCU\Software\Microsoft\Edge\BLBeacon"},
}


def browser_exe(browser: str = "chrome") -> str | None:
    spec = BROWSERS[browser]
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base and (Path(base).joinpath(*spec["exe"])).is_file():
            return str(Path(base).joinpath(*spec["exe"]))
    for hive in ("HKLM", "HKCU"):
        p = registry.read(rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{spec['exe'][-1]}", "", hive)
        if p and Path(p.strip('"')).is_file():
            return p.strip('"')
    return shutil.which(spec["exe"][-1])


def browser_version(browser: str = "chrome") -> str:
    if sys.platform != "win32":
        return ""
    return registry.read(BROWSERS[browser]["beacon"].split("\\", 1)[1], "version") or ""


def user_data_dir(browser: str = "chrome") -> Path | None:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base).joinpath(*BROWSERS[browser]["data"]) if base else None


def extension_in_profiles(ext_id: str, browser: str = "chrome", data_dir: Path | None = None) -> list[dict]:
    """Where the browser's own profile files say the extension is installed: [{profile, enabled, path, version}].
    Only the extension's own entry is read from Preferences (never cookies, logins or history)."""
    root = data_dir or user_data_dir(browser)
    out: list[dict] = []
    if not root or not root.is_dir():
        return out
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
    key = BROWSERS[browser]["key"]
    try:
        reg = nh.registered(key)
    except OSError as exc:
        reg = None
        out.append(("Registry", False, f"could not read the registry: {exc}"))
    out.append(("Registry entry", bool(reg), reg or f"{key} is missing"))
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
    want = f"chrome-extension://{nh.extension_id()}/"
    out.append(("Allowed extension id", want in (mf.get("allowed_origins") or []), ", ".join(mf.get("allowed_origins") or []) or "none"))
    out.append(("Message protocol", mf.get("type") == "stdio", f"type {mf.get('type')}"))
    bat = Path(mf.get("path", ""))
    out.append(("Launcher", bat.is_file(), str(bat)))
    if bat.is_file():
        text = bat.read_text(encoding="ascii", errors="replace")
        parts = [p for p in text.replace("%*", "").split('"') if p.strip() and not p.strip().startswith("@")]
        files = [Path(p) for p in parts if p.lower().endswith((".exe", ".py"))]
        for p in files:
            out.append(("Launcher target", p.is_file(), str(p)))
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
            state, text = "installed", "The extension is not loaded in Chrome yet. Press Install, then follow the steps."
        else:
            en = [e for e in ext if e["enabled"]]
            state = "installed"
            text = ("The extension is loaded but not connected: Chrome may not be running, or the extension was just added. "
                    "Press Connect or Test Connection." if en else "The extension is installed but switched off in Chrome.")
        if other and not link:
            text += f" (A different browser, {', '.join(other)}, is connected but {spec['label']} is selected, so it is not used.)"
        return {"browser": b, "label": spec["label"], "state": state, "text": text, "exe": exe or "", "version": browser_version(b) if exe else "",
                "host_installed": host_ok, "host_checks": checks, "extension_profiles": ext,
                "extension_version": link.extension_version if link else (ext[0]["version"] if ext else ""),
                "extension_expected": json.loads((nh.EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))["version"],
                "connected": bool(link), "last_ok": self.last_ok, "login": self.login, "login_checked": self.login_checked,
                "login_why": self.login_why, "other_connected": other}


def stage_extension(dest: Path | None = None) -> Path:
    """Copy the extension to a stable folder (Chrome remembers an unpacked extension by path: the repo folder may move)."""
    dest = dest or (nh.native_dir().parent / "chrome-extension")
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(nh.EXTENSION_DIR, dest, ignore=shutil.ignore_patterns("*.map", "__pycache__", "tests"))
    return dest


def open_extensions_page(browser: str = "chrome") -> bool:
    """Open chrome://extensions in the chosen browser (visible: this is a step the user has to do themselves)."""
    exe = browser_exe(browser)
    if not exe:
        return False
    url = "chrome://extensions" if browser == "chrome" else "edge://extensions"
    try:
        subprocess.Popen([exe, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def install_host(browser: str = "chrome") -> Path:
    """Write manifest + launcher and register for the chosen browser ONLY (Edge is not touched when Chrome is chosen)."""
    return nh.install(browsers=(browser,))


def uninstall_host(browser: str = "chrome") -> None:
    nh.remove(browsers=(browser,))
