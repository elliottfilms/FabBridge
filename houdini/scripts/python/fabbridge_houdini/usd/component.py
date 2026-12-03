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

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..importer import (FORMAT_PRIORITY, READERS, USD_FORMATS, ImportPlanError, _ReadFailure, _destroy, _hou_path, build_reader,
                        import_scale, node_name, replace_or_create, tag_display_name)
from ..materials.spec import MaterialSpec, build_specs

log = logging.getLogger("fabbridge_houdini")


@dataclass
class LodSource:
    index: int
    file: str
    format: str
    reader: str
    # Other USD files of the same asset at the same LOD (Megaplants ships tree A, B, C, D ...). Only the USD scene route
    # uses them (as variants); the polygon route reads just ``file``.
    alts: list = field(default_factory=list)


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
        alts = []
        if fmt in USD_FORMATS:
            for m in sorted(levels[idx], key=lambda x: str(x.get("file") or "")):
                f, mf = str(m.get("file") or ""), str(m.get("format", "")).lower()
                if f != path and mf in USD_FORMATS and os.path.isabs(f) and os.path.isfile(f):
                    alts.append(LodSource(idx, f, mf, READERS[mf]))
        lods.append(LodSource(idx, path, fmt, READERS[fmt], alts))
    if options.get("lods", "all") == "best":
        lods = lods[:1]
    converted = asset.get("converted_dir")
    if not converted or not os.path.isabs(str(converted)):
        raise ImportPlanError("No library 'converted' folder was provided, so the component can't be written.")
    name = str(asset.get("name") or "asset")
    nm = node_name(name, asset.get("uid"))
    out_dir = str(Path(converted) / "usd" / nm)
    notes = []
    textures = asset.get("textures") or []
    variants, default_mtl = plan_material_variants(textures, name, options)
    specs = next((sp for tag, sp in variants if tag == default_mtl), variants[0][1] if variants else [])
    if not specs and textures:
        notes.append("no texture could be assigned a role")
    if specs:
        from .. import ocio
        w = ocio.warning(options)
        if w:
            notes.append(w)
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


def scene_features(path: str) -> dict | None:
    """What an AUTHORED USD scene carries that a polygon round trip (File SOP -> Component Geometry) would lose: point instancers
    (a Megaplants tree places thousands of leaf / twig instances this way), authored materials and skeletons.

    Returns {'root', 'instancers', 'materials', 'skeletons', 'native'} or None when it cannot be told (no ``pxr``, unreadable
    file, or no single root prim to reference). ``native`` is True when the scene is worth referencing as it is. Opens the
    stage lazily and only walks prims, so it does not read mesh data (a 140 MB file takes about a second)."""
    try:
        from pxr import Usd, UsdGeom, UsdShade, UsdSkel
    except ImportError:
        return None
    try:
        stage = Usd.Stage.Open(str(path))
    except Exception:                                    # noqa: BLE001 - pxr raises its own Tf errors
        return None
    if stage is None:
        return None
    default = stage.GetDefaultPrim()
    roots = [default] if default and default.IsValid() else list(stage.GetPseudoRoot().GetChildren())
    if len(roots) != 1:
        return None
    n = {"instancers": 0, "materials": 0, "skeletons": 0}
    for prim in stage.Traverse(Usd.PrimAllPrimsPredicate):
        if prim.IsA(UsdGeom.PointInstancer):
            n["instancers"] += 1
        elif prim.IsA(UsdShade.Material):
            n["materials"] += 1
        elif prim.IsA(UsdSkel.Skeleton):
            n["skeletons"] += 1
    return {"root": roots[0].GetName(), **n, "native": any(n.values())}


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

    if len(plan.lods) == 1 and plan.lods[0].format in USD_FORMATS and options.get("usd_scene", "reference") != "polygons":
        feats = scene_features(plan.lods[0].file)
        if feats and feats["native"]:                     # keep instancers / materials: do not flatten to polygons
            return run_usd_reference(asset, plan, options, feats)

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
            _adopt_box_name(plan, box)                    # a second instance gets its own name, prim path and output folder
            nm = plan.node_name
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
            box.node("output0").setInput(0, tag_display_name(hou, box, co, "/" + nm, plan.name))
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


def variant_names(files: list[str]) -> list[str]:
    """Short, unique variant names from file names: the part after the longest common prefix (cut back to a word boundary), so
    Tree_Black_Alder_01_A / _01_B / _Branches become 01_A, 01_B, Branches. A single file keeps its full name."""
    stems = [Path(f).stem for f in files]
    if len(stems) > 1:
        pre = os.path.commonprefix(stems)
        pre = pre[: pre.rfind("_") + 1] if "_" in pre else ""
        stems = [x[len(pre):] or x for x in stems]
    names, seen = [], set()
    for x in stems:
        n = re.sub(r"[^A-Za-z0-9_]", "_", x) or "variant"
        base, k = n, 2
        while n in seen:
            n, k = f"{base}_{k}", k + 1
        seen.add(n)
        names.append(n)
    return names


def _adopt_box_name(plan, box) -> None:
    """The node may have been renamed to stay unique (importing the same asset again as a duplicate). The prim path and the
    output folder follow the node, so the second instance never shares a prim or overwrites the first one's files."""
    final = box.name()
    if final == plan.node_name:
        return
    suffix = final[len(plan.node_name):] if final.startswith(plan.node_name) else "_" + final
    plan.output_dir = plan.output_dir + suffix
    plan.node_name = final
    plan.usd_path = (Path(plan.output_dir) / f"{final}.usd").as_posix()


def _reference_node(box, path: str, root: str, prim: str, name: str):
    ref = box.createNode("reference::2.0", name)
    ref.parm("num_files").set(1)
    ref.parm("filepath1").set(_hou_path(path))
    ref.parm("primpath1").set(prim)
    ref.parm("filerefprim1").set("")                       # '' = the explicit prim path below (menu: automatic / default / '')
    ref.parm("filerefprimpath1").set("/" + root)
    return ref


def run_usd_reference(asset: dict, plan: "ComponentPlan", options: dict, feats: dict) -> dict:
    """Bring an authored USD scene into /stage AS IT IS: one Reference LOP inside the usual ``fab_<name>`` subnet.

    The Component Builder route reads geometry through a File SOP, which turns the scene into plain polygons: point instancers
    (all the leaves of a Quixel / Megaplants tree), authored materials and skeletons are lost. Referencing the file keeps the
    whole scene exactly as the artist authored it, and nothing is copied (the source file stays where it is). Main thread only.
    """
    import hou

    lod = plan.lods[0]
    created: list = []
    skipped: list = []                                          # files that could not be referenced (reported, never silent)
    variant_label: list = []
    unit_note = ""
    uid = str(asset.get("uid") or plan.name) + "|component"
    try:
        with hou.undos.group("FabBridge USD import"):
            box, replaced = replace_or_create(hou, hou.node("/stage"), "subnet", plan.node_name, uid, bool(options.get("duplicate")))
            created.append(box)
            _adopt_box_name(plan, box)
            prim = "/" + plan.node_name
            variants = [(lod.file, feats["root"])]
            for alt in lod.alts:                              # the asset's other USD files become variants of one prim
                f2 = scene_features(alt.file)
                if f2:
                    variants.append((alt.file, f2["root"]))
                else:
                    skipped.append(os.path.basename(alt.file))
            if len(variants) == 1:
                tail = _reference_node(box, lod.file, feats["root"], prim, "source")
                errs = _cook(hou, tail)
            else:
                names = variant_names([f for f, _ in variants])
                base = box.createNode("primitive", "base")
                base.parm("primpath").set(prim)
                tail = base
                for i, ((f, root), vname) in enumerate(zip(variants, names)):
                    ref = _reference_node(box, f, root, prim, f"ref_{vname}")
                    av = box.createNode("addvariant", f"variant_{vname}")
                    av.setInput(0, tail)
                    av.setInput(1, ref)
                    av.parm("primpath").set(prim)
                    av.parm("variantset").set("variant")
                    av.parm("variantname").set(vname)
                    av.parm("setvariantselection").set(1 if i == 0 else 0)      # the first file is the default
                    tail = av
                variant_label = names
                errs = _cook(hou, tail)
            if errs:
                raise _ReadFailure(errs)
            from .. import units
            uf = units.factor(lod.file, options)
            if abs(uf - 1.0) > 1e-9:                          # the scene may be in other units than the file (cm vs m)
                tail = units.stage_scale_node(hou, box, tail, prim, uf)
                unit_note = f" Scaled x{uf:g} from the file's units to the scene's."
            box.node("output0").setInput(0, tag_display_name(hou, box, tail, prim, plan.name))
            box.layoutChildren()
            box.setComment(f"FabBridge: {plan.name}\n{lod.file}")
            box.setDisplayFlag(True)
            box.setSelected(True, clear_all_selected=True)
            created = [box]
    except _ReadFailure as exc:
        _destroy(hou, created)
        detail = "; ".join(dict.fromkeys(str(e).strip() for e in exc.errors if str(e).strip()))[:400]
        return {"ok": False, "nodes": [], "message": f"Could not reference the USD scene: {detail}"}
    except (hou.Error, KeyError) as exc:
        _destroy(hou, created)
        return {"ok": False, "nodes": [], "message": f"Houdini error while referencing the USD scene: {exc}"}
    kept = [f"{feats[k]} {label}" for k, label in (("instancers", "point instancer(s)"), ("materials", "material(s)"),
                                                   ("skeletons", "skeleton(s)")) if feats[k]]
    shown_files = f"{os.path.basename(lod.file)}" if not variant_label else f"{len(variant_label)} files"
    msg = (f"{'Rebuilt (replaced the earlier node)' if replaced else 'Built'} USD scene {plan.node_name} by referencing "
           f"{shown_files} as authored (kept: {', '.join(kept)}). Nothing was converted or copied.")
    if variant_label:
        msg += (f" The files are variants of one prim (variant set 'variant': {', '.join(variant_label)}; default "
                f"{variant_label[0]}): switch with a Set Variant LOP or the Scene Graph Details panel.")
    if plan.specs:
        msg += f" The scene's own materials are used; {len(plan.specs)} downloaded texture set(s) were not applied."
    if skipped:
        msg += f" Not imported (could not be read as a single scene): {', '.join(skipped)}."
    msg += unit_note + _validation_note(lod.file)
    plan.usd_path = lod.file.replace("\\", "/")                 # the gallery entry points at the scene itself
    gallery_note, item = _maybe_register_gallery(asset, options, plan)
    if gallery_note:
        msg += " " + gallery_note
    return {"ok": True, "message": msg, "nodes": [n.path() for n in created], "usd": plan.usd_path,
            **({"gallery": item} if item else {})}


def _validation_note(path: str) -> str:
    """Run the USD diagnostic on a scene that was just referenced and say so when it finds a reason for flat shading (materials
    outside the default prim, missing textures, ...). The full report goes to the log; never raises."""
    try:
        from .diagnose import diagnose, format_report
        d = diagnose(path)
    except Exception:                                            # noqa: BLE001 - a check must never fail an import
        log.debug("USD validation unavailable", exc_info=True)
        return ""
    if d["ok"]:
        return ""
    log.warning("%s", format_report(d))
    shown = "; ".join(d["problems"][:2]) + (f"; and {len(d['problems']) - 2} more" if len(d["problems"]) > 2 else "")
    return f" Check found {len(d['problems'])} problem(s) that can make it render flat: {shown}. Right-click > Validate asset for the full report."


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
