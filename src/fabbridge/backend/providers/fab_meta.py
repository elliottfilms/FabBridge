"""What FabBridge can say about a Fab listing from the metadata Fab actually returns.

* Publisher identity: Fab's ``user.sellerId`` is stable and also a server-side search filter (``sellers=<id>``).
  Quixel's listings come from the sellers below (observed live; names alone are not trusted when an id is known).
* Houdini relevance: derived ONLY from the listing's asset-format codes. Unreal-only listings are not geometry Houdini
  can use; anything we cannot classify is reported as unknown, never assumed compatible.
"""
from __future__ import annotations

QUIXEL_SELLER_IDS = {"o-cbf5bbfdb340d6a839b5520cb31328": "Quixel Megascans",        # sellerIds seen on Quixel listings (verified live)
                     "o-ka9q9jay7xxv6ats7x2j89t7gskfk9": "Quixel Megaplants"}
QUIXEL_NAMES = {"quixel megascans", "quixel megaplants", "quixel"}

HOUDINI_GEOMETRY = {"fbx", "usd", "obj", "alembic", "abc", "gltf", "glb"}
TEXTURE_CODES = {"texture-set", "textures"}
ENGINE_ONLY = {"unreal-engine", "unity", "uefn-source", "blender"}
NEUTRAL = {"additional-files", "converted-files", "z-brush", "zbrush", "source"}      # present beside real formats
FILTER_FORMAT_CODES = {"fbx": "fbx", "usd": "usd", "gltf": "gltf", "obj": "obj", "abc": "alembic"}


def is_quixel(listing_or_asset) -> bool:
    sid = getattr(listing_or_asset, "seller_id", "") or (getattr(listing_or_asset, "extra", {}) or {}).get("seller_id", "")
    name = (getattr(listing_or_asset, "seller", None) or getattr(listing_or_asset, "author", "") or "").strip().lower()
    return sid in QUIXEL_SELLER_IDS or name in QUIXEL_NAMES


def houdini_relevance(format_codes: list[str], listing_type: str = "") -> tuple[str, str]:
    """('houdini' | 'textures' | 'incompatible' | 'unknown', reason)."""
    codes = {c.lower() for c in format_codes}
    geo = sorted(codes & HOUDINI_GEOMETRY)
    if geo:
        return "houdini", "offers " + ", ".join(c.upper() for c in geo)
    if codes & TEXTURE_CODES or (listing_type in ("material", "decal") and "gltf" in codes):
        return "textures", "texture set (builds a MaterialX material)"
    if codes and codes <= (ENGINE_ONLY | NEUTRAL):
        eng = sorted(codes & ENGINE_ONLY)
        return "incompatible", ("only " + ", ".join(eng) + " formats: not geometry Houdini can import") if eng else "no importable geometry format"
    return "unknown", "the listing does not say which formats it contains" if not codes else "formats not recognised: " + ", ".join(sorted(codes))


# ---- choosing what to download from a Fab listing (labels as shown on Fab's own page) ----------------------------------
LABEL_TO_FORMAT = {"fbx": "fbx", "obj": "obj", "usd": "usd", "usdz": "usdz", "usdc": "usdc", "usda": "usda", "gltf": "gltf",
                   "glb": "glb", "alembic": "abc", "abc": "abc", "blender": "blend", "blend": "blend",
                   "unreal engine": "uasset", "unreal": "uasset", "unity": "unitypackage", "zbrush": "ztl", "z-brush": "ztl",
                   "uefn": "uasset", "uefn reference": "uasset", "unreal engine reference": "uasset"}
_NEUTRAL_LABELS = ("additional files", "converted files", "source", "documentation")


def choose_fab_download(labels: list[str], listing_type: str = ""):
    """Decide which format to ask Fab for, from the format names on the listing page. Returns
    (label to select, FormatChoice). Geometry listings use the Houdini format ranking (USD > FBX > Alembic > OBJ > USDZ >
    glTF), never a Blender / Unreal / ZBrush entry; texture-only listings (materials, decals) take the texture set."""
    from .formats import FormatChoice, choose_format
    clean = [l.strip() for l in labels if l and l.strip()]
    if listing_type in ("material", "decal", "texture"):
        for l in clean:
            if "texture" in l.lower():
                return l, FormatChoice("textures", "a texture set builds a MaterialX material", ["textures"])
    by_fmt: dict[str, str] = {}
    unknown = []
    for l in clean:
        key = l.lower()
        f = LABEL_TO_FORMAT.get(key)
        if f:
            by_fmt.setdefault(f, l)
        elif key not in _NEUTRAL_LABELS:
            unknown.append(l)
    choice = choose_format(list(by_fmt))
    if listing_type in ("material", "decal", "texture") and not choice.ok:
        return None, choice
    if not choice.ok:
        why = choice.reason + (f" Other entries on the page: {', '.join(unknown)}." if unknown else "")
        return None, FormatChoice(None, why, [], choice.excluded)
    return by_fmt[choice.format], choice


# ---- the options Fab's download panel offers (format x quality), as read by the browser extension ----------------------------
# Houdini 21 preference for Fab downloads: FBX first, then USD, Alembic, glTF/GLB, OBJ. Texture sets are usable for materials.
OPTION_RANK = {"FBX": 0, "USD": 1, "USDC": 1, "USDA": 1, "USDZ": 1, "Alembic": 2, "GLB": 3, "GLTF": 3, "OBJ": 4, "Texture Set": 5}
OPTION_UNSUITABLE = {
    "ZBrush": "ZBrush archives are not for normal Houdini imports",
    "Unreal Engine": "Unreal Engine files cannot be imported into Houdini",
    "Unity": "Unity packages cannot be imported into Houdini",
    "Blender": "a .blend file cannot be imported into Houdini",
    "Additional Files": "documentation / extra files, not geometry",
    "Converted Files": "ambiguous converted archive",
    "Source": "source files are not for normal Houdini imports",
    "Unknown": "the format of this option could not be identified",
}


def annotate_options(options: list[dict]) -> list[dict]:
    """Add rank / usable / reason to each option from the extension. Never drops anything: the UI shows unusable ones greyed out."""
    out = []
    for o in options:
        o = dict(o)
        fmt = str(o.get("format") or "Unknown")
        rank = OPTION_RANK.get(fmt)
        o["format"] = fmt
        o["rank"] = None if rank is None else rank + (0.5 if o.get("unreal") else 0)       # an Unreal-flavoured file ranks below a plain one
        o["available"] = o.get("availability", "available") == "available"
        o["usable"] = rank is not None and o["available"]
        o["reason"] = ("" if o["usable"] else OPTION_UNSUITABLE.get(fmt, f"{fmt} is not a Houdini format") if rank is None
                       else "Fab shows this option as " + str(o.get("availability")))
        out.append(o)
    return out


def formats_of(options: list[dict]) -> list[str]:
    """Distinct formats in the order Fab shows them, usable ones first by Houdini preference."""
    seen: list[str] = []
    for o in options:
        if o["format"] not in seen:
            seen.append(o["format"])
    return sorted(seen, key=lambda f: (OPTION_RANK.get(f, 99), seen.index(f)))


def default_format(options: list[dict]) -> str | None:
    usable = [o for o in options if o["usable"]]
    return min(usable, key=lambda o: (o["rank"], options.index(o)))["format"] if usable else None


def default_option(options: list[dict], fmt: str | None = None) -> dict | None:
    """The preselected row for a format: "High quality" when offered (the raw original is usually huge), else the first
    converted one, else the first. It is only a preselection: the user confirms with the Download button."""
    fmt = fmt or default_format(options)
    rows = sorted((o for o in options if o["format"] == fmt and o["usable"]), key=lambda o: bool(o.get("unreal")))
    if not rows:
        return None
    for key in ("high", "medium"):
        for o in rows:
            if key in str(o.get("quality", "")).lower():
                return o
    return next((o for o in rows if not o.get("original")), rows[0])


def describe(o: dict) -> str:
    return " · ".join(x for x in (o.get("format"), o.get("quality"), o.get("size"), o.get("filename")) if x)
