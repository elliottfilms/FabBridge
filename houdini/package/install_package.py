"""Write the FabBridge Houdini package file into a Houdini preferences directory.

Nothing is installed unless you run this; it only ever writes ``packages/fabbridge.json`` and never touches other
packages (e.g. an existing Quixel integration). It refuses to overwrite a *different* file without --force.

    python install_package.py --list                       # show the Houdini preference folders it can find
    python install_package.py --houdini 21.0               # find ~/houdini21.0 (or the OS equivalent) and install
    python install_package.py ~/houdini21.0                # explicit folder (Linux)
    python install_package.py "C:/Users/you/Documents/houdini21.0"          # explicit folder (Windows)
    python install_package.py --houdini 21.0 --remove
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # the houdini/ directory


def package_json(root: Path = ROOT, app: Path | None = None) -> dict:
    """Both variables are always written: FABBRIDGE_HOUDINI (the Houdini scripts) and FABBRIDGE_APP (what the shelf
    button launches). Forward slashes keep UNC (//server/share) and spaced paths valid inside Houdini's JSON."""
    if app is None:
        app = root.parent / "FabBridge.pyw"
    return {"env": [{"FABBRIDGE_HOUDINI": root.as_posix()}, {"FABBRIDGE_APP": app.as_posix()}],
            "path": "$FABBRIDGE_HOUDINI"}


def is_fabbridge_package(d) -> bool:
    """Our own file from an earlier install (any location): it may be updated in place. Anything else is never overwritten."""
    return isinstance(d, dict) and bool(fabbridge_dir(d))


def fabbridge_dir(d) -> str:
    for e in (d.get("env") or []) if isinstance(d, dict) else []:
        if isinstance(e, dict) and "FABBRIDGE_HOUDINI" in e:
            return str(e["FABBRIDGE_HOUDINI"])
    return ""


KNOWN_VERSIONS = ("20.5", "21.0", "21.5", "22.0")


def install_dirs(platform: str | None = None, env: dict | None = None) -> list[Path]:
    """Houdini installation folders (Windows: Side Effects Software, Linux: /opt/hfs*). Never written to."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    out: list[Path] = []
    if platform == "win32":
        for k in ("ProgramFiles", "ProgramW6432"):
            base = env.get(k)
            if base and (Path(base) / "Side Effects Software").is_dir():
                out += sorted((Path(base) / "Side Effects Software").glob("Houdini *"))
    elif platform != "darwin":
        out += sorted(Path("/opt").glob("hfs*"))
    seen, uniq = set(), []
    for p in out:
        if str(p).lower() not in seen:
            seen.add(str(p).lower())
            uniq.append(p)
    return uniq


def version_of(install: Path) -> str | None:
    """'Houdini 22.0.466' / 'hfs21.0.512' -> '22.0' / '21.0'."""
    import re
    m = re.search(r"(\d+\.\d+)(?:\.\d+)?$", install.name)
    return m.group(1) if m else None


def query_prefs(version: str, installs: list[Path] | None = None, timeout: int = 90) -> Path | None:
    """Ask the real Houdini (hython) where its user preference dir is - it honours redirected / network homes
    that a Documents\houdiniX.Y guess gets wrong. Returns None if hython is missing or fails."""
    import subprocess
    for inst in installs if installs is not None else install_dirs():
        if version_of(inst) != version:
            continue
        exe = inst / "bin" / ("hython.exe" if sys.platform == "win32" else "hython")
        if not exe.is_file():
            continue
        try:
            r = subprocess.run([str(exe), "-c", "import hou; print('FBPREFS=' + hou.text.expandString('$HOUDINI_USER_PREF_DIR'))"],
                               capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in (r.stdout or "").splitlines():
            if line.startswith("FBPREFS="):
                v = line[8:].strip()
                if v:
                    return Path(v)
    return None


def prefs_candidates(version: str, home: Path | None = None, platform: str | None = None,
                     env: dict | None = None) -> list[Path]:
    """Where Houdini keeps preferences for ``version`` (e.g. "21.0"), most specific first. Pure and testable."""
    home = home or Path.home()
    platform = platform or sys.platform
    env = os.environ if env is None else env
    out: list[Path] = []
    override = env.get("HOUDINI_USER_PREF_DIR")
    if override:                                    # may contain Houdini's __HVER__ placeholder
        out.append(Path(override.replace("__HVER__", version)))
    if platform == "win32":
        out.append(home / "Documents" / f"houdini{version}")
    elif platform == "darwin":
        out.append(home / "Library" / "Preferences" / "houdini" / version)
    else:
        out.append(home / f"houdini{version}")
    return out


def find_prefs(version: str, query: bool = True, **kw) -> Path | None:
    """HOUDINI_USER_PREF_DIR, then Houdini's own answer (hython), then the standard locations."""
    cands = prefs_candidates(version, **kw)
    env = kw.get("env")
    env = os.environ if env is None else env
    first = env.get("HOUDINI_USER_PREF_DIR") and cands[0]
    if first and first.is_dir():
        return first
    if query and not kw:                             # only for real use; tests pass explicit environments
        q = query_prefs(version)
        if q is not None and q.is_dir():
            return q
    return next((p for p in cands if p.is_dir()), None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prefs_dir", nargs="?", help="Houdini preferences directory, e.g. ~/houdini21.0")
    ap.add_argument("--houdini", metavar="VER", help="find the preferences directory for this version, e.g. 21.0")
    ap.add_argument("--list", action="store_true", help="show detected Houdini preference folders and exit")
    ap.add_argument("--app", metavar="FabBridge.pyw", help="path written to FABBRIDGE_APP (default: beside houdini/)")
    ap.add_argument("--versions", action="store_true", help="print the supported Houdini versions installed here and exit")
    ap.add_argument("--no-query", action="store_true", help="do not start hython to ask for the preferences folder")
    ap.add_argument("--query", action="store_true", help="with --list: also ask hython (slow, starts Houdini)")
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--force", action="store_true", help="overwrite an existing, different fabbridge.json")
    a = ap.parse_args(argv)
    if a.versions:
        for v in sorted({version_of(i) for i in install_dirs()} & set(KNOWN_VERSIONS)):
            print(v)
        return 0
    if a.list:
        found = False
        vers = sorted({version_of(i) for i in install_dirs()} - {None}) or list(KNOWN_VERSIONS)
        for ver in vers:
            p = find_prefs(ver, query=a.query)
            print(f"Houdini {ver}: {p if p else '(no preferences folder yet - start Houdini once)'}")
            found = found or bool(p)
        if not found:
            print("No Houdini preference folders found in the standard locations.")
        return 0
    if a.houdini:
        prefs = find_prefs(a.houdini, query=not a.no_query)
        if prefs is None:
            tried = ", ".join(str(p) for p in prefs_candidates(a.houdini))
            print(f"error: no Houdini {a.houdini} preferences folder found (looked in: {tried}). "
                  "Start Houdini once, or pass the folder explicitly.", file=sys.stderr)
            return 2
    elif a.prefs_dir:
        prefs = Path(a.prefs_dir).expanduser()
        if not prefs.is_dir():
            print(f"error: {prefs} is not a directory", file=sys.stderr)
            return 2
    else:
        ap.print_usage(sys.stderr)
        print("error: give a preferences directory or --houdini VERSION (or --list)", file=sys.stderr)
        return 2
    target = prefs / "packages" / "fabbridge.json"
    if a.remove:
        target.unlink(missing_ok=True)
        print(f"removed {target}")
        return 0
    content = package_json(app=Path(a.app).resolve() if a.app else None)
    if target.exists() and not a.force:
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        if existing != content and not is_fabbridge_package(existing):
            print(f"error: {target} exists, is not a FabBridge package and differs; use --force to overwrite", file=sys.stderr)
            return 3
        if existing != content:
            print(f"updating {target} (it pointed at {fabbridge_dir(existing)})")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(content, indent=2), encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
