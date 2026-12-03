"""Colour-space names from the active OCIO config instead of hard-coded strings.

The importer reasons in three logical spaces: ``srgb_texture`` (base colour, emissive, translucency), ``Raw`` (roughness, normal, AO,
displacement, opacity, metalness: data, never transformed) and ``lin_rec709`` (linear EXR/HDR colour maps). Every OCIO config
names them differently ("sRGB - Texture" in the studio config, "Utility - sRGB - Texture" in ACES 1.x, "srgb_texture" in
Houdini's own), so each logical space is resolved to the first candidate the config really has, case-insensitively and
including aliases. A mapping table in the preferences (``colorspace_map``) overrides the candidates. If the config has none of the
candidates the logical name is used and a note says so. Pure Python (the config is read as text), so it runs outside Houdini.
"""
from __future__ import annotations

import logging
import os
import re

log = logging.getLogger("fabbridge_houdini")

CANDIDATES = {
    "srgb_texture": ["srgb_texture", "sRGB - Texture", "Utility - sRGB - Texture", "sRGB Texture", "srgb_tx", "Input - Generic - sRGB - Texture",
                     "sRGB", "sRGB - Display"],
    "Raw": ["Raw", "raw", "Utility - Raw", "data", "Data", "Non-Color", "Generic Data"],
    "lin_rec709": ["lin_rec709", "Linear Rec.709 (sRGB)", "Utility - Linear - Rec.709", "Linear Rec.709", "lin_srgb", "Linear sRGB",
                   "Utility - Linear - sRGB"],
}
_NAME = re.compile(r"^\s*(?:-\s*!<ColorSpace>\s*)?name:\s*(.+?)\s*$")
_ALIASES = re.compile(r"^\s*aliases:\s*\[(.*)\]\s*$")


def config_path() -> str:
    return os.environ.get("OCIO", "").strip()


def parse_colorspaces(text: str) -> set[str]:
    """Colour-space names and aliases declared in an OCIO config (v1 and v2), as lower-cased strings."""
    names: set[str] = set()
    in_spaces = False
    for line in text.splitlines():
        if re.match(r"^colorspaces:\s*$", line):
            in_spaces = True
            continue
        if in_spaces and re.match(r"^[A-Za-z_]+:\s*", line) and not line.startswith((" ", "-")):
            in_spaces = False                              # next top-level section (displays:, looks:, ...)
        if not in_spaces and "!<ColorSpace>" not in line:
            continue
        m = _NAME.match(line)
        if m and (in_spaces or "!<ColorSpace>" in line):
            names.add(m.group(1).strip("\"'").lower())
        a = _ALIASES.match(line)
        if a:
            names.update(x.strip().strip("\"'").lower() for x in a.group(1).split(",") if x.strip())
    # v2 configs list names under "- !<ColorSpace>" blocks; pick up the 'name:' line after each header
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "!<ColorSpace>" in line:
            for nxt in lines[i + 1:i + 4]:
                m = re.match(r"^\s*name:\s*(.+?)\s*$", nxt)
                if m:
                    names.add(m.group(1).strip("\"'").lower())
                    break
    return names


_cache: dict[str, tuple[float, set[str]]] = {}


def available(path: str | None = None) -> set[str]:
    """Names in the active config (``$OCIO``), empty when there is no readable config."""
    path = path or config_path()
    if not path or not os.path.isfile(path):
        return set()
    mt = os.path.getmtime(path)
    hit = _cache.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            names = parse_colorspaces(f.read())
    except OSError:
        names = set()
    _cache[path] = (mt, names)
    return names


def resolve(logical: str, options: dict | None = None, names: set[str] | None = None) -> tuple[str, str]:
    """(colour-space name to write on the image node, note). ``note`` is '' unless something needs saying."""
    override = ((options or {}).get("colorspace_map") or {}).get(logical)
    if override:
        return str(override), ""
    names = available() if names is None else names
    if not names:
        return logical, ""                                 # no config to ask: Houdini's built-in names (the pre-OCIO behaviour)
    for c in CANDIDATES.get(logical, [logical]):
        if c.lower() in names:
            return c, ""
    return logical, f"no colour space for '{logical}' found in the OCIO config; used '{logical}' (set a mapping in Settings)"


def warning(options: dict | None = None) -> str:
    """One-line warning for the import message when no OCIO config is in effect."""
    if config_path() and os.path.isfile(config_path()):
        return ""
    return ("$OCIO is not set (or not a file): texture colour spaces use Houdini's built-in names; set $OCIO to your ACES config so "
            "they match your pipeline")
