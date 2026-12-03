#!/usr/bin/env python3
"""Let one Firefox ESR profile accept the unsigned FabBridge add-on (the .xpi that FabBridge prepares).

    python3 packaging/linux/firefox_esr_profile.py                  apply to the default profile
    python3 packaging/linux/firefox_esr_profile.py --profile DIR    apply to a specific profile folder
    python3 packaging/linux/firefox_esr_profile.py --list           show profiles and what is set
    python3 packaging/linux/firefox_esr_profile.py --remove         undo it (restores the profile's own setting)
    add --dry-run to preview, --force to continue on a Firefox that is not ESR (it will not work there).

What it does, and nothing more: writes ONE preference, xpinstall.signatures.required = false, into the profile's user.js
inside a marked block (a backup of user.js is kept). Only ESR, Developer Edition and Nightly honour it; release Firefox ignores
it. It turns off the signature check for EVERY add-on in that profile, so use a profile you are happy with that for.
It does not install the add-on: after running it, open the .xpi and approve Firefox's own prompt:
    firefox ~/.config/FabBridge/fabbridge-firefox.xpi
Firefox must be closed while this runs (it rewrites prefs on exit). Python standard library only; no root.
"""
from __future__ import annotations

import argparse
import configparser
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BEGIN = "// >>> FabBridge (managed block: remove with firefox_esr_profile.py --remove)"
END = "// <<< FabBridge"
BLOCK = f'{BEGIN}\nuser_pref("xpinstall.signatures.required", false);\n{END}\n'
PATTERN = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)
ROOTS = (Path.home() / ".mozilla" / "firefox", Path.home() / ".config" / "mozilla" / "firefox")


def firefox_root() -> Path | None:
    return next((r for r in ROOTS if (r / "profiles.ini").is_file()), None)


def profiles() -> list[tuple[str, Path, bool]]:
    """[(name, folder, is_default)] from profiles.ini. The profile Firefox actually opens is the one named by an [Install...]
    section (that is what a launch uses); the old "Default=1" flag only matters when there is no such section."""
    root = firefox_root()
    if not root:
        return []
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(root / "profiles.ini")
    installs = {cp[s].get("Default") for s in cp.sections() if s.startswith("Install") and cp[s].get("Default")}
    out = []
    for s in cp.sections():
        if not s.startswith("Profile"):
            continue
        path = cp[s].get("Path", "")
        folder = root / path if cp[s].get("IsRelative", "1") == "1" else Path(path)
        flagged = (path in installs) if installs else cp[s].get("Default") == "1"
        out.append((cp[s].get("Name", s), folder, flagged))
    return out


def default_profile() -> Path | None:
    ps = profiles()
    for _, folder, is_default in ps:
        if is_default and folder.is_dir():
            return folder
    return ps[0][1] if len(ps) == 1 else None


def firefox_version() -> str:
    exe = shutil.which("firefox") or shutil.which("firefox-esr")
    if not exe:
        return ""
    try:
        return subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def is_running(profile: Path) -> bool:
    """Firefox keeps `lock` (a symlink to ip:+pid) or `.parentlock` in the profile while it uses it."""
    lock = profile / "lock"
    if lock.is_symlink():
        m = re.search(r"\+(\d+)$", os.readlink(lock))
        return bool(m) and Path(f"/proc/{m.group(1)}").exists()
    return False


def is_set(profile: Path) -> bool:
    f = profile / "user.js"
    return f.is_file() and BEGIN in f.read_text(encoding="utf-8", errors="replace")


def apply(profile: Path, dry: bool) -> str:
    f = profile / "user.js"
    old = f.read_text(encoding="utf-8") if f.is_file() else ""
    new = PATTERN.sub("", old)
    new = new + ("" if not new or new.endswith("\n") else "\n") + BLOCK
    if dry:
        return f"[dry-run] would write the FabBridge block to {f}"
    if f.is_file():
        shutil.copy2(f, profile / "user.js.fabbridge-backup")
    f.write_text(new, encoding="utf-8")
    return f"wrote xpinstall.signatures.required=false to {f}" + (" (backup: user.js.fabbridge-backup)" if old else "")


def remove(profile: Path, dry: bool) -> str:
    f = profile / "user.js"
    if not is_set(profile):
        return f"nothing to remove in {f}"
    if dry:
        return f"[dry-run] would remove the FabBridge block from {f}"
    text = PATTERN.sub("", f.read_text(encoding="utf-8"))
    if text.strip():
        f.write_text(text, encoding="utf-8")
    else:
        f.unlink()
    # Firefox copies user.js values into prefs.js on startup; drop that copy so the profile really goes back to the default.
    prefs = profile / "prefs.js"
    if prefs.is_file():
        lines = prefs.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        prefs.write_text("".join(ln for ln in lines if '"xpinstall.signatures.required"' not in ln), encoding="utf-8")
    return f"removed the FabBridge block from {f} and the stored copy from prefs.js"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", type=Path, help="profile folder (default: the default profile from profiles.ini)")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="continue even if Firefox does not report itself as ESR")
    a = ap.parse_args(argv)

    if a.list:
        for name, folder, d in profiles():
            print(f"{'*' if d else ' '} {name:20} {folder}  {'[FabBridge pref set]' if is_set(folder) else ''}")
        print("firefox:", firefox_version() or "not found")
        return 0

    profile = a.profile or default_profile()
    if not profile or not profile.is_dir():
        print("error: no Firefox profile found. Start Firefox once, or pass --profile DIR (see --list).", file=sys.stderr)
        return 1
    if is_running(profile):
        print(f"error: Firefox is using {profile}. Close it first (it rewrites its preferences on exit).", file=sys.stderr)
        return 1
    if a.remove:
        print(remove(profile, a.dry_run))
        return 0

    ver = firefox_version()
    if not a.force and "esr" not in ver.lower() and "dev" not in ver.lower() and "nightly" not in ver.lower():
        print(f"error: this Firefox ({ver or 'not found'}) does not look like ESR, Developer Edition or Nightly. Release Firefox "
              "ignores the setting, so the unsigned add-on would still be refused. Use --force to apply it anyway.", file=sys.stderr)
        return 1
    print(f"profile: {profile}\nfirefox: {ver}")
    print(apply(profile, a.dry_run))
    xpi = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "FabBridge" / "fabbridge-firefox.xpi"
    print(f"\nNext: start Firefox on this profile and open the add-on, then approve the prompt:\n    firefox {xpi}"
          + ("" if xpi.is_file() else "\n(the .xpi does not exist yet: run  sh packaging/linux/install.sh --no-venv --no-desktop --browser firefox)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
