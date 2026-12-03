"""Renderer-neutral material description. PURE PYTHON: no ``hou``, no renderer knowledge.

``build_specs`` turns the texture files actually found in a downloaded asset into one or more
``MaterialSpec`` objects. Emitters (``karma.py`` today; Arnold/Redshift later) turn a spec into a
shader network. Nothing here assumes a texture exists: absent maps are simply absent.

Colour management rules (never inferred from pixels):
  * base colour and emissive are COLOUR data: authored in sRGB, tagged ``srgb_texture``. The renderer's
    OCIO config converts them to the working space (e.g. ACEScg). No conversion is baked into the files.
  * everything else (roughness, metallic, normal, displacement, opacity, packed maps) is NON-COLOUR data:
    tagged ``Raw`` so no colour transform can touch it.
  * EXR/HDR colour maps are assumed to be scene-linear Rec.709 (``lin_rec709``); this is an assumption and
    is recorded in the spec notes.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

COLOR_ROLES = {"base_color", "emissive"}
SIGNATURE = {"base_color": "color3", "emissive": "color3", "opacity": "color3", "roughness": "float",
             "metallic": "float", "displacement": "float", "normal": "vector3"}
LINEAR_EXTS = {".exr", ".hdr"}
LOSSLESS_RANK = {".exr": 0, ".tif": 1, ".tiff": 1, ".png": 2, ".tga": 3, ".jpg": 4, ".jpeg": 4, ".webp": 5}

# word lists mirror the application's texture classifier; used only to derive a material-set name
_ROLE_WORDS = {"basecolor", "basecolour", "albedo", "diffuse", "diff", "color", "colour", "col", "bc", "roughness",
               "rough", "rgh", "gloss", "glossiness", "smoothness", "metallic", "metalness", "metal", "mtl",
               "normal", "normalgl", "normaldx", "nrm", "nor", "norm", "nrml", "displacement", "height", "disp",
               "bump", "ao", "ambientocclusion", "occlusion", "ambient", "opacity", "alpha", "mask",
               "transparency", "opac", "emissive", "emission", "emit", "glow", "specular", "spec", "reflectance",
               "orm", "arm", "rma", "mrao", "gl", "dx", "opengl", "directx", "tex", "texture"}
# channel order of packed maps: (R, G, B)
PACKED_LAYOUT = {"orm": ("ao", "roughness", "metallic"), "arm": ("ao", "roughness", "metallic"),
                 "rma": ("roughness", "metallic", "ao"), "mrao": ("metallic", "roughness", "ao")}


def _tokens(stem: str) -> list[str]:
    stem = re.sub(r"([a-z])([A-Z])", r"\1_\2", stem)
    return [t for t in re.split(r"[^A-Za-z0-9]+", stem.lower()) if t]


def set_key(filename: str) -> str:
    """Material-set key: file name minus role words, resolution and UDIM tokens ('Rock_BaseColor_2k' -> 'rock')."""
    stem = os.path.splitext(os.path.basename(filename))[0]
    # multi-word role names first, so "Base_Color"/"BaseColor" don't leave a stray "base" behind
    stem = re.sub(r"(?i)base[_\-. ]?colou?r|ambient[_\-. ]?occlusion|normal[_\-. ]?(gl|dx)|open[_\-. ]?gl|direct[_\-. ]?x",
                  " ", stem)
    toks = _tokens(stem)
    if len(toks) > 1 and toks[0] == "t":                 # Unreal-style "T_" texture prefix (leading only)
        toks = toks[1:]
    keep = []
    for t in toks:
        if t in _ROLE_WORDS or re.fullmatch(r"\d{1,2}k", t) or re.fullmatch(r"(512|1024|2048|4096|8192|16384)", t) \
                or re.fullmatch(r"1\d{3}", t):
            continue
        keep.append(t)
    return "_".join(keep)


def safe_name(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_") or "material"
    return s if not s[0].isdigit() else "_" + s


@dataclass
class Channel:
    role: str
    file: str                       # path, with <UDIM> in place of the tile number when tiled
    colorspace: str                 # 'srgb_texture' | 'lin_rec709' | 'Raw'
    signature: str                  # 'color3' | 'float' | 'vector3' (the image node's output type)
    source_role: str | None = None  # set when derived (e.g. 'gloss' -> roughness, 'packed' -> channel)
    channel: int | None = None      # 0/1/2 = take R/G/B of a packed image
    invert: bool = False
    resolution: int | None = None


@dataclass
class MaterialSpec:
    name: str
    channels: dict[str, Channel] = field(default_factory=dict)
    normal_convention: str = "gl"   # 'gl' (+Y up) or 'dx' (green flipped)
    notes: list[str] = field(default_factory=list)
    unused: list[str] = field(default_factory=list)
    resolution: int | None = None   # highest resolution among the chosen maps

    def has(self, role: str) -> bool:
        return role in self.channels


def _res(t: dict) -> int:
    return t.get("resolution") or 0


def pick(cands: list[dict], cap: int | None) -> dict:
    """Highest-resolution candidate not above ``cap`` (if given); if all exceed it, the smallest one.
    Ties go to the more lossless format."""
    pool = cands
    if cap:
        within = [t for t in cands if _res(t) <= cap]
        pool = within or [min(cands, key=_res)]
    return sorted(pool, key=lambda t: (-_res(t), LOSSLESS_RANK.get(os.path.splitext(t["file"])[1].lower(), 9)))[0]


def _colorspace(role: str, path: str, notes: list[str]) -> str:
    if role in COLOR_ROLES:
        if os.path.splitext(path)[1].lower() in LINEAR_EXTS:
            n = f"{os.path.basename(path)}: EXR/HDR colour map assumed scene-linear Rec.709"
            if n not in notes:
                notes.append(n)
            return "lin_rec709"
        return "srgb_texture"
    return "Raw"


def _udim_pattern(items: list[dict], chosen: dict) -> str:
    """If the chosen map is one tile of a UDIM set, return a <UDIM> pattern."""
    if not chosen.get("udim"):
        return chosen["file"]
    stem, ext = os.path.splitext(chosen["file"])
    pat = re.sub(r"(?<!\d)" + str(chosen["udim"]) + r"(?!\d)", "<UDIM>", stem) + ext
    return pat


def build_specs(textures: list[dict], asset_name: str, options: dict | None = None) -> list[MaterialSpec]:
    """Group textures into material sets and describe each. Returns [] when there are no usable textures."""
    options = options or {}
    cap = options.get("max_resolution")
    usable = [t for t in textures or [] if isinstance(t, dict) and t.get("file")]
    sets: dict[str, list[dict]] = {}
    for t in usable:
        sets.setdefault(set_key(t["file"]), []).append(t)
    if not sets:
        return []
    specs_all: list[MaterialSpec] = []
    multiple = len(sets) > 1
    for key, items in sets.items():
        name = safe_name(key if (multiple and key) else asset_name)
        spec = MaterialSpec(name=name)
        by_role: dict[str, list[dict]] = {}
        for t in items:
            by_role.setdefault(t.get("role", "unknown"), []).append(t)

        def best(role):
            c = by_role.get(role)
            return pick(c, cap) if c else None

        def add(role, t, **kw):
            path = _udim_pattern(items, t)
            spec.channels[role] = Channel(role, path, _colorspace(role, t["file"], spec.notes),
                                          SIGNATURE[role], resolution=t.get("resolution"), **kw)

        for role in ("base_color", "roughness", "metallic", "normal", "displacement", "opacity", "emissive"):
            t = best(role)
            if t:
                add(role, t)
        # roughness from gloss (inverse), only when roughness itself is absent
        g = best("gloss")
        if g and not spec.has("roughness"):
            add("roughness", g, source_role="gloss", invert=True)
            spec.notes.append("roughness derived by inverting the gloss map")
        elif g:
            spec.unused.append(os.path.basename(g["file"]) + " (gloss ignored: a roughness map exists)")
        # packed maps fill roles that are still missing
        p = best("packed")
        if p:
            toks = set(_tokens(os.path.splitext(os.path.basename(p["file"]))[0]))
            layout = next((PACKED_LAYOUT[k] for k in PACKED_LAYOUT if k in toks), None)
            if layout:
                used = False
                for idx, r in enumerate(layout):
                    if r in ("roughness", "metallic") and not spec.has(r):
                        spec.channels[r] = Channel(r, _udim_pattern(items, p), "Raw", "color3", source_role="packed",
                                                   channel=idx, resolution=p.get("resolution"))
                        used = True
                if used:
                    spec.notes.append(f"{os.path.basename(p['file'])}: packed map split by channel "
                                      f"({'/'.join(layout)} = R/G/B)")
                if "ao" in layout:
                    spec.unused.append(os.path.basename(p["file"]) + " (AO channel not applied)")
            else:
                spec.unused.append(os.path.basename(p["file"]) + " (packed layout not recognised)")
        # normal map convention
        n = best("normal")
        if n:
            toks = set(_tokens(os.path.splitext(os.path.basename(n["file"]))[0]))
            if toks & {"dx", "directx", "normaldx"}:
                spec.normal_convention = "dx"
                spec.notes.append("DirectX-style normal map: green channel flipped for MaterialX (OpenGL)")
        for role, why in (("ao", "ambient occlusion"), ("specular", "specular")):
            for t in by_role.get(role, []):
                spec.unused.append(f"{os.path.basename(t['file'])} ({why} map not applied)")
        for t in by_role.get("unknown", []):
            spec.unused.append(f"{os.path.basename(t['file'])} (role not recognised)")
        res = [c.resolution for c in spec.channels.values() if c.resolution]
        spec.resolution = max(res) if res else None
        specs_all.append(spec)
    # A "set" that ended up with no usable channel (e.g. only an unrecognised file) is not a material, but what
    # it contained must still be reported: fold its notes into the first real material.
    specs = [sp for sp in specs_all if sp.channels]
    if specs:
        for sp in specs_all:
            if not sp.channels:
                specs[0].unused += sp.unused
                specs[0].notes += sp.notes
    # de-duplicate names
    seen: dict[str, int] = {}
    for s in specs:
        seen[s.name] = seen.get(s.name, 0) + 1
        if seen[s.name] > 1:
            s.name = f"{s.name}_{seen[s.name]}"
    return specs
