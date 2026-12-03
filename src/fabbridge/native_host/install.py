"""Register (or remove) FabBridge's Chrome native-messaging host for the current Windows user.

    python -m fabbridge.native_host.install            register
    python -m fabbridge.native_host.install --remove   unregister
    python -m fabbridge.native_host.install --status

Writes a manifest + launcher under %APPDATA%\\FabBridge\\native and points Chrome at it with one HKCU registry value (via
reg.exe; no admin rights, nothing system-wide). The manifest allows exactly one caller: the FabBridge extension, whose id is
fixed by the public key in chrome-extension/manifest.json. Other extensions cannot start the host.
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
    return str(cand)


def write_files(directory: Path, python: str | None = None, ext_id: str | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    host_py = Path(__file__).resolve().with_name("host.py")
    bat = directory / "fabbridge_host.bat"
    bat.write_text(f'@echo off\r\n"{python or python_for_host()}" "{host_py}" %*\r\n', encoding="ascii")
    manifest = directory / f"{HOST_NAME}.json"
    manifest.write_text(json.dumps({
        "name": HOST_NAME, "description": "FabBridge: connects the Chrome extension to the FabBridge desktop app",
        "path": str(bat), "type": "stdio", "allowed_origins": [f"chrome-extension://{ext_id or extension_id()}/"]}, indent=2),
        encoding="utf-8")
    return manifest


def _sub(key: str) -> str:
    return key.split("\\", 1)[1]                      # "HKCU\Software\..." -> "Software\..."


def registered(key: str = REG_KEY) -> str | None:
    """The manifest path registered under key (HKCU), or None. Read in-process: no subprocess, so no console window can flash."""
    return registry.read(_sub(key))


KEYS = {"chrome": REG_KEY, "edge": EDGE_KEY}


def install(browsers=("chrome",)) -> Path:
    """Register for the named browsers (Chrome by default; Edge only when asked for)."""
    manifest = write_files(native_dir())
    for b in browsers:
        try:
            registry.write_default(_sub(KEYS[b]), str(manifest))
        except OSError as exc:
            raise OSError(f"could not register the host for {b}: {exc}") from exc
        if registered(KEYS[b]) != str(manifest):
            raise OSError(f"registration for {b} did not stick (read back: {registered(KEYS[b])})")
    return manifest


def remove(browsers=("chrome", "edge")) -> None:
    for b in browsers:
        registry.delete(_sub(KEYS[b]))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args(argv)
    if sys.platform != "win32":
        print("The Chrome integration installer is for Windows.")
        return 2
    if a.status:
        print("registered:", registered() or "no", "| extension id:", extension_id())
        return 0
    if a.remove:
        remove()
        print("removed")
        return 0
    m = install()
    print(f"registered {HOST_NAME}\n  manifest: {m}\n  allowed extension id: {extension_id()}\n"
          f"Now load the extension: chrome://extensions > Developer mode > Load unpacked > {EXTENSION_DIR}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "src"))
    raise SystemExit(main())
