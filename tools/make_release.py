"""Build a FabBridge release package and update the release manifest.

    python tools/make_release.py --out dist --base-url https://example.org/fabbridge [--channel stable] [--notes "text"|--notes-file f.md]
                                 [--min-supported 0.2.0] [--version 0.3.0]

Writes  dist/fabbridge-<version>-any.zip  (the application is pure Python, so one package serves Windows and Linux; Qt comes from
each machine's installer) and merges the release into dist/manifest.json. Upload both files to wherever --base-url points; set
that manifest URL as the update source in FabBridge (Settings > Updates). Settings and the asset library are never packaged.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from fabbridge.backend.updates import MANAGED  # noqa: E402


def build(out: Path, version: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    pkg = out / f"fabbridge-{version}-any.zip"
    with zipfile.ZipFile(pkg, "w", zipfile.ZIP_DEFLATED) as z:
        for name in MANAGED:
            p = ROOT / name
            files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else []
            for f in files:
                if "__pycache__" in f.parts or f.suffix == ".pyc":
                    continue
                z.write(f, f.relative_to(ROOT).as_posix())
    return pkg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="dist")
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--channel", default="stable", choices=["stable", "beta"])
    ap.add_argument("--version")
    ap.add_argument("--notes", default="")
    ap.add_argument("--notes-file")
    ap.add_argument("--min-supported", default="0.0.0")
    a = ap.parse_args(argv)
    from fabbridge import __version__
    version = a.version or __version__
    notes = Path(a.notes_file).read_text(encoding="utf-8") if a.notes_file else a.notes
    out = Path(a.out)
    pkg = build(out, version)
    data = pkg.read_bytes()
    mpath = out / "manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {"schema": 1, "channels": {}}
    manifest["channels"][a.channel] = {
        "version": version, "date": time.strftime("%Y-%m-%d"), "notes": notes, "min_supported": a.min_supported,
        "packages": {"any": {"url": a.base_url.rstrip("/") + "/" + pkg.name, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}}
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"wrote {pkg} ({len(data)} bytes) and {mpath}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
