"""Karma (MaterialX) emitter. The ONLY renderer-specific material code.

Turns a renderer-neutral ``MaterialSpec`` into MaterialX nodes inside a Material Library LOP. Karma CPU/XPU
read MaterialX natively. Verified in Houdini 21.0.596 (the Material Library authors ND_standard_surface,
typed ND_image_* nodes with per-file colour spaces, a normal-map node, and one Material prim carrying both
``outputs:mtlx:surface`` and ``outputs:mtlx:displacement`` when the displacement shares the material path).

Keeps networks small: one image node per map, no node is created for a map that does not exist.
A future ``arnold.py`` / ``redshift.py`` would consume the same spec.
"""
from __future__ import annotations

import logging

from .. import ocio, paths
from .spec import MaterialSpec

log = logging.getLogger("fabbridge_houdini")

DEFAULT_DISPLACEMENT_SCALE = 0.01   # scene units; the real physical height is not known from the files
DISPLACEMENT_MIDPOINT = 0.5         # height maps are authored around mid-grey


def _set(node, name, value):
    p = node.parm(name)
    if p is None:
        raise KeyError(f"{node.type().name()} has no parameter {name!r} in this Houdini version")
    p.set(value)


def emit_material(ml, spec: MaterialSpec, options: dict | None = None) -> dict:
    """Create the MaterialX network for ``spec`` inside Material Library node ``ml``.

    Returns {'surface': node_name, 'displacement': node_name|None, 'nodes': [...]}.
    """
    options = options or {}
    n = spec.name
    made: list = []

    def mk(kind: str, name: str):
        node = ml.createNode(kind, name)
        made.append(node)
        return node

    surf = mk("mtlxstandard_surface", n)
    ocio_names = ocio.available()
    warned: list = []
    packed_cache: dict[str, object] = {}

    def image(tag: str, ch):
        node = mk("mtlximage", f"{n}_{tag}")
        _set(node, "signature", ch.signature)
        _set(node, "file", paths.portable(ch.file))
        cs, note = ocio.resolve(ch.colorspace, options, ocio_names)   # srgb_texture for colour, Raw for data, named by the OCIO config
        if note and note not in warned:
            warned.append(note)
            log.warning("%s", note)
        _set(node, "filecolorspace", cs)
        return node

    def source(role: str):
        """(node, output_name) producing the single-channel/colour value for ``role``."""
        ch = spec.channels[role]
        if ch.source_role == "packed":
            sep = packed_cache.get(ch.file)
            if sep is None:
                img = image("packed", ch)
                sep = mk("mtlxseparate3c", f"{n}_packed_split")
                sep.setNamedInput("in", img, "out")
                packed_cache[ch.file] = sep
            return sep, ("outr", "outg", "outb")[ch.channel]
        node = image(role, ch)
        if ch.invert:
            inv = mk("mtlxinvert", f"{n}_{role}_invert")
            inv.setNamedInput("in", node, "out")
            return inv, "out"
        return node, "out"

    if spec.has("base_color"):
        node, out = source("base_color")
        surf.setNamedInput("base_color", node, out)
    if spec.has("roughness"):
        node, out = source("roughness")
        surf.setNamedInput("specular_roughness", node, out)
    if spec.has("metallic"):
        node, out = source("metallic")
        surf.setNamedInput("metalness", node, out)
    if spec.has("opacity"):
        node, out = source("opacity")
        surf.setNamedInput("opacity", node, out)
    if spec.has("emissive"):
        node, out = source("emissive")
        _set(surf, "emission", 1.0)
        surf.setNamedInput("emission_color", node, out)
    if spec.has("normal"):
        node, out = source("normal")
        if spec.normal_convention == "dx":              # flip green: MaterialX normal maps are OpenGL (+Y)
            sep = mk("mtlxseparate3c", f"{n}_normal_split")
            sep.setNamedInput("in", node, out)
            inv = mk("mtlxinvert", f"{n}_normal_flipY")
            inv.setNamedInput("in", sep, "outg")
            comb = mk("mtlxcombine3", f"{n}_normal_combine")
            _set(comb, "signature", "vector3")
            comb.setNamedInput("in1", sep, "outr")
            comb.setNamedInput("in2", inv, "out")
            comb.setNamedInput("in3", sep, "outb")
            node, out = comb, "out"
        nm = mk("mtlxnormalmap", f"{n}_normalmap")
        nm.setNamedInput("in", node, out)
        surf.setNamedInput("normal", nm, "out")

    disp_name = None
    if spec.has("displacement") and options.get("displacement", True):
        node, out = source("displacement")
        centred = mk("mtlxsubtract", f"{n}_height_centre")    # height around mid-grey -> signed displacement
        centred.setNamedInput("in1", node, out)
        _set(centred, "in2", DISPLACEMENT_MIDPOINT)
        disp = mk("mtlxdisplacement", f"{n}_disp")
        disp.setNamedInput("displacement", centred, "out")
        _set(disp, "scale", float(options.get("displacement_scale", DEFAULT_DISPLACEMENT_SCALE)))
        disp_name = disp.name()
    return {"surface": surf.name(), "displacement": disp_name, "nodes": [m.name() for m in made]}


def register_materials(ml, emitted: list[dict], prefix: str = "/materials/") -> list[str]:
    """Fill the Material Library's material list and give every material an explicit path under ``prefix``
    (Component Builder requires materials to be children of /ASSET; ``matpathprefix`` alone is ignored when
    rows are filled). Each displacement shares its surface's path so both outputs land on ONE Material prim
    (a mesh can bind only one material)."""
    ml.parm("fillmaterials").pressButton()
    count = int(ml.parm("materials").eval())
    rows = {ml.parm(f"matnode{i}").eval(): i for i in range(1, count + 1)}
    paths = []
    for e in emitted:
        path = prefix.rstrip("/") + "/" + e["surface"]
        for node in (e["surface"], e["displacement"]):
            if node and node in rows:
                ml.parm(f"matpath{rows[node]}").set(path)
        paths.append(path)
    return paths
