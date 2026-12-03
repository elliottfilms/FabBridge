"""Register (or remove) FabBridge's native-messaging host for the current user (Windows, and Linux for Chrome / Chromium /
Edge / Firefox).

    python -m fabbridge.native_host.install [--browser chrome|chromium|edge|firefox ...]   register (default: chrome)
    python -m fabbridge.native_host.install --remove [--browser ...]                      unregister
    python -m fabbridge.native_host.install --status

Windows: a manifest + launcher under %APPDATA%\\FabBridge\\native, pointed at by one HKCU registry value (no admin rights).
Linux:   a launcher script under ~/.config/FabBridge/native and one manifest per browser in that browser's own per-user
         NativeMessagingHosts folder (~/.config/google-chrome/..., ~/.mozilla/native-messaging-hosts/, ...). No root, nothing
         system-wide.
The manifest allows exactly one caller: the FabBridge extension (Chrome: its id is fixed by the public key in
chrome-extension/manifest.json; Firefox: the fixed add-on id below). Other extensions cannot start the host.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

from . import registry

HOST_NAME = "com.fabbridge.host"
REG_KEY = rf"HKCU\Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"
EDGE_KEY = rf"HKCU\Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}"     # Edge runs the same extension
ROOT = Path(__file__).resolve().parents[3]
EXTENSION_DIR = ROOT / "chrome-extension"
FIREFOX_ID = "fabbridge@fabbridge.local"                # the add-on id Firefox checks against "allowed_extensions"
LINUX = sys.platform.startswith("linux")
# Per-user native-messaging folders on Linux. Chrome-family browsers read <config>/<browser>/NativeMessagingHosts, Firefox
# reads ~/.mozilla/native-messaging-hosts. (Snap / Flatpak builds sandbox these folders and are not covered.)
LINUX_DIRS = {
    "chrome": (".config", "google-chrome", "NativeMessagingHosts"),
    "chromium": (".config", "chromium", "NativeMessagingHosts"),
    "edge": (".config", "microsoft-edge", "NativeMessagingHosts"),
    "firefox": (".mozilla", "native-messaging-hosts"),
}
ALL_BROWSERS = tuple(LINUX_DIRS) if LINUX else ("chrome", "edge")


def extension_id(manifest_path: Path = EXTENSION_DIR / "manifest.json") -> str:
    """Chrome derives an extension's id from its public key: first 16 bytes of SHA-256, hex mapped 0-9a-f -> a-p."""
    key = json.loads(manifest_path.read_text(encoding="utf-8"))["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def native_dir() -> Path:
    from fabbridge.protocol import config_dir
    return config_dir() / "native"


def python_for_host() -> str:
    exe = Path(sys.executable)
    cand = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe     # the host needs stdio: not pythonw
    venv = ROOT / ".venv" / "bin" / "python"
    if LINUX and venv.is_file() and not (exe.parent / "activate").exists():              # CLI run with a system Python: use the app's venv
        return str(venv)
    return str(cand)


def linux_manifest_path(browser: str) -> Path:
    return Path.home().joinpath(*LINUX_DIRS[browser]) / f"{HOST_NAME}.json"


def _manifest(browser: str, launcher: Path, ext_id: str | None) -> dict:
    m = {"name": HOST_NAME, "description": "FabBridge: connects the browser extension to the FabBridge desktop app",
         "path": str(launcher), "type": "stdio"}
    if browser == "firefox":
        m["allowed_extensions"] = [FIREFOX_ID]
    else:
        m["allowed_origins"] = [f"chrome-extension://{ext_id or extension_id()}/"]
    return m


def write_files(directory: Path, python: str | None = None, ext_id: str | None = None, browser: str = "chrome") -> Path:
    """Write the launcher into `directory` and the manifest for `browser`. On Windows the manifest sits next to the launcher
    (the registry points at it); on Linux it goes into the browser's NativeMessagingHosts folder unless `directory` is given
    explicitly, in which case everything stays in `directory` (tests, previews)."""
    directory.mkdir(parents=True, exist_ok=True)
    host_py = Path(__file__).resolve().with_name("host.py")
    if LINUX:
        launcher = directory / "fabbridge_host.sh"
        launcher.write_text(f'#!/bin/sh\nexec "{python or python_for_host()}" "{host_py}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        manifest = directory / f"{HOST_NAME}.{browser}.json"
    else:
        launcher = directory / "fabbridge_host.bat"
        launcher.write_text(f'@echo off\r\n"{python or python_for_host()}" "{host_py}" %*\r\n', encoding="ascii")
        manifest = directory / f"{HOST_NAME}.json"
    manifest.write_text(json.dumps(_manifest(browser, launcher, ext_id), indent=2), encoding="utf-8")
    return manifest


def _sub(key: str) -> str:
    return key.split("\\", 1)[1]                      # "HKCU\\Software\\..." -> "Software\\..."


def registered(key: str = REG_KEY) -> str | None:
    """The manifest path registered under key (HKCU), or None. Read in-process: no subprocess, so no console window can flash."""
    return registry.read(_sub(key))


def registered_for(browser: str) -> str | None:
    """Where `browser` finds the host manifest right now (registry value on Windows, manifest file on Linux), or None."""
    if LINUX:
        p = linux_manifest_path(browser) if browser in LINUX_DIRS else None
        return str(p) if p and p.is_file() else None
    return registered(KEYS[browser]) if browser in KEYS else None


KEYS = {"chrome": REG_KEY, "edge": EDGE_KEY}


def install(browsers=("chrome",)) -> Path:
    """Register for the named browsers (Chrome by default; others only when asked for). Returns the last manifest path."""
    last = None
    for b in browsers:
        if LINUX:
            if b not in LINUX_DIRS:
                raise OSError(f"unknown browser {b!r}")
            target = linux_manifest_path(b)
            try:
                write_files(native_dir(), browser=b)                                  # launcher (shared) + a copy of the manifest
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text((native_dir() / f"{HOST_NAME}.{b}.json").read_text(encoding="utf-8"), encoding="utf-8")
            except OSError as exc:
                raise OSError(f"could not register the host for {b}: {exc}") from exc
            last = target
        else:
            last = write_files(native_dir(), browser=b)
            try:
                registry.write_default(_sub(KEYS[b]), str(last))
            except OSError as exc:
                raise OSError(f"could not register the host for {b}: {exc}") from exc
        if registered_for(b) != str(last):
            raise OSError(f"registration for {b} did not stick (read back: {registered_for(b)})")
    return last


def remove(browsers=None) -> None:
    for b in (browsers or ALL_BROWSERS):
        if LINUX:
            try:
                linux_manifest_path(b).unlink()
            except OSError:
                pass
        elif b in KEYS:
            registry.delete(_sub(KEYS[b]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--browser", action="append", choices=sorted(set(ALL_BROWSERS)),
                    help="browser to act on (repeatable; default: chrome; with --remove: all)")
    a = ap.parse_args(argv)
    if sys.platform != "win32" and not LINUX:
        print("The browser integration installer supports Windows and Linux.")
        return 2
    if a.status:
        for b in ALL_BROWSERS:
            print(f"{b:9} registered: {registered_for(b) or 'no'}")
        print("chrome extension id:", extension_id(), "| firefox add-on id:", FIREFOX_ID)
        return 0
    if a.remove:
        remove(a.browser)
        print("removed")
        return 0
    browsers = tuple(a.browser or ("chrome",))
    for b in browsers:
        m = install((b,))
        print(f"registered {HOST_NAME} for {b}\n  manifest: {m}")
    if "firefox" in browsers:
        print("Firefox: build the add-on with  python -m fabbridge.backend.browser_integration --stage firefox  (see INSTALL.txt)")
    if set(browsers) - {"firefox"}:
        print(f"Chrome-family: load the extension: chrome://extensions > Developer mode > Load unpacked > {EXTENSION_DIR}\n"
              f"  allowed extension id: {extension_id()}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    raise SystemExit(main())
