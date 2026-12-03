"""Farm-portable paths: write library files as ``$QUIXEL_LIB/...`` (or relative to ``$HIP`` / ``$JOB``) instead of absolute local paths.

Mode (option ``path_mode``, from the app's Settings):
  ``absolute``  today's behaviour, the path as it is on this machine;
  ``env``       ``$<path_var>/<path below the library root>``; the variable is set for this Houdini session if it is not set yet
                (put it in houdini.env or the farm job's environment so other machines resolve it);
  ``hip`` / ``job``  ``$HIP/../rel`` or ``$JOB/rel`` computed relative to that folder.
A path outside the library root, or one that cannot be expressed (another drive on Windows), stays absolute. Applies to every file
path the importer puts on a node (Reference LOP, File SOP, MaterialX image nodes). Houdini expands the variable when it cooks or writes
USD, so Karma on the farm only needs the variable to exist.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("fabbridge_houdini")

MODES = ("absolute", "env", "hip", "job")
_active: dict = {}


def _norm(p: str) -> str:
    return os.path.normpath(str(p)).replace("\\", "/")


def portable_path(path: str, mode: str, root: str = "", var: str = "QUIXEL_LIB", base: str = "") -> str:
    """Pure: the path to write for ``path`` (always with forward slashes)."""
    p = _norm(path)
    if mode not in ("env", "hip", "job") or not root:
        return p
    r = _norm(root)
    inside = p.lower() == r.lower() or p.lower().startswith(r.lower().rstrip("/") + "/")
    if not inside:
        return p
    if mode == "env":
        v = var.strip().lstrip("$") or "QUIXEL_LIB"
        return f"${v}/{p[len(r):].lstrip('/')}".rstrip("/")
    if not base:
        return p
    try:
        rel = os.path.relpath(p, base).replace("\\", "/")
    except ValueError:                                     # different drive: cannot be relative
        return p
    return f"${'HIP' if mode == 'hip' else 'JOB'}/{rel}"


def configure(options: dict | None) -> None:
    """Called at the start of an import (main thread): remember the mode for ``portable`` and make sure the variable exists."""
    o = options or {}
    mode = o.get("path_mode") or "absolute"
    _active.clear()
    if mode == "absolute":
        return
    cfg = {"mode": mode, "root": str(o.get("library_root") or ""), "var": str(o.get("path_var") or "QUIXEL_LIB"), "base": ""}
    try:
        import hou
        if mode == "env":
            v = cfg["var"].lstrip("$")
            if cfg["root"] and not hou.getenv(v):
                hou.putenv(v, _norm(cfg["root"]))
                log.warning("$%s was not set in this Houdini; set it to %s for this session. Add it to houdini.env (or the farm "
                            "job environment) so other machines resolve it.", v, _norm(cfg["root"]))
        else:
            cfg["base"] = hou.text.expandString("$HIP" if mode == "hip" else "$JOB")
    except Exception:                                      # noqa: BLE001 - outside Houdini (tests) or an old build
        log.debug("path variable setup skipped", exc_info=True)
    _active.update(cfg)


def clear() -> None:
    _active.clear()


def portable(path: str) -> str:
    """The path to write on a node for ``path``, per the active mode."""
    if not _active:
        return _norm(path)
    return portable_path(path, _active["mode"], _active["root"], _active["var"], _active.get("base", ""))
