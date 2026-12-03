"""Build the import message sent to Houdini from a library asset row. Pure; no I/O beyond path checks."""
from __future__ import annotations

from pathlib import Path

GALLERY_NAME = "FabBridge_Gallery.db"
PREVIEW_NAMES = ("fab_preview.jpg", "provider_preview.jpg")


def importable(asset: dict) -> tuple[bool, str]:
    """Can this asset be sent to Houdini right now? Returns (ok, reason-if-not)."""
    if asset.get("state") != "downloaded":
        return False, "The asset's files are missing from the library."
    inv = (asset.get("meta") or {}).get("inventory", {})
    if not inv.get("meshes") and not inv.get("textures") and not inv.get("hdris"):
        return False, "This asset has no geometry, texture or environment files to import."
    return True, ""


UNUSABLE_MESH = {"blend": "a Blender project", "uasset": "an Unreal Engine asset", "umap": "an Unreal Engine level",
                 "max": "a 3ds Max scene", "ma": "a Maya scene", "mb": "a Maya scene", "c4d": "a Cinema 4D scene",
                 "skp": "a SketchUp scene", "zpr": "a ZBrush project", "ztl": "a ZBrush tool"}


def verify_payload(payload: dict) -> list[dict]:
    """Preflight before anything is sent: the files the import will read exist, are not empty, and are usable.
    Returns stage records ({'stage','ok','detail'}); any ok=False means the import must not start."""
    out = []
    files = [("mesh", m["file"], m["format"]) for m in payload.get("meshes", [])]
    files += [("texture", t["file"], None) for t in payload.get("textures", [])]
    files += [("hdri", h["file"], h["format"]) for h in payload.get("hdris", [])]
    missing = [f for k, f, _ in files if not Path(f).is_file()]
    empty = [f for k, f, _ in files if Path(f).is_file() and Path(f).stat().st_size == 0]
    out.append({"stage": "files exist", "ok": not missing, "detail": f"missing: {', '.join(Path(m).name for m in missing[:4])}"
                if missing else f"{len(files)} file(s) present"})
    if empty:
        out.append({"stage": "files not empty", "ok": False, "detail": ", ".join(Path(m).name for m in empty[:4])})
    meshes = payload.get("meshes", [])
    if meshes:
        from ..providers.formats import houdini_readable
        ok = any(houdini_readable(m["format"]) for m in meshes)
        bad = sorted({m["format"] for m in meshes})
        out.append({"stage": "geometry format usable by Houdini", "ok": ok,
                    "detail": ", ".join(bad) if ok else "only " + ", ".join(f"{b} ({UNUSABLE_MESH.get(b, 'unsupported')})" for b in bad)})
    return out


def _preview(asset: dict) -> str | None:
    """A real image for the asset (a listing/provider picture, else its base-colour texture); never invented."""
    base = Path(asset["local_path"])
    for name in PREVIEW_NAMES:
        official = base / "converted" / name
        if official.is_file():
            return str(official)
    for t in (asset.get("meta") or {}).get("inventory", {}).get("textures", []):
        if t.get("role") == "base_color" and (base / "source" / t["file"]).is_file():
            return str(base / "source" / t["file"])
    return None


def _listing(meta: dict) -> dict | None:
    """Listing-style provenance for Houdini/the gallery: a linked Fab listing, else the provider's own metadata."""
    listing = meta.get("listing")
    if listing:
        return {k: listing.get(k) for k in ("uid", "title", "seller", "url", "tags", "licenses", "category")}
    pm = meta.get("provider_meta")
    if pm:
        return {"uid": pm.get("provider_id"), "title": pm.get("name"), "seller": pm.get("author"),
                "url": pm.get("source_url"), "tags": pm.get("tags") or [],
                "licenses": [pm["license"]] if pm.get("license") else None, "category": pm.get("category")}
    return None


def _variant(rel: str) -> str | None:
    """Download variant (e.g. 'fbx_1K', '2K') = the folder a provider file lives in, if any."""
    parts = Path(rel).parts
    return parts[0] if len(parts) > 1 else None


def build_import_payload(asset: dict, library_root: str | Path | None = None) -> dict:
    ok, why = importable(asset)
    if not ok:
        raise ValueError(why)
    # Texture-only assets (surfaces) have no meshes: Houdini imports them as ready-to-assign materials;
    # HDRI assets carry environment maps and become a dome light.
    root = Path(asset["local_path"]) / "source"
    inv = asset["meta"]["inventory"]
    meta = asset["meta"] or {}
    return {
        "uid": asset["uid"],
        "name": asset["name"],
        "asset_type": asset["asset_type"],
        "provider": asset.get("provider"),
        "root": str(root),
        "converted_dir": str(Path(asset["local_path"]) / "converted"),   # derived data only; source/ is never written
        "meshes": [{"file": str(root / m["file"]), "format": m["format"], "lod": m.get("lod"),
                    "variant": _variant(m["file"])} for m in inv["meshes"]],
        "textures": [{"file": str(root / t["file"]), "role": t["role"], "colorspace": t["colorspace"],
                      "packed": t.get("packed", False), "udim": t.get("udim"), "resolution": t.get("resolution"),
                      "variant": _variant(t["file"])} for t in inv.get("textures", [])],
        "hdris": [{"file": str(root / h["file"]), "format": h["format"], "resolution": h.get("resolution")}
                  for h in inv.get("hdris", [])],
        "listing": _listing(meta),
        "preview": _preview(asset),
        "gallery_db": str(Path(library_root) / GALLERY_NAME) if library_root else None,
    }
