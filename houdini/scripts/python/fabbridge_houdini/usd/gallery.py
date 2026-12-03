"""Register FabBridge USD components in a Solaris Asset Gallery (Asset Catalog) database.

Design (all verified in Houdini 21.0.596 / 22.0.466, ``hou.AssetGalleryDataSource``):

* FabBridge keeps its OWN catalog file, ``<library>/FabBridge_Gallery.db``. Houdini opens a ``.db`` path as a
  read/write data source, so nothing in the user's Houdini preferences is modified.
* One item per component .usd (label, file path, thumbnail, metadata). Re-importing replaces the item, so there
  are never duplicates; ``rebuild`` regenerates the whole catalog from the library (use it after moving the
  library, because item paths are absolute).
* To browse it in Solaris: Asset Catalog pane -> add data source -> pick ``FabBridge_Gallery.db`` (once).
  The catalog is a plain file inside the library, so it travels with the library and is shared between projects.

Registration is OPT-IN (an import option) and failures never fail the import.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

GALLERY_NAME = "FabBridge_Gallery.db"
THUMB_SIZE = 256


class GalleryError(Exception):
    pass


def _norm(p: str) -> str:
    return os.path.normpath(str(p)).replace("\\", "/").lower()


def thumbnail_png(image_path: str | None, size: int = THUMB_SIZE) -> bytes:
    """A small PNG made from ``image_path`` (any format OpenImageIO reads). Empty bytes if none is available;
    the catalog then shows its default tile. The source image is only read."""
    if not image_path or not os.path.isfile(image_path):
        return b""
    try:
        import OpenImageIO as oiio
        src = oiio.ImageBuf(str(image_path))
        if src.has_error or src.spec().width < 1:
            return b""
        w, h = src.spec().width, src.spec().height
        scale = size / max(w, h)
        nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
        small = oiio.ImageBufAlgo.resize(src, roi=oiio.ROI(0, nw, 0, nh))
        small = oiio.ImageBufAlgo.channels(small, (0, 1, 2)) if small.nchannels >= 3 else small
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            ok = small.write(tmp, "uint8")
            return Path(tmp).read_bytes() if ok else b""
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    except Exception:
        return b""


def register(db_path: str, name: str, usd_path: str, preview: str | None = None, meta: dict | None = None,
             tags: list[str] | None = None) -> str:
    """Add (or replace) one component in the catalog. Returns the item id. Raises GalleryError."""
    import hou
    if not str(db_path).lower().endswith((".db", ".sqlite", ".sqlite3")):
        raise GalleryError(f"gallery file must end in .db: {db_path}")
    if not os.path.isfile(usd_path):
        raise GalleryError(f"component file not found: {usd_path}")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    ds = hou.AssetGalleryDataSource(str(db_path).replace("\\", "/"))
    if not ds.isValid() or ds.isReadOnly():
        raise GalleryError(f"could not open {db_path} as a writable asset catalog")
    thumb = thumbnail_png(preview)
    info = {"fabbridge": "1", **{k: v for k, v in (meta or {}).items() if v not in (None, "")}}
    ds.startTransaction()
    try:
        for iid in ds.itemIds():                           # same component file: replace, never duplicate
            if _norm(ds.filePath(iid)) == _norm(usd_path):
                ds.markItemsForDeletion([iid])
        item = ds.addItem(name, str(usd_path).replace("\\", "/"), thumb, "asset",
                          json.dumps(info, ensure_ascii=False).encode("utf-8"), int(time.time()))
        if not item:
            raise GalleryError("the catalog refused the item")
        ds.setMetadata(item, {k: (v if isinstance(v, (str, float)) else str(v)) for k, v in info.items()})
        for t in dict.fromkeys(["FabBridge", *(tags or [])]):
            if t:
                ds.addTag(item, str(t))
    except Exception:
        ds.endTransaction(False)
        raise
    ds.endTransaction(True)
    return item


def _first(paths):
    return next((p for p in paths if p and os.path.isfile(p)), None)


def rebuild(library_dir: str, db_path: str | None = None) -> dict:
    """Regenerate the catalog from every component under ``<library>/<asset>/converted/usd/<name>/<name>.usd``,
    reading each asset's asset.json for label/metadata and its preview image. Returns a report."""
    lib = Path(library_dir)
    db = db_path or str(lib / GALLERY_NAME)
    report = {"db": db, "registered": [], "skipped": []}
    for rec in sorted(lib.glob("*/asset.json")):
        folder = rec.parent
        try:
            meta = json.loads(rec.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            report["skipped"].append((folder.name, f"unreadable asset.json: {exc}"))
            continue
        usd_dir = folder / "converted" / "usd"
        comps = sorted(usd_dir.glob("*/*.usd")) if usd_dir.is_dir() else []
        comps = [c for c in comps if c.stem == c.parent.name]
        if not comps:
            continue
        listing = meta.get("listing") or {}
        textures = (meta.get("inventory") or {}).get("textures", [])
        base = next((folder / "source" / t["file"] for t in textures if t.get("role") == "base_color"), None)
        preview = _first([str(folder / "converted" / "fab_preview.jpg"), str(base) if base else None])
        fab = meta.get("fab") or {}
        for c in comps:
            try:
                register(db, meta.get("name") or folder.name, str(c), preview,
                         {"publisher": fab.get("publisher") or listing.get("seller"), "license": fab.get("license"),
                          "url": fab.get("listing_url") or listing.get("url"), "source": meta.get("origin"),
                          "asset_type": meta.get("asset_type")},
                         [meta.get("asset_type"), *(listing.get("tags") or [])])
                report["registered"].append(str(c))
            except Exception as exc:
                report["skipped"].append((str(c), str(exc)))
    return report
