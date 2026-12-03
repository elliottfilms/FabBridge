"""Basic geometry import for Phase 4.

Verified in Houdini 21.0.596 (hython): the File SOP reads obj/fbx/usd*/abc, and the glTF SOP reads
gltf/glb. NOT done yet (Phase 5): USD Component Builder structure, LOD/material variants, textures,
MaterialX. Textures are listed in the result message but deliberately not applied.

``plan_import`` is pure Python (no ``hou``) so the decision logic is testable anywhere;
``run_import`` is the thin layer that touches ``hou`` and must run on Houdini's main thread.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field

log = logging.getLogger("fabbridge_houdini")

# format -> reader node used to load it
READERS = {"obj": "file", "fbx": "file", "usd": "file", "usda": "file", "usdc": "file", "usdz": "file",
           "abc": "file", "glb": "gltf", "gltf": "gltf"}
FORMAT_PRIORITY = ["usd", "usdc", "usda", "usdz", "fbx", "obj", "glb", "gltf", "abc"]
USD_FORMATS = {"usd", "usda", "usdc", "usdz"}
TARGETS = ("obj", "stage")          # plus "component", handled in usd/component.py


class ImportPlanError(Exception):
    """The asset cannot be imported; the message is shown to the user."""


@dataclass
class Plan:
    name: str
    mesh_file: str
    mesh_format: str
    lod: int | None
    reader: str                  # 'file' | 'gltf' | 'reference'
    target: str                  # 'obj' | 'stage'
    notes: list[str] = field(default_factory=list)


def validate_request(asset: dict, options: dict | None = None) -> list[dict]:
    """Houdini-side check of an import request BEFORE any node is made. Pure Python. The desktop app already checked
    the files, but Houdini is a different process (possibly another user/mount): what matters is what Houdini can see."""
    stages = []
    if not isinstance(asset, dict) or not asset.get("name"):
        return [{"stage": "request is well-formed", "ok": False, "detail": "the asset description is missing or has no name"}]
    paths = [m.get("file") for m in asset.get("meshes") or [] if isinstance(m, dict)]
    paths += [t.get("file") for t in asset.get("textures") or [] if isinstance(t, dict)]
    paths += [h.get("file") for h in asset.get("hdris") or [] if isinstance(h, dict)]
    missing = [p for p in paths if not p or not os.path.isfile(p)]
    stages.append({"stage": "files visible to Houdini", "ok": not missing,
                   "detail": ("missing: " + ", ".join(os.path.basename(str(m)) for m in missing[:4])) if missing
                   else f"{len(paths)} file(s)"})
    target = (options or {}).get("target", "obj")
    stages.append({"stage": "import mode known", "ok": target in (*TARGETS, "component", "hdri"), "detail": str(target)})
    return stages


def asset_token(uid) -> str:
    """A short, stable, identifier-safe token for an asset id: two different assets never share one, however alike their names.
    Fab ids are UUIDs (first 8 hex digits are kept, so the token is recognisable on the listing); anything else is hashed."""
    import hashlib
    tail = re.split(r"[:|]", str(uid or ""))
    tail = next((t for t in tail if t and t not in ("fab", "polyhaven", "local", "component", "obj", "stage")), "")
    if not tail:
        return ""
    flat = tail.replace("-", "").lower()
    if re.fullmatch(r"[0-9a-f]{32}", flat):
        return flat[:8]
    return hashlib.sha1(tail.encode("utf-8")).hexdigest()[:8]


def node_name(name: str, uid=None) -> str:
    """``fab_<name>`` (display name, sanitised) plus ``_<id token>`` when the asset id is known. The display name alone is
    NOT unique (two assets can both be called 'Rock'), so everything keyed on a node / prim name must include the id."""
    s = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_") or "asset"
    base = "fab_" + (s if not s[0].isdigit() else "_" + s)
    tok = asset_token(uid)
    return f"{base}_{tok}" if tok else base


def tag_display_name(hou, box, tail, prim: str, display: str):
    """Keep the friendly name on the scene: a ``quixel:displayName`` attribute on the asset prim (and node user data).
    Returns the node to continue from (an Attribute Wrangle LOP after ``tail``)."""
    box.setUserData("fabbridge_name", display)
    try:
        w = box.createNode("attribwrangle", "display_name")
        w.setInput(0, tail)
        w.parm("primpattern").set(prim)
        w.parm("snippet").set("usd_setattrib(0, %s, 'quixel:displayName', %s);" % (_vex_str(prim), _vex_str(display)))
        return w
    except Exception:                                              # a label must never fail an import
        return tail


def _vex_str(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def plan_import(asset: dict, options: dict | None = None) -> Plan:
    options = options or {}
    target = options.get("target", "obj")
    if target not in TARGETS:
        raise ImportPlanError(f"Unknown import target {target!r}.")
    meshes = [m for m in asset.get("meshes") or [] if isinstance(m, dict)]
    if not meshes:
        raise ImportPlanError("This asset has no geometry files to import.")
    usable = [m for m in meshes if str(m.get("format", "")).lower() in READERS]
    if not usable:
        fmts = sorted({str(m.get("format")) for m in meshes})
        raise ImportPlanError(f"Houdini import does not support these formats yet: {', '.join(fmts)}.")
    wanted = options.get("lod", "best")
    if isinstance(wanted, int):
        exact = [m for m in usable if m.get("lod") == wanted]
        if not exact:
            raise ImportPlanError(f"This asset has no LOD{wanted}.")
        usable = exact

    def key(m):
        lod = m.get("lod")
        return (-1 if lod is None else lod, FORMAT_PRIORITY.index(str(m["format"]).lower())
                if str(m["format"]).lower() in FORMAT_PRIORITY else 99)

    best = sorted(usable, key=key)[0]
    fmt = str(best["format"]).lower()
    path = str(best.get("file") or "")
    if not os.path.isabs(path):
        raise ImportPlanError("The asset file path is not absolute.")
    if not os.path.isfile(path):
        raise ImportPlanError(f"File not found: {path}")
    reader = "reference" if (target == "stage" and fmt in USD_FORMATS) else READERS[fmt]
    notes = []
    skipped = len(meshes) - 1
    if skipped > 0:
        notes.append(f"{skipped} other mesh file(s) (other LODs/formats) were not imported")
    if asset.get("textures"):
        notes.append(f"{len(asset['textures'])} texture file(s) found but not applied (use the Solaris component target to apply them)")
    return Plan(str(asset.get("name") or "asset"), path, fmt, best.get("lod"), reader, target, notes)


def replace_or_create(hou, parent, type_name: str, name: str, uid: str, duplicate: bool = False):
    """The one container node for an asset. Importing the same asset again REPLACES the node FabBridge made earlier
    (matched by the uid stored on it) instead of piling up ``fab_x1``, ``fab_x2``... A node the user made themselves
    with the same name is never touched. Returns (node, replaced)."""
    pos, replaced = None, False
    old = None if duplicate else parent.node(name)
    if old is not None and old.userData("fabbridge_uid") == uid:
        pos = old.position()
        old.destroy()
        replaced = True
    node = parent.createNode(type_name)
    node.setName(name, unique_name=True)
    node.setUserData("fabbridge_uid", uid)
    if pos is not None:
        node.setPosition(pos)
    return node, replaced


def _hou_path(p: str) -> str:
    """The path to put on a node: forward slashes, and ``$VAR/...`` when the portable-paths option is on (see paths.py)."""
    from . import paths
    return paths.portable(p)


def run_import(asset: dict, options: dict | None = None) -> dict:
    """Execute an import inside Houdini. Returns {'ok', 'message', 'nodes'}. Main thread only.
    The nodes it created are tagged with the asset id, so the app learns when the asset leaves the scene."""
    from . import paths
    paths.configure(options)
    try:
        result = _run_import(asset, options)
    finally:
        paths.clear()
    if result.get("ok") and asset.get("uid"):
        try:
            import hou
            from . import scene_state
            for path in result.get("nodes") or []:
                n = hou.node(path)
                if n is not None:
                    scene_state.tag(n, str(asset["uid"]), options)
                    if (options or {}).get("library_root"):
                        n.setUserData("fabbridge_library_root", str(options["library_root"]))
        except Exception:                                           # tracking must never turn a good import into a failure
            log.debug("could not tag the imported nodes", exc_info=True)
    return result


def _run_import(asset: dict, options: dict | None = None) -> dict:
    if (options or {}).get("target") == "hdri" or (asset.get("hdris") and not asset.get("meshes")
                                                    and not asset.get("textures")):   # environment map -> dome light
        from .usd.hdri import run_hdri
        return run_hdri(asset, options or {})
    if (options or {}).get("target") == "component":       # USD component with LODs + MaterialX materials
        from .usd.component import run_component
        return run_component(asset, options)
    try:
        plan = plan_import(asset, options)
    except ImportPlanError as exc:
        return {"ok": False, "message": str(exc), "nodes": []}
    import hou  # imported lazily so plan_import works outside Houdini

    created: list = []
    uid = str(asset.get("uid") or plan.name) + "|" + plan.target      # per import mode: stage and obj copies coexist
    dup = bool(options and options.get("duplicate"))
    replaced = False
    try:
        with hou.undos.group("FabBridge import"):
            nm = node_name(plan.name, asset.get("uid"))
            if plan.reader == "reference":                      # USD straight into Solaris: one Reference LOP
                ref, replaced = replace_or_create(hou, hou.node("/stage"), "reference::2.0", nm, uid, dup)
                created.append(ref)
                ref.parm("filepath1").set(_hou_path(plan.mesh_file))
                ref.parm("primpath1").set("/" + ref.name())     # file's default prim -> /<node name>: unique per instance
                ref.setUserData("fabbridge_name", plan.name)
                errs = _cook_errors(hou, ref)
                summary = "referenced USD"
                top = ref
                from . import units
                uf = units.factor(plan.mesh_file, options)
                if abs(uf - 1.0) > 1e-9:                        # a centimetre USD must not arrive 100x too big
                    top = units.stage_scale_node(hou, hou.node("/stage"), ref, "/" + ref.name(), uf)
                    top.setName(nm + "_scale", unique_name=True)
                    created.append(top)
                    summary += f" (scaled x{uf:g} to the scene's units)"
            elif plan.target == "obj":
                # ONE Geometry object per asset; read / unpack / OUT live inside it.
                geo_obj, replaced = replace_or_create(hou, hou.node("/obj"), "geo", nm, uid, dup)
                created.append(geo_obj)
                out, errs, summary = build_reader(hou, geo_obj, plan.mesh_file, plan.reader, scale=import_scale(plan.mesh_file, options))
                geo_obj.layoutChildren()
                top = geo_obj
            else:
                # Solaris geometry: ONE subnet in /stage holding a SOP Create LOP; the reading network is inside it.
                subnet, replaced = replace_or_create(hou, hou.node("/stage"), "subnet", nm, uid, dup)
                created.append(subnet)
                sc = subnet.createNode("sopcreate", "geometry")
                host = sc.node("sopnet/create")
                out, errs, summary = build_reader(hou, host, plan.mesh_file, plan.reader, scale=import_scale(plan.mesh_file, options))
                host.layoutChildren()
                subnet.node("output0").setInput(0, sc)
                subnet.layoutChildren()
                subnet.setDisplayFlag(True)
                if not errs:
                    errs = _cook_errors(hou, subnet)
                top = subnet
            if errs:
                raise _ReadFailure(errs)
            top.setComment(f"FabBridge: {plan.name}\n{plan.mesh_file}")
            top.setSelected(True, clear_all_selected=True)
    except _ReadFailure as exc:
        _destroy(hou, created)
        detail = "; ".join(dict.fromkeys(str(e).strip() for e in exc.errors if str(e).strip()))[:400]
        return {"ok": False, "nodes": [], "message": f"Houdini could not read {os.path.basename(plan.mesh_file)}: "
                                                      f"{detail or 'the file may be corrupt'}"}
    except hou.Error as exc:
        _destroy(hou, created)
        return {"ok": False, "message": f"Houdini error: {exc}", "nodes": []}
    lod = f" (LOD{plan.lod})" if plan.lod is not None else ""
    msg = f"{'Re-imported (replaced the earlier node)' if replaced else 'Imported'} {plan.name}{lod} from {plan.mesh_format.upper()}: {summary}."
    if plan.notes:
        msg += " " + "; ".join(plan.notes) + "."
    return {"ok": True, "message": msg, "nodes": [n.path() for n in created]}


UNIT_SCALED_EXTS = (".fbx", ".obj")           # centimetre files (Quixel / Fab): Houdini works in metres
DEFAULT_IMPORT_SCALE = 0.01


def import_scale(mesh_file: str, options: dict | None = None) -> float:
    """Uniform scale applied when reading ``mesh_file``: 0.01 for FBX / OBJ (cm -> m) unless the user set another value;
    glTF, USD and Alembic are already in metres and are left alone."""
    from . import units
    if not str(mesh_file).lower().endswith(UNIT_SCALED_EXTS):
        return units.factor(mesh_file, options) if str(mesh_file).lower().endswith(units.USD_EXTS) else 1.0
    v = (options or {}).get("import_scale")
    try:
        v = float(v) if v is not None else None
    except (TypeError, ValueError):
        v = None
    if v is None or v <= 0:
        return units.factor(mesh_file, options)             # centimetre files into the scene's unit (0.01 for a metre scene)
    return v                                                # the user set an explicit factor in Import options


def build_reader(hou, parent, mesh_file: str, reader: str, prefix: str = "", scale: float = 1.0):
    """Create read -> (unpack) -> OUT inside SOP network ``parent``.

    Returns (OUT node, error strings, summary). Alembic and glTF (H22) arrive as packed prims and are
    unpacked into editable polygons. Cook failures are reported, not raised.
    """
    rd = parent.createNode("file" if reader == "file" else "gltf", f"{prefix}read")
    _set_file(rd, mesh_file)
    errs = _cook_errors(hou, rd)
    src = rd
    # USD and Alembic arrive as packed primitives, USD nested several levels deep (verified: a Poly Haven .usdc needs
    # three Unpack SOPs before it is editable polygons). Unpack until nothing is packed, with a sane upper bound.
    for level in range(6):
        if errs or not _is_packed(hou, src.geometry()):
            break
        nxt = parent.createNode("unpack", f"{prefix}unpack" if level == 0 else f"{prefix}unpack{level + 1}")
        nxt.setInput(0, src)
        errs = _cook_errors(hou, nxt)
        src = nxt
    if not errs and scale and abs(scale - 1.0) > 1e-9:
        xf = parent.createNode("xform", f"{prefix}unit_scale")     # uniform scale about the origin (cm -> m for FBX / OBJ)
        xf.setInput(0, src)
        xf.parm("scale").set(scale)
        src = xf
    out = parent.createNode("null", f"{prefix}OUT")
    out.setInput(0, src)
    out.setDisplayFlag(True)
    out.setRenderFlag(True)
    if not errs:
        errs = _cook_errors(hou, out)
    geo = out.geometry() if not errs else None
    summary = f"{len(geo.points())} points, {len(geo.prims())} prims" if geo else "no geometry"
    if not errs and (geo is None or not geo.points()):
        errs = ["the file loaded but contained no geometry"]
    return out, errs, summary


# File parameter of the reader nodes, by Houdini version (verified): File SOP 'file' (21, 22);
# glTF SOP 'filename' (21) and 'gltffile' (22, where 'gltf' creates gltf::2.0).
FILE_PARMS = ("file", "filename", "gltffile")


def _set_file(node, path: str) -> None:
    for name in FILE_PARMS:
        p = node.parm(name)
        if p is not None:
            p.set(_hou_path(path))
            return
    raise _ReadFailure([f"this Houdini version's {node.type().name()} node has no file parameter I recognise"])


class _ReadFailure(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(map(str, errors)))
        self.errors = list(errors)


_PACKED_TYPES = ("PackedGeometry", "PackedPrim", "AlembicRef", "PackedDisk", "PackedFragment")


def _is_packed(hou, geo) -> bool:
    """True if the first primitive is a packed type (checking one keeps this O(1) on huge assets)."""
    first = next(iter(geo.iterPrims()), None) if geo is not None else None
    if first is None:
        return False
    return first.type() in [getattr(hou.primType, n) for n in _PACKED_TYPES if hasattr(hou.primType, n)]


def _cook_errors(hou, node) -> list:
    """Cook ``node`` and return Houdini's own error strings. A raised cook failure is not an exception here."""
    try:
        node.cook(force=True)
    except hou.OperationFailed:
        pass
    return [str(e) for e in node.errors()]


def _destroy(hou, nodes) -> None:
    """Remove everything this import created so a failed import leaves the scene untouched."""
    for n in reversed(nodes):
        try:
            n.destroy()
        except hou.Error:
            pass
