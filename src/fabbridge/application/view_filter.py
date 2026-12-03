"""Client-side card filters (Show: downloaded / in this scene / free / paid / owned, and Resolution).

Pure functions over ``Card`` so they can be tested without Qt widgets. The model applies the predicate to every card it receives, so
the filter works the same on catalogue pages, the library and search results; the cards themselves are never modified.
"""
from __future__ import annotations

from typing import Callable

SHOW = [("Show: all", ""), ("Downloaded", "downloaded"), ("Not downloaded", "not_downloaded"), ("In this scene", "in_scene"),
        ("Free", "free"), ("Paid", "paid"), ("Owned", "owned")]
RESOLUTIONS = [("Any resolution", ""), ("1K", "1k"), ("2K", "2k"), ("4K", "4k"), ("8K", "8k")]
_RES_ORDER = {"1k": 1, "2k": 2, "4k": 4, "8k": 8}


def _price(card):
    pa = card.provider_asset
    return (pa.extra.get("price") if pa is not None else None)


def is_owned(card) -> bool:
    pa = card.provider_asset
    return bool(card.local_id or (pa is not None and pa.extra.get("owned")))


def is_paid(card) -> bool:
    p = _price(card)
    try:
        return p is not None and float(p) > 0 and not is_owned(card)
    except (TypeError, ValueError):
        return False


def is_free(card) -> bool:
    if card.provider != "fab":
        return True                                   # Poly Haven and local files cost nothing
    p = _price(card)
    try:
        return p is not None and float(p) == 0
    except (TypeError, ValueError):
        return False


def resolutions_of(card) -> set[int]:
    """Resolution tiers (1/2/4/8 K) the asset offers: from the catalogue listing, else what was downloaded."""
    pa = card.provider_asset
    labels = list(pa.resolutions) if pa is not None else []
    labels += list(card.extra.get("resolutions") or [])
    return {_RES_ORDER[str(r).lower()] for r in labels if str(r).lower() in _RES_ORDER}


def make_predicate(show: str = "", resolution: str = "", in_scene: Callable[[Card], bool] | None = None):
    """None when nothing is filtered (the common case stays free)."""
    if not show and not resolution:
        return None
    want_res = _RES_ORDER.get(resolution or "")

    def pred(card) -> bool:
        if show == "downloaded" and card.status not in ("downloaded", "imported"):
            return False
        if show == "not_downloaded" and card.status in ("downloaded", "imported", "downloading"):
            return False
        if show == "in_scene" and not (in_scene and in_scene(card)):
            return False
        if show == "free" and not is_free(card):
            return False
        if show == "paid" and not is_paid(card):
            return False
        if show == "owned" and not is_owned(card):
            return False
        if want_res is not None:
            have = resolutions_of(card)
            if have and want_res not in have:        # unknown resolutions are kept: filtering must not hide what we cannot tell
                return False
        return True
    return pred
