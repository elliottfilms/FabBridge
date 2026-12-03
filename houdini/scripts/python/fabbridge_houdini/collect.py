"""Collect / localise: copy every library file the scene's FabBridge assets use next to the hip file and repath the nodes.

For handing a scene to someone else or to the farm. Only nodes FabBridge created are looked at (top-level nodes in /stage and /obj
that carry the ``fabbridge_asset`` tag, and everything inside them). Each file-reference parameter that points into the asset library
is copied to ``$HIP/fabbridge_assets/<path below the library root>`` and the parameter is set to that ``$HIP`` path. A USD file is
copied together with its folder (an asset component keeps its textures next to it with relative paths); a ``<UDIM>`` pattern copies
every tile. Nothing outside the library is touched, existing identical copies are reused, and the whole repath is one undo step.
``collect(dry_run=True)`` only reports what it would do.
"""
from __future__ import annotations

import glob
import logging
import os
import shutil

log = logging.getLogger("fabbridge_houdini")

DEST_DIR = "fabbridge_assets"
USD_EXTS = (".usd", ".usda", ".usdc", ".usdz")


def _norm(p: str) -> str:
    return os.path.normpath(p).replace("\\", "/")


def _under(path: str, root: str) -> bool:
    p, r = _norm(path).lower(), _norm(root).lower().rstrip("/")
    return p == r or p.startswith(r + "/")


def plan_value(value: str, root: str, dest_root: str, dest_var: str = "$HIP/" + DEST_DIR):
    """Pure. For one expanded file path: (copies, new_value) where copies is [(src, dst)] or None when the path is not a library file.
    ``dest_root`` is the real folder that ``dest_var`` stands for."""
    if not value or not _under(value, root):
        return None
    v = _norm(value)
    rel_root = _norm(root).rstrip("/")
    if os.path.splitext(v)[1].lower() in USD_EXTS:
        folder = os.path.dirname(v)
        rel = folder[len(rel_root):].lstrip("/")
        copies = [(f, _norm(os.path.join(dest_root, rel, os.path.relpath(f, folder)))) for f in _walk(folder)]
        return copies, f"{dest_var}/{rel}/{os.path.basename(v)}".replace("//", "/")
    rel = v[len(rel_root):].lstrip("/")
    if "<UDIM>" in v:
        srcs = sorted(glob.glob(v.replace("<UDIM>", "[0-9][0-9][0-9][0-9]")))
        dst_pattern = _norm(os.path.join(dest_root, rel))
        copies = [(s, dst_pattern.replace("<UDIM>", os.path.basename(s)[-8:-4])) for s in srcs]
    else:
        copies = [(v, _norm(os.path.join(dest_root, rel)))]
    return copies, f"{dest_var}/{rel}"


def _walk(folder: str):
    for d, _dirs, files in os.walk(folder):
        for f in files:
            yield _norm(os.path.join(d, f))


def _copy(src: str, dst: str) -> bool:
    """Copy unless an identical file (same size) is already there. Returns True when bytes were written."""
    if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    return True


def asset_roots(hou) -> list:
    out = []
    for parent in ("/stage", "/obj"):
        root = hou.node(parent)
        for n in (root.children() if root else ()):
            if n.userData("fabbridge_asset"):
                out.append(n)
    return out


def file_parms(hou, node):
    for n in [node] + list(node.allSubChildren()):
        for p in n.parms():
            t = p.parmTemplate()
            if t.type() == hou.parmTemplateType.String and t.stringType() == hou.stringParmType.FileReference:
                yield p


def collect(root: str | None = None, dry_run: bool = False) -> dict:
    """Run on the main thread. Returns {'ok', 'message', 'files', 'parms', 'bytes', 'dest'}."""
    import hou
    hip_path = hou.hipFile.path()
    if not hou.hipFile.hasUnsavedChanges() and not os.path.isabs(hip_path):
        return {"ok": False, "message": "Save the scene first: files are collected next to the hip file."}
    if hou.hipFile.isNewFile():
        return {"ok": False, "message": "Save the scene first: files are collected next to the hip file."}
    hip_dir = _norm(hou.text.expandString("$HIP"))
    dest_root = _norm(os.path.join(hip_dir, DEST_DIR))
    nodes = asset_roots(hou)
    plan, seen_copies = [], {}
    for top in nodes:
        lib = root or top.userData("fabbridge_library_root") or ""
        if not lib:
            continue
        for p in file_parms(hou, top):
            try:
                raw = p.unexpandedString()
            except hou.OperationFailed:                     # animated parameters (keyframes) are left alone
                continue
            if not raw or raw.startswith("$HIP/" + DEST_DIR):
                continue
            hit = plan_value(_norm(p.eval()), lib, dest_root)
            if hit is None:
                continue
            copies, new = hit
            plan.append((p, new))
            for s, d in copies:
                seen_copies[s] = d
    missing = [s for s in seen_copies if not os.path.isfile(s)]
    total = sum(os.path.getsize(s) for s in seen_copies if os.path.isfile(s))
    summary = {"ok": True, "files": len(seen_copies), "parms": len(plan), "bytes": total, "dest": dest_root, "missing": missing}
    if dry_run:
        summary["message"] = f"Would copy {len(seen_copies)} file(s) ({total / 1e6:.1f} MB) to {dest_root} and repath {len(plan)} parameter(s)."
        return summary
    written, done, locked = 0, 0, []
    with hou.undos.group("FabBridge collect assets"):
        for s, d in seen_copies.items():
            if os.path.isfile(s):
                written += _copy(s, d)
        for p, new in plan:
            try:
                p.set(new)
                done += 1
            except (hou.PermissionError, hou.OperationFailed):          # locked assets and the like cannot be repathed
                locked.append(p.path())
    summary["message"] = (f"Collected {len(seen_copies) - len(missing)} file(s) ({total / 1e6:.1f} MB) into {dest_root}; repathed {done} "
                          f"parameter(s)." + (f" {len(missing)} file(s) were missing and were not copied." if missing else "")
                          + (f" {len(locked)} locked parameter(s) were left as they are." if locked else ""))
    summary["locked"] = locked
    log.info("%s", summary["message"])
    return summary
