"""Rebuild FabBridge's Solaris Asset Gallery catalog from the library. Run with Houdini's hython:

    hython houdini/tools/rebuild_gallery.py "C:/Users/you/FabBridge/Library" [--db path/to/FabBridge_Gallery.db]

Use it after moving the library (catalog paths are absolute) or to regenerate a lost catalog.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "python"))

from fabbridge_houdini.usd import gallery  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("library_dir")
    ap.add_argument("--db")
    a = ap.parse_args()
    if not Path(a.library_dir).is_dir():
        print(f"error: {a.library_dir} is not a directory", file=sys.stderr)
        return 2
    rep = gallery.rebuild(a.library_dir, a.db)
    print(f"catalog: {rep['db']}")
    print(f"registered {len(rep['registered'])} component(s)")
    for what, why in rep["skipped"]:
        print(f"skipped {what}: {why}")
    return 0 if not rep["skipped"] else 1


if __name__ == "__main__":
    import hou
    hou.exit(main())
