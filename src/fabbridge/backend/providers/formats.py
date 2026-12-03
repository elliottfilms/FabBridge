"""Choosing the download format that Houdini can actually use.

Rules (documented in README):
* Only formats Houdini reads directly are ever chosen automatically: USD, FBX, Alembic, OBJ, glTF/GLB.
* Application-specific project formats (.blend, .uasset, .max, .ma/.mb, .c4d, .skp, ZBrush, Substance...) are never chosen and
  never treated as geometry. They stay visible as "available source formats".
* Preference order is USD > FBX > Alembic > OBJ > glTF/GLB, but a provider can say a format is unusable for a given asset
  (``unusable``: e.g. a USD export without textures) and the next one is taken.
* Unknown formats are labelled *unknown*, never assumed compatible.
"""
from __future__ import annotations

from dataclasses import dataclass, field

USD = ("usd", "usdc", "usda", "usdz")
# USDZ, GLB and glTF come after FBX/OBJ on purpose: they pack their textures INSIDE the file, so the loose texture files
# FabBridge classifies into MaterialX materials are not there; a Megascans FBX package ships real texture files.
PREFERENCE = ("usd", "usdc", "usda", "fbx", "abc", "obj", "usdz", "glb", "gltf")
READABLE = set(PREFERENCE)
NOT_FOR_HOUDINI = {
    "blend": "a Blender project, not geometry Houdini can read", "uasset": "an Unreal Engine asset (needs Unreal)",
    "umap": "an Unreal Engine level", "uproject": "an Unreal Engine project", "max": "a 3ds Max scene",
    "ma": "a Maya scene", "mb": "a Maya scene", "c4d": "a Cinema 4D scene", "skp": "a SketchUp scene",
    "zpr": "a ZBrush project", "ztl": "a ZBrush tool", "spp": "a Substance Painter project", "sbsar": "a Substance archive",
    "unitypackage": "a Unity package", "fbx-unreal": "an Unreal-specific export",
}
NICE = {"usd": "USD", "usdc": "USD", "usda": "USD", "usdz": "USDZ", "fbx": "FBX", "abc": "Alembic", "obj": "OBJ",
        "glb": "glTF", "gltf": "glTF", "blend": "Blender"}


def norm(fmt: str) -> str:
    return (fmt or "").lower().lstrip(".")


def houdini_readable(fmt: str) -> bool:
    return norm(fmt) in READABLE


def compatibility(fmt: str) -> str:
    """'houdini' | 'incompatible' | 'unknown'."""
    f = norm(fmt)
    return "houdini" if f in READABLE else ("incompatible" if f in NOT_FOR_HOUDINI else "unknown")


@dataclass
class FormatChoice:
    format: str | None
    reason: str
    candidates: list[str] = field(default_factory=list)          # Houdini-usable, best first
    excluded: list[tuple[str, str]] = field(default_factory=list)   # (format, why not)

    @property
    def ok(self) -> bool:
        return self.format is not None

    def explain(self) -> str:
        if not self.ok:
            return self.reason
        txt = f"{NICE.get(self.format, self.format.upper())}: {self.reason}"
        if self.excluded:
            txt += " Not used: " + "; ".join(f"{NICE.get(f, f.upper())} ({why})" for f, why in self.excluded) + "."
        return txt


def choose_format(available: list[str], unusable: dict[str, str] | None = None) -> FormatChoice:
    """Pick the best Houdini format from what an asset offers. ``unusable`` maps format -> reason a provider found it
    unfit for this particular asset."""
    unusable = {norm(k): v for k, v in (unusable or {}).items()}
    seen: list[str] = []
    for f in available:
        f = norm(f)
        if f and f not in seen:
            seen.append(f)
    excluded, usable = [], []
    for f in seen:
        if f in unusable:
            excluded.append((f, unusable[f]))
        elif f in READABLE:
            usable.append(f)
        else:
            excluded.append((f, NOT_FOR_HOUDINI.get(f, "not a format Houdini is known to read")))
    usable.sort(key=PREFERENCE.index)
    if not usable:
        offered = ", ".join(f.upper() for f in seen) or "none"
        return FormatChoice(None, f"None of the offered formats ({offered}) can be imported into Houdini directly.", [], excluded)
    best = usable[0]
    why = {"usd": "native to Solaris, loads without conversion", "usdc": "native to Solaris", "usda": "native to Solaris",
           "usdz": "packaged USD (textures inside the archive)", "fbx": "the most reliable polygon exchange format for Houdini",
           "abc": "baked geometry that Houdini reads natively", "obj": "plain geometry; materials are rebuilt from the textures",
           "glb": "glTF is readable in Houdini", "gltf": "glTF is readable in Houdini"}[best]
    if best in USD:
        pass
    elif any(f in USD for f in (u for u, _ in excluded)):
        why += "; the USD export was skipped"
    return FormatChoice(best, why, usable, [e for e in excluded])
