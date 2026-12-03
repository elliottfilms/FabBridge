"""Real-world scale: make an imported asset the right size in the scene's units.

Neither Houdini's File SOP nor the Reference LOP converts a USD file's ``metersPerUnit`` (verified: a cube authored as 100 units in
a centimetre stage comes in 100 units wide in a metre scene), so Megascans / Fab data in centimetres arrives 100x too big.
``factor`` is source_meters_per_unit / scene_meters_per_unit; FBX and OBJ carry no unit and are taken to be centimetres.
The scene unit is a preference (``scene_units``; default metres) sent with every import as ``scene_meters_per_unit``.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("fabbridge_houdini")

USD_EXTS = (".usd", ".usda", ".usdc", ".usdz")
CM_EXTS = (".fbx", ".obj")                                  # no unit stored; Quixel / Fab ship them in centimetres
DEFAULT_SCENE_MPU = 1.0
UNITS = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}


def scene_mpu(options: dict | None) -> float:
    try:
        v = float((options or {}).get("scene_meters_per_unit", DEFAULT_SCENE_MPU))
    except (TypeError, ValueError):
        return DEFAULT_SCENE_MPU
    return v if v > 0 else DEFAULT_SCENE_MPU


def usd_meters_per_unit(path: str) -> float | None:
    """The file's authored ``metersPerUnit`` (USD's default 0.01 when unauthored), or None when it cannot be read."""
    try:
        from pxr import Sdf
        layer = Sdf.Layer.FindOrOpen(str(path))
        if layer is None:
            return None
        v = layer.pseudoRoot.GetInfo("metersPerUnit") if layer.pseudoRoot.HasInfo("metersPerUnit") else None
        return float(v) if v else 0.01
    except Exception:                                       # noqa: BLE001 - no pxr, or an unreadable file
        return None


def factor(path: str, options: dict | None = None) -> float:
    """Uniform scale that turns the file's units into the scene's units (1.0 when it cannot be told)."""
    ext = os.path.splitext(str(path))[1].lower()
    smpu = scene_mpu(options)
    if ext in USD_EXTS:
        src = usd_meters_per_unit(path)
        return 1.0 if src is None else src / smpu
    if ext in CM_EXTS:
        return 0.01 / smpu
    return 1.0                                              # glTF and Alembic are metres by specification


def stage_scale_node(hou, parent, tail, prim: str, f: float):
    """Append a Transform LOP that scales ``prim`` by ``f`` after ``tail``; returns the node to continue from."""
    if abs(f - 1.0) < 1e-9:
        return tail
    xf = parent.createNode("xform", "unit_scale")
    xf.setInput(0, tail)
    xf.parm("primpattern").set(prim)
    xf.parm("scale").set(f)
    return xf
