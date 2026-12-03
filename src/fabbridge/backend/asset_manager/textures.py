"""Texture role identification from file names.

Pure functions, no I/O. Roles describe *what a map means*; colour space is
derived from the role (colour data vs. non-colour data) and never guessed from
pixel content. Packed maps (ORM/ARM) are reported as packed so the importer can
split channels instead of treating them as a single role.
"""
from __future__ import annotations

import re

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr", ".tga", ".bmp", ".webp", ".rat", ".hdr"}

# role -> tokens (lowercase, matched against whole tokens of the file stem)
ROLE_TOKENS: dict[str, set[str]] = {
    "base_color": {"basecolor", "albedo", "diffuse", "diff", "color", "colour", "col", "bc", "basecolour"},
    "roughness": {"roughness", "rough", "rgh"},
    "gloss": {"gloss", "glossiness", "smoothness"},                   # inverse of roughness
    "metallic": {"metallic", "metalness", "metal", "mtl"},
    "normal": {"normal", "normalgl", "normaldx", "nrm", "nor", "norm", "nrml"},
    "displacement": {"displacement", "height", "disp", "bump"},
    "ao": {"ao", "ambientocclusion", "occlusion", "ambient"},
    "opacity": {"opacity", "alpha", "mask", "transparency", "opac"},
    "emissive": {"emissive", "emission", "emit", "glow"},
    "specular": {"specular", "spec", "reflectance"},
}
PACKED_TOKENS = {"orm", "arm", "rma", "mrao", "occlusionroughnessmetallic"}

# Roles holding colour (authored in sRGB). Everything else is non-colour data and
# must be read as raw / linear with no colour transform applied.
COLOR_ROLES = {"base_color", "emissive"}

# Resolve conflicts when a name matches several roles ("normal_height" etc. is rare;
# prefer the more specific role).
PRIORITY = ["normal", "base_color", "roughness", "gloss", "metallic", "displacement", "ao", "opacity", "emissive",
            "specular"]


def tokenize(stem: str) -> list[str]:
    stem = re.sub(r"([a-z])([A-Z])", r"\1_\2", stem)  # camelCase -> camel_Case
    return [t for t in re.split(r"[^A-Za-z0-9]+", stem.lower()) if t]


def classify_texture(filename: str) -> dict | None:
    """Return {'role', 'colorspace', 'packed', 'udim', 'resolution'} or None if not an image."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, ext = name.rpartition(".")
    if not dot or ("." + ext.lower()) not in IMAGE_EXTS:
        return None
    tokens = tokenize(stem)
    tokset = set(tokens)
    udim = None
    m = re.search(r"(?<!\d)(1\d{3})(?!\d)", stem)
    if m and 1001 <= int(m.group(1)) <= 1999:
        udim = int(m.group(1))
    res = None
    for t in tokens:
        mm = re.fullmatch(r"(\d)k", t)
        if mm:
            res = int(mm.group(1)) * 1024
        elif re.fullmatch(r"(512|1024|2048|4096|8192|16384)", t):
            res = int(t)
    packed = bool(tokset & PACKED_TOKENS)
    role = None
    if packed:
        role = "packed"
    else:
        for r in PRIORITY:
            if tokset & ROLE_TOKENS[r]:
                role = r
                break
    return {
        "role": role or "unknown",
        "colorspace": "sRGB" if role in COLOR_ROLES else "raw",
        "packed": packed,
        "udim": udim,
        "resolution": res,
        "file": name,
    }


def build_texture_set(filenames: list[str]) -> dict[str, list[str]]:
    """Group image files by role. Roles absent from the asset are simply absent."""
    out: dict[str, list[str]] = {}
    for f in filenames:
        info = classify_texture(f)
        if info:
            out.setdefault(info["role"], []).append(f)
    return out
