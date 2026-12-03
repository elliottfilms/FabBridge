"""HDRI import: a Solaris Dome Light ready for Karma.

Verified in Houdini 21 (hython, tests/hython/test_hdri.py):
  * Karma reads a dome-light EXR as **linear Rec.709** and converts it to the rendering space (ACEScg with an ACES
    OCIO config): measured by rendering a known colour; setting a colour-space tag on the texture changes nothing, so
    none is written. Poly Haven HDRIs are expected to be linear Rec.709 (assumption: not independently verified).
  * the dome is visible as the render background by default.
  * exposure is in stops (+1 EV doubles the light), intensity is a linear multiplier, rotation turns the dome about Y.
The HDRI file is only referenced, never copied, converted or modified.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from ..importer import ImportPlanError, _destroy, node_name

# Parameter names of domelight::3.0 (identical in Houdini 21.0 and 22.0, verified).
TEXTURE, FORMAT, EXPOSURE, INTENSITY = ("xn__inputstexturefile_r3ah", "xn__inputstextureformat_06ah",
                                        "xn__inputsexposure_vya", "xn__inputsintensity_i0a")
FORMAT_ORDER = ("exr", "hdr")


@dataclass
class HdriPlan:
    name: str
    file: str
    format: str
    resolution: str | None
    exposure: float
    intensity: float
    rotation: float
    notes: list


def _k(res: str | None) -> int:
    m = re.fullmatch(r"(\d+)\s*[kK]", res or "")
    return int(m.group(1)) if m else 0


def plan_hdri(asset: dict, options: dict | None = None) -> HdriPlan:
    options = options or {}
    cands = [h for h in asset.get("hdris") or [] if isinstance(h, dict)]
    if not cands:
        raise ImportPlanError("This asset has no environment map (.exr/.hdr) to import.")
    usable = []
    for h in cands:
        f = str(h.get("file") or "")
        if not os.path.isabs(f):
            raise ImportPlanError("The environment map path is not absolute.")
        if os.path.isfile(f):
            usable.append(h)
    if not usable:
        raise ImportPlanError(f"File not found: {cands[0].get('file')}")
    cap = options.get("max_resolution")                         # pixels of width, e.g. 4096 -> up to 4K
    if cap:
        within = [h for h in usable if _k(h.get("resolution")) * 1024 <= cap]
        usable = within or [min(usable, key=lambda h: _k(h.get("resolution")))]
    want = (options.get("hdri_format") or "").lower()
    best_res = max(_k(h.get("resolution")) for h in usable)
    top = [h for h in usable if _k(h.get("resolution")) == best_res]
    pick = sorted(top, key=lambda h: (str(h.get("format")).lower() != want, FORMAT_ORDER.index(str(h.get("format")).lower())
                                      if str(h.get("format")).lower() in FORMAT_ORDER else 9))[0]
    notes = []
    if len(cands) > 1:
        notes.append(f"{len(cands) - 1} other environment file(s) (other resolutions/formats) were not used")
    for key, lo, hi in (("exposure", -20, 20), ("intensity", 0, 1e6)):
        v = options.get(key)
        if v is not None and not (lo <= float(v) <= hi):
            raise ImportPlanError(f"{key} {v} is outside the allowed range {lo} to {hi}.")
    return HdriPlan(str(asset.get("name") or "hdri"), str(pick["file"]), str(pick["format"]).lower(), pick.get("resolution"),
                    float(options.get("exposure", 0.0)), float(options.get("intensity", 1.0)),
                    float(options.get("rotation", 0.0)), notes)


def run_hdri(asset: dict, options: dict | None = None) -> dict:
    """Create the dome light. Returns {'ok','message','nodes'}. Main thread only."""
    try:
        plan = plan_hdri(asset, options)
    except ImportPlanError as exc:
        return {"ok": False, "message": str(exc), "nodes": []}
    import hou

    created: list = []
    try:
        with hou.undos.group("FabBridge HDRI import"):
            nm = node_name(plan.name)
            dome = hou.node("/stage").createNode("domelight::3.0")
            created.append(dome)
            dome.setName(nm, unique_name=True)
            dome.parm("primpath").set(f"/lights/{dome.name()}")        # unique prim path per import
            dome.parm(TEXTURE).set(plan.file.replace("\\", "/"))
            dome.parm(FORMAT).set("latlong")
            dome.parm(EXPOSURE).set(plan.exposure)
            dome.parm(INTENSITY).set(plan.intensity)
            if plan.rotation:
                dome.parm("ry").set(plan.rotation)
            dome.setComment(f"FabBridge: {plan.name}\n{plan.file}")
            try:
                dome.cook(force=True)
            except hou.OperationFailed:
                pass
            errs = [str(e) for e in dome.errors()]
            if errs:
                _destroy(hou, created)
                return {"ok": False, "nodes": [], "message": f"Houdini could not create the dome light: {'; '.join(errs)[:300]}"}
            dome.setDisplayFlag(True)
            dome.setSelected(True, clear_all_selected=True)
    except hou.Error as exc:
        _destroy(hou, created)
        return {"ok": False, "nodes": [], "message": f"Houdini error: {exc}"}
    res = f" {plan.resolution}" if plan.resolution else ""
    msg = (f"Created dome light {created[0].name()} from {os.path.basename(plan.file)} ({plan.format.upper()}{res}); "
           f"exposure {plan.exposure:+g} EV, intensity {plan.intensity:g}, rotation {plan.rotation:g}°. "
           "Karma reads it as linear Rec.709 and converts to your rendering space.")
    if plan.notes:
        msg += " " + "; ".join(plan.notes) + "."
    return {"ok": True, "message": msg, "nodes": [n.path() for n in created]}
