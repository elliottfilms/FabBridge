"""Builds browser cards from catalogue results and library rows (pure functions, no Qt widgets)."""
from __future__ import annotations

import re
from pathlib import Path

from ..backend.providers.base import ProviderAsset
from .browser import pick_preview
from . import states
from .cards import Card

CATEGORY_TYPES = {"model": "model", "surface": "surface", "texture": "surface", "hdri": "hdri", "plant": "plant",
                  "decal": "decal", "environment": "environment"}
RES_RE = re.compile(r"(\d{1,2})k", re.I)


def short_category(c: str) -> str:
    """Poly Haven HDRI categories are long paths ('Fields & Countryside/Grassland/…'): show the leading one."""
    c = (c or "").strip()
    return c.split("/")[0].strip() if "/" in c else c


def key_of_asset(a: dict) -> str:
    if a.get("provider") and a.get("provider_id"):
        return f"{a['provider']}:{a['provider_id']}"
    return f"local:{a['uid']}"


def card_from_provider(pa: ProviderAsset, downloaded: dict | None = None, favourites: set[str] = frozenset(),
                       downloading: bool = False) -> Card:
    status = "downloading" if downloading else (states.from_asset(downloaded) if downloaded else "available")
    return Card(pa.uid, pa.name, pa.provider, pa.asset_type, short_category(pa.category), status, pa.uid in favourites,
                pa.preview_url, downloaded["id"] if downloaded else None, pa, (downloaded or {}).get("size_bytes") or 0)


def card_from_asset(a: dict, favourites: set[str] = frozenset()) -> Card:
    key = key_of_asset(a)
    pm = (a.get("meta") or {}).get("provider_meta") or {}
    status = states.from_asset(a)
    prev = pick_preview(a)
    provider = a.get("provider") or ("fab" if a.get("fab_listing") else "local")
    return Card(key, a["name"], provider, a.get("asset_type") or "other", short_category(pm.get("category")), status, key in favourites,
                str(prev) if prev else None, a["id"], None, a.get("size_bytes") or 0)


def downloaded_resolutions(a: dict) -> set[int]:
    """Resolutions (in K) of the variants on disk, from the ``source/<variant>`` folder names."""
    root = Path(a.get("local_path") or "") / "source"
    out = set()
    if root.is_dir():
        for d in root.iterdir():
            m = RES_RE.search(d.name)
            if d.is_dir() and m:
                out.add(int(m.group(1)))
    return out


def update_available(a: dict) -> str | None:
    """A higher resolution than any downloaded one is offered by the provider: a real, local comparison between
    the resolutions recorded at download time and the variant folders on disk. Returns a readable note or None."""
    pm = (a.get("meta") or {}).get("provider_meta") or {}
    offered = {int(m.group(1)) for r in pm.get("resolutions") or [] if (m := RES_RE.fullmatch(str(r).strip()))}
    have = downloaded_resolutions(a)
    if offered and have and max(offered) > max(have):
        return f"{max(offered)}K available (you have {max(have)}K)"
    return None
