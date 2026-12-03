"""USD component import using Houdini's own Component Builder nodes (Solaris).

One asset = ONE top-level node: a LOP subnet ``fab_<name>`` in /stage. Inside it:

    componentgeometry (one per LOD; the reading SOPs live in its own SOP network) -> componentgeometryvariants ("lod")
    materiallibrary (MaterialX, renderer-specific part in materials/karma.py)
    componentmaterial (binds the materials)  ->  componentoutput (writes the component to the library)  -> subnet output

Importing the same asset again replaces that subnet instead of adding another.

The component is written under ``<asset>/converted/usd/<name>/`` - never into ``source/`` - and is reusable:
reference ``<name>.usd`` from any stage. Texture files are referenced where they are (no copies, no
conversion), so the original quality and colour data are untouched.

``plan_component`` is pure Python and testable anywhere; ``run_component`` needs Houdini's main thread.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..importer import (FORMAT_PRIORITY, READERS, ImportPlanError, _ReadFailure, _destroy, build_reader, import_scale,
                        node_name, replace_or_create)
from ..materials.spec import MaterialSpec, build_specs


@dataclass
class LodSource:
    index: int
    file: str
    format: str
    reader: str


@dataclass
class ComponentPlan:
    name: str
    node_name: str
    lods: list[LodSource]
    specs: list[MaterialSpec]
    output_dir: str
    usd_path: str
    notes: list[str] = field(default_factory=list)
    # [(variant tag or None, specs)]. Several entries = a 'mtl' material variant set (texture resolutions).
    mat_variants: list = field(default_factory=list)
    default_mtl: str | None = None


def plan_component(asset: dict, options: dict | None = None) -> ComponentPlan:
    options = options or {}
    meshes = [m for m in asset.get("meshes") or [] if isinstance(m, dict)]
    if not meshes:
        raise ImportPlanError("This asset has no geometry files to import.")
    usable = [m for m in meshes if str(m.get("format", "")).lower() in READERS]
    if not usable:
        fmts = sorted({str(m.get("format")) for m in meshes})
        raise ImportPlanError(f"Houdini import does not support these formats yet: {', '.join(fmts)}.")
    # group by LOD level; an unnumbered mesh counts as LOD0 unless a real LOD0 exists
    levels: dict[int, list[dict]] = {}
    has_numbered_zero = any(m.get("lod") == 0 for m in usable)
    for m in usable:
        lod = m.get("lod")
        if lod is None:
            if has_numbered_zero:
                continue
            lod = 0
        levels.setdefault(int(lod), []).append(m)

    def fmt_rank(m):
        f = str(m["format"]).lower()
        return FORMAT_PRIORITY.index(f) if f in FORMAT_PRIORITY else 99

    lods = []
    for idx in sorted(levels):
        best = sorted(levels[idx], key=fmt_rank)[0]
        path = str(best.get("file") or "")
        if not os.path.isabs(path):
            raise ImportPlanError("The asset file path is not absolute.")
        if not os.path.isfile(path):
            raise ImportPlanError(f"File not found: {path}")
        fmt = str(best["format"]).lower()
        lods.append(LodSource(idx, path, fmt, READERS[fmt]))
    if options.get("lods", "all") == "best":
        lods = lods[:1]
    converted = asset.get("converted_dir")
    if not converted or not os.path.isabs(str(converted)):
        raise ImportPlanError("No library 'converted' folder was provided, so the component can't be written.")
    name = str(asset.get("name") or "asset")
    nm = node_name(name)
    out_dir = str(Path(converted) / "usd" / nm)
    notes = []
    textures = asset.get("textures") or []
    variants, default_mtl = plan_material_variants(textures, name, options)
    specs = next((sp for tag, sp in variants if tag == default_mtl), variants[0][1] if variants else [])
    if not specs and textures:
        notes.append("no texture could be assigned a role")
    for s in specs:
        notes += [f"{s.name}: {n}" for n in s.notes]
        notes += [f"{s.name}: {u}" for u in s.unused]
    if len(specs) > 1:
        notes.append(f"{len(specs) - 1} further material set(s) are in the component but not bound: the meshes carry "
                     "no names that say which part they belong to")
    if len(variants) > 1:
        notes.append("material variants: " + ", ".join(t for t, _ in variants) + f" (default {default_mtl})")
    return ComponentPlan(name, nm, lods, specs, out_dir, str(Path(out_dir) / f"{nm}.usd").replace("\\", "/"), notes,
                         variants, default_mtl)


def _res_tag(r: int) -> str:
    return f"res_{r // 1024}k" if r % 1024 == 0 else f"res_{r}"


def plan_material_variants(textures: list[dict], name: str, options: dict) -> tuple[list, str | None]:
    """One variant per distinct texture resolution when the asset ships several (single material set only).

    Returns ([(tag|None, specs)], default_tag). With one resolution (or several material sets) there are
    no variants: a single (None, specs) entry.
    """
    cap = options.get("max_resolution")
    base = build_specs(textures, name, options)
    resolutions = sorted({t["resolution"] for t in textures if isinstance(t, dict) and t.get("resolution")})
    if len(resolutions) < 2 or len(base) != 1 or not options.get("material_variants", True):
        return [(None, base)], None
    variants, seen = [], set()
    for r in resolutions:
        specs = build_specs(textures, name, {**options, "max_resolution": r})
        if len(specs) != 1:
            return [(None, base)], None
        sig = tuple(sorted((k, c.file, c.channel) for k, c in specs[0].channels.items()))
        if sig in seen:
            continue                                      # same files as a lower variant: not a real variant
        seen.add(sig)
        tag = _res_tag(r)
        specs[0].name = f"{specs[0].name}_{tag}"
        variants.append((tag, specs))
    if len(variants) < 2:
        return [(None, base)], None
    within = [t for t, sp in variants if not cap or (sp[0].resolution or 0) <= cap]
    return variants, (within[-1] if within else variants[0][0])


def _cook(hou, node) -> list:
    try:
        node.cook(force=True)
    except hou.OperationFailed:
        pass
    return [str(e) for e in node.errors()]


def run_component(asset: dict, options: dict | None = None) -> dict:
    """Build, write and load the component. Returns {'ok','message','nodes'}. Main thread only."""
    options = options or {}
    if not [m for m in asset.get("meshes") or [] if isinstance(m, dict)] and asset.get("textures"):
        return run_material_only(asset, options)
    try:
        plan = plan_component(asset, options)
    except ImportPlanError as exc:
        return {"ok": False, "message": str(exc), "nodes": []}
    import hou
    from ..materials import karma

    created: list = []
    uid = str(asset.get("uid") or plan.name) + "|component"
    replaced = False
    try:
        with hou.undos.group("FabBridge component import"):
            nm = plan.node_name
            # Everything for this asset lives inside ONE subnet in /stage. The geometry-reading SOPs live inside each
            # Component Geometry node's own SOP network, so no SOP object is left behind in /obj.
            box, replaced = replace_or_create(hou, hou.node("/stage"), "subnet", nm, uid, bool(options.get("duplicate")))
            created.append(box)
            geos = []
            summary = []
            for lod in plan.lods:
                cg = box.createNode("componentgeometry", f"lod{lod.index}")
                geo_net = cg.node("sopnet/geo")                  # the node's editable SOP network (verified layout)
                out, errs, info = build_reader(hou, geo_net, lod.file, lod.reader, scale=import_scale(lod.file, options))
                if errs:
                    raise _ReadFailure([f"LOD{lod.index} ({os.path.basename(lod.file)}): {e}" for e in errs])
                geo_net.node("default").setInput(0, out)         # Internal SOP Network (sourceinput 0) reads 'default'
                summary.append(f"LOD{lod.index}: {info}")
                cg.parm("geovariantname").set(f"lod{lod.index}")
                geo_net.layoutChildren()
                errs = _cook(hou, cg)
                if errs:
                    raise _ReadFailure(errs)
                geos.append(cg)
            if len(geos) > 1:
                head = box.createNode("componentgeometryvariants", "lods")
                head.parm("variantset").set("lod")
                for i, g in enumerate(geos):
                    head.setInput(i, g)
            else:
                head = geos[0]

            tail = head
            for tag, specs in plan.mat_variants:
                if not specs:
                    continue
                label = tag or "materials"
                ml = box.createNode("materiallibrary", label)
                emitted = [karma.emit_material(ml, sp, options) for sp in specs]
                paths = karma.register_materials(ml, emitted, "/ASSET/materials/")
                errs = _cook(hou, ml)
                if errs:
                    raise _ReadFailure(errs)
                cm = box.createNode("componentmaterial", f"assign_{label}")
                cm.setInput(0, tail)
                cm.setInput(1, ml)
                cm.parm("variantset").set("mtl")
                cm.parm("variantname").set(tag or "default")
                _bind_materials(cm, paths)
                errs = _cook(hou, cm)
                if errs:
                    raise _ReadFailure(errs)
                tail = cm
            co = box.createNode("componentoutput", "output")
            co.setInput(0, tail)
            os.makedirs(plan.output_dir, exist_ok=True)
            co.parm("name").set(nm)
            co.parm("rootprim").set("/" + nm)
            co.parm("lopoutput").set(plan.usd_path)
            _set_default_variants(co, "lod0" if len(plan.lods) > 1 else None, plan.default_mtl)
            co.parm("execute").pressButton()                      # writes the component layers to disk
            errs = _cook(hou, co)
            if errs:
                raise _ReadFailure(errs)
            if not os.path.isfile(plan.usd_path):
                raise _ReadFailure([f"the component file was not written: {plan.usd_path}"])
            box.node("output0").setInput(0, co)
            box.layoutChildren()
            box.setComment(f"FabBridge: {plan.name}\n{plan.usd_path}")
            box.setDisplayFlag(True)
            box.setSelected(True, clear_all_selected=True)
            created = [box]
    except _ReadFailure as exc:
        _destroy(hou, created)
        detail = "; ".join(dict.fromkeys(str(e).strip() for e in exc.errors if str(e).strip()))[:400]
        return {"ok": False, "nodes": [], "message": f"Could not build the USD component: {detail}"}
    except (hou.Error, KeyError) as exc:
        _destroy(hou, created)
        return {"ok": False, "nodes": [], "message": f"Houdini error while building the component: {exc}"}
    lods = f"{len(plan.lods)} LOD(s)" + (" as a 'lod' variant set" if len(plan.lods) > 1 else "")
    n_mats = sum(len(sp) for _, sp in plan.mat_variants)
    mats = f"{n_mats} MaterialX material(s)" if n_mats else "no materials (no texture files)"
    msg = (f"{'Rebuilt (replaced the earlier node)' if replaced else 'Built'} USD component {plan.node_name}: "
           f"{lods}, {mats}. Written to {plan.usd_path}.")
    if plan.notes:
        msg += " " + "; ".join(plan.notes) + "."
    gallery_note, item = _maybe_register_gallery(asset, options, plan)
    if gallery_note:
        msg += " " + gallery_note
    return {"ok": True, "message": msg, "nodes": [n.path() for n in created], "usd": plan.usd_path,
            **({"gallery": item} if item else {})}


def _maybe_register_gallery(asset: dict, options: dict, plan: "ComponentPlan"):
    """Opt-in (option ``gallery``). A failure here is reported but never fails the import."""
    if not options.get("gallery"):
        return "", None
    db = asset.get("gallery_db")
    if not db:
        return "Asset Gallery registration skipped: no catalog location was provided.", None
    from . import gallery
    listing = asset.get("listing") or {}
    try:
        item = gallery.register(
            db, plan.name, plan.usd_path, asset.get("preview"),
            {"publisher": listing.get("seller"), "url": listing.get("url"),
             "license": ", ".join(listing.get("licenses") or []),
             "asset_type": asset.get("asset_type"), "lods": len(plan.lods)},
            [asset.get("asset_type"), *(listing.get("tags") or [])])
        return f"Added to the FabBridge Asset Gallery ({db}).", item
    except Exception as exc:
        return f"Asset Gallery registration failed: {exc}.", None


def _set_default_variants(co, geo: str | None, mtl: str | None) -> None:
    """Make LOD0 / the chosen resolution the default selection (otherwise the LAST variant wins)."""
    if not (geo or mtl):
        return
    co.parm("setdefaultvariants").set(1)                  # the two names below are ignored while this is off
    for parm, value in (("variantdefaultgeo", geo), ("variantdefaultmtl", mtl)):
        p = co.parm(parm)
        if value and p is not None:
            p.set(value)


def _bind_materials(cm, paths: list[str]) -> None:
    """Bind the first material to all geometry (Phase 5: one material set per asset; multi-set binding is
    reported, not guessed)."""
    cm.parm("nummaterials").set(1)
    cm.parm("primpattern1").set("/ASSET/geo/*")
    cm.parm("matspecpath1").set(paths[0])


def run_material_only(asset: dict, options: dict | None = None) -> dict:
    """Texture-only asset (a Fab "surface"): create ready-to-assign MaterialX materials in /stage.

    No geometry is invented. One Material Library LOP holds the materials under /materials/<name>; assign them
    with an Assign Material LOP. If several texture resolutions are present only the best one (within the cap)
    is built and the others are mentioned, instead of guessing at variants without geometry.
    """
    options = options or {}
    name = str(asset.get("name") or "material")
    textures = asset.get("textures") or []
    variants, default_tag = plan_material_variants(textures, name, options)
    specs = next((sp for tag, sp in variants if tag == default_tag), variants[0][1] if variants else [])
    if not specs:
        return {"ok": False, "nodes": [], "message": "No texture in this asset could be assigned a material role "
                                                     "(base colour, roughness, normal, ...)."}
    for sp in specs:                                        # a single material keeps its plain name
        if default_tag and sp.name.endswith("_" + default_tag):
            sp.name = sp.name[: -len(default_tag) - 1]
    nm = node_name(name)
    import hou
    from ..materials import karma
    created: list = []
    try:
        with hou.undos.group("FabBridge material import"):
            ml = hou.node("/stage").createNode("materiallibrary")
            created.append(ml)
            ml.setName(f"{nm}_materials", unique_name=True)
            emitted = [karma.emit_material(ml, sp, options) for sp in specs]
            paths = karma.register_materials(ml, emitted, "/materials/")
            errs = _cook(hou, ml)
            if errs:
                raise _ReadFailure(errs)
            ml.setComment(f"FabBridge: {name}")
            ml.setDisplayFlag(True)
            ml.setSelected(True, clear_all_selected=True)
    except _ReadFailure as exc:
        _destroy(hou, created)
        detail = "; ".join(dict.fromkeys(str(e).strip() for e in exc.errors if str(e).strip()))[:400]
        return {"ok": False, "nodes": [], "message": f"Could not build the materials: {detail}"}
    except (hou.Error, KeyError) as exc:
        _destroy(hou, created)
        return {"ok": False, "nodes": [], "message": f"Houdini error while building the materials: {exc}"}
    notes = []
    for sp in specs:
        notes += [f"{sp.name}: {n}" for n in sp.notes] + [f"{sp.name}: {u}" for u in sp.unused]
    if len(variants) > 1:
        others = [t for t, _ in variants if t != default_tag]
        notes.append(f"other texture resolutions available ({', '.join(others)}); built {default_tag}")
    msg = (f"Created {len(specs)} MaterialX material(s) in {ml.path()}: " + ", ".join(paths)
           + ". No geometry in this asset: assign with an Assign Material LOP.")
    if notes:
        msg += " " + "; ".join(notes) + "."
    return {"ok": True, "message": msg, "nodes": [ml.path()], "materials": paths}
