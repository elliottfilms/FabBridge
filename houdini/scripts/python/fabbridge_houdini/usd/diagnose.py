"""Why does an authored USD asset (Megaplants and other Quixel/Fab USD) render flat grey / one colour in Karma?

``diagnose(path)`` reads the stage with ``pxr`` (no Houdini nodes are made) and reports the things that cause it:

* the default prim, and whether every Material lives INSIDE it (a Reference LOP only brings in the referenced prim's subtree,
  so materials authored beside it are silently left behind);
* every ``material:binding`` (all-purpose, ``full`` and ``preview`` purposes): which Material it targets, and whether that target
  exists and is inside the default prim;
* every texture a shader reads: the path as authored, where USD resolves it, and whether the file exists (UDIM tiles are
  looked up on disk);
* the shader type of each Material surface (UsdPreviewSurface, MaterialX standard surface, something else), and whether it has
  an opacity or translucency/subsurface input.

``format_report`` turns that into text (also written to the log). Run it from a shell as
``hython -m fabbridge_houdini.usd.diagnose <file.usd>``; the app's right-click > Validate asset calls it too.
Pure ``pxr`` + the standard library, so it also runs under any Python that has ``usd-core``.
"""
from __future__ import annotations

import glob
import logging
import os
import re

log = logging.getLogger("fabbridge_houdini")

PURPOSES = ("", "full", "preview")                  # '' = all purpose
SURFACE_IDS = {"UsdPreviewSurface": "UsdPreviewSurface", "ND_standard_surface_surfaceshader": "MaterialX standard surface",
               "ND_open_pbr_surface_surfaceshader": "MaterialX OpenPBR", "ND_gltf_pbr_surfaceshader": "MaterialX glTF PBR"}
OPACITY_INPUTS = ("opacity", "opacityThreshold")
TRANSLUCENT_INPUTS = ("transmission", "subsurface", "subsurface_color", "transmission_color", "thin_walled", "emissiveColor")


def _tile_files(resolved_or_authored: str) -> list[str]:
    """Files matching a path that may contain <UDIM>."""
    if "<UDIM>" in resolved_or_authored:
        return sorted(glob.glob(resolved_or_authored.replace("<UDIM>", "[0-9][0-9][0-9][0-9]")))
    return [resolved_or_authored] if os.path.isfile(resolved_or_authored) else []


def _resolve(layer_path: str, authored: str) -> str:
    """Where a texture path authored in ``layer_path`` points on disk, as a plain path ('' if it cannot be told)."""
    if not authored:
        return ""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]+://", authored):
        return authored
    p = authored.replace("\\", "/")
    if os.path.isabs(p) or re.match(r"^[a-zA-Z]:/", p):
        return os.path.normpath(p).replace("\\", "/")
    return os.path.normpath(os.path.join(os.path.dirname(layer_path), p)).replace("\\", "/")


def _is_under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _surface_source(mat, ctx: str):
    """The surface shader for a render context ('' = universal). The USD API takes one context (newer builds) or a list (older)."""
    try:
        return mat.ComputeSurfaceSource(ctx)[0]
    except Exception:                                      # noqa: BLE001 - signature differs between USD versions
        return mat.ComputeSurfaceSource([ctx])[0]


def diagnose(path: str) -> dict:
    """Return the findings as plain data (see the module docstring). ``problems`` is a list of one-line strings, empty when the
    asset looks structurally fine."""
    from pxr import Ar, Sdf, Usd, UsdShade

    path = str(path)
    out: dict = {"file": path, "ok": False, "problems": [], "default_prim": "", "materials": [], "bindings": [], "textures": [],
                 "counts": {}}
    if not os.path.isfile(path):
        out["problems"].append(f"file not found: {path}")
        return out
    try:
        stage = Usd.Stage.Open(path)
    except Exception as exc:                              # noqa: BLE001 - pxr raises its own Tf errors
        out["problems"].append(f"USD could not open the file: {exc}")
        return out
    if stage is None:
        out["problems"].append("USD could not open the file")
        return out
    problems = out["problems"]
    root_layer = stage.GetRootLayer().realPath or path
    default = stage.GetDefaultPrim()
    droot = default.GetPath().pathString if default and default.IsValid() else ""
    out["default_prim"] = droot
    if not droot:
        problems.append("no defaultPrim: a Reference LOP cannot pick the asset's prim automatically")
    tops = [p.GetName() for p in stage.GetPseudoRoot().GetChildren()]
    out["top_level_prims"] = tops
    if droot and len(tops) > 1:
        outside = [t for t in tops if "/" + t != droot]
        problems.append(f"{len(outside)} top-level prim(s) sit beside the defaultPrim ({', '.join(outside[:5])}): a reference to "
                        f"{droot} does not bring them in")

    materials, shaders, geo_prims = [], [], []
    for prim in stage.Traverse(Usd.PrimAllPrimsPredicate):
        if prim.IsA(UsdShade.Material):
            materials.append(prim)
        elif prim.IsA(UsdShade.Shader):
            shaders.append(prim)
        if prim.HasAPI(UsdShade.MaterialBindingAPI) or prim.GetRelationship("material:binding") or any(
                prim.GetRelationship(f"material:binding:{p}") for p in PURPOSES if p):
            geo_prims.append(prim)
    mat_paths = {m.GetPath().pathString for m in materials}
    outside_mats = [m for m in mat_paths if droot and not _is_under(m, droot)]
    out["counts"] = {"materials": len(materials), "shaders": len(shaders), "bound_prims": len(geo_prims)}
    if not materials:
        problems.append("the file has no Material prims at all: the asset renders with the default grey unless materials are "
                        "built from the textures")
    if outside_mats:
        problems.append(f"{len(outside_mats)} of {len(materials)} Material(s) are outside the defaultPrim {droot} (e.g. "
                        f"{sorted(outside_mats)[0]}): referencing only {droot} drops them")

    for m in materials:
        info = {"path": m.GetPath().pathString, "inside_default_prim": (not droot) or _is_under(m.GetPath().pathString, droot),
                "surface": "", "surface_id": "", "opacity": False, "translucency": False}
        mat = UsdShade.Material(m)
        for ctx in ("", "mtlx", "karma"):
            try:
                sh = _surface_source(mat, ctx)
            except Exception:                              # noqa: BLE001
                sh = None
            if sh and sh.GetPrim().IsValid():
                sid = sh.GetShaderId() or ""
                info["surface_id"] = sid
                info["surface"] = SURFACE_IDS.get(sid, sid or "unknown shader")
                names = {i.GetBaseName() for i in sh.GetInputs() if i.HasConnectedSource() or i.Get() is not None}
                info["opacity"] = any(n in names for n in OPACITY_INPUTS)
                info["translucency"] = any(n in names for n in TRANSLUCENT_INPUTS if n != "emissiveColor")
                info["render_context"] = ctx or "all"
                break
        if not info["surface"]:
            problems.append(f"{info['path']}: no surface shader output found (flat shading)")
        out["materials"].append(info)

    for prim in geo_prims:
        api = UsdShade.MaterialBindingAPI(prim)
        for purpose in PURPOSES:
            rel = api.GetDirectBindingRel(purpose) if purpose else api.GetDirectBindingRel()
            targets = rel.GetTargets() if rel else []
            for t in targets:
                tp = t.pathString
                exists = stage.GetPrimAtPath(t).IsValid() and stage.GetPrimAtPath(t).IsA(UsdShade.Material)
                rec = {"prim": prim.GetPath().pathString, "purpose": purpose or "allPurpose", "target": tp, "target_exists": exists,
                       "target_inside_default_prim": (not droot) or _is_under(tp, droot)}
                out["bindings"].append(rec)
    for r in out["bindings"]:
        if not r["target_exists"]:
            problems.append(f"{r['prim']} ({r['purpose']}) is bound to {r['target']}, which is not a Material in this stage")
        elif not r["target_inside_default_prim"]:
            problems.append(f"{r['prim']} ({r['purpose']}) is bound to {r['target']}, outside the defaultPrim")
    by_prim: dict = {}
    for r in out["bindings"]:
        by_prim.setdefault(r["prim"], set()).add(r["purpose"])
    if out["bindings"] and not any(r["purpose"] == "allPurpose" for r in out["bindings"]):
        problems.append("materials are bound only for the 'full' / 'preview' purpose; a render that asks for the all-purpose "
                        "binding finds none (flat grey)")
    if materials and not out["bindings"]:
        problems.append("Materials exist but no prim has a material:binding (not even through a collection): nothing uses them")

    resolver = Ar.GetResolver()
    for sp in shaders:
        sh = UsdShade.Shader(sp)
        if (sh.GetShaderId() or "") not in ("UsdUVTexture", "ND_image_color3", "ND_image_float", "ND_image_vector3", "ND_tiledimage_color3",
                                           "ND_tiledimage_float", "ND_tiledimage_vector3"):
            continue
        inp = sh.GetInput("file")
        if inp is None:
            continue
        val = inp.Get()
        authored = getattr(val, "path", "") or ""
        resolved_by_usd = getattr(val, "resolvedPath", "") or ""
        layer = stage.GetRootLayer().realPath or path
        for spec in sp.GetPrimStack():
            layer = spec.layer.realPath or layer
            break
        resolved = resolved_by_usd or _resolve(layer, authored)
        tiles = _tile_files(resolved) if resolved else []
        rec = {"shader": sp.GetPath().pathString, "authored": authored, "resolved": resolved, "exists": bool(tiles),
               "udim": "<UDIM>" in authored, "tiles": len(tiles)}
        out["textures"].append(rec)
        if not authored:
            problems.append(f"{rec['shader']}: texture shader has no file authored")
        elif not tiles:
            problems.append(f"{rec['shader']}: texture not found: authored '{authored}', resolved '{resolved or '(unresolved)'}'")
    out["ok"] = not problems
    return out


def format_report(d: dict) -> str:
    L = [f"Validate asset: {d['file']}", f"  defaultPrim: {d.get('default_prim') or '(none)'}   top-level prims: "
         f"{', '.join(d.get('top_level_prims') or []) or '(none)'}",
         f"  counts: {d.get('counts')}"]
    L.append("  materials:")
    for m in d.get("materials", [])[:40]:
        L.append(f"    {m['path']}  inside default prim: {m['inside_default_prim']}  surface: {m['surface'] or '-'}"
                 f"{'  opacity' if m['opacity'] else ''}{'  translucency/subsurface' if m['translucency'] else ''}")
    if len(d.get("materials", [])) > 40:
        L.append(f"    ... {len(d['materials']) - 40} more")
    L.append("  bindings (prim, purpose -> material):")
    for b in d.get("bindings", [])[:40]:
        L.append(f"    {b['prim']} [{b['purpose']}] -> {b['target']}  exists: {b['target_exists']}  inside default prim: "
                 f"{b['target_inside_default_prim']}")
    L.append("  textures (authored -> resolved, exists):")
    for t in d.get("textures", [])[:60]:
        L.append(f"    {t['shader']}: '{t['authored']}' -> '{t['resolved']}'  exists: {t['exists']}"
                 f"{'  UDIM tiles: %d' % t['tiles'] if t['udim'] else ''}")
    L.append("  RESULT: " + ("no structural problem found" if d["ok"] else f"{len(d['problems'])} problem(s)"))
    L += [f"    - {p}" for p in d["problems"]]
    return "\n".join(L)


def main(argv=None) -> int:
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m fabbridge_houdini.usd.diagnose <file.usd>")
        return 2
    d = diagnose(args[0])
    print(format_report(d))
    return 0 if d["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
