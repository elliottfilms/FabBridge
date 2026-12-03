"""Choosing a real preview image for a library asset."""
from __future__ import annotations

from pathlib import Path


def pick_preview(asset: dict) -> Path | None:
    """Pick a real image from the asset. Never fabricates one: returns None if there is none."""
    local = asset.get("local_path")
    if not local:
        return None
    for name in ("fab_preview.jpg", "provider_preview.jpg"):    # the listing's / provider's own picture, if present
        official = Path(local) / "converted" / name
        if official.exists():
            return official
    textures = (asset.get("meta") or {}).get("inventory", {}).get("textures", [])
    ordered = sorted(textures, key=lambda t: 0 if t.get("role") == "base_color" else 1)
    for t in ordered:
        p = Path(local) / "source" / t["file"]
        if p.exists():
            return p
    return None
