"""Fab provider: the unofficial PUBLIC listing endpoints behind the common provider interface.

Honest scope (documentation/archive/assessment-and-plan.md): search, metadata and previews work without login; there is no
verified, supported way to download from Fab programmatically, so ``can_download`` is False and acquisition is a
hand-off (open the listing, the user gets the files through Fab's own UI, FabBridge detects and links them).
"""
from __future__ import annotations

from ..fab_connector.client import FabClient, FabError
from ..fab_connector.listing import FabListing
from .fab_meta import QUIXEL_NAMES, QUIXEL_SELLER_IDS, houdini_relevance
from .base import AssetProvider, ProviderAsset, ProviderError, SearchResult

TYPE_MAP = {"3d-model": "model", "model": "model", "material": "surface", "texture": "surface", "decal": "decal",
            "hdri": "hdri", "environment": "environment", "vegetation": "plant", "plant": "plant"}


def asset_from_listing(l: FabListing) -> ProviderAsset:
    relevance, why = houdini_relevance(l.format_codes, l.listing_type)
    return ProviderAsset(
        provider="fab", provider_id=l.uid, name=l.title or l.uid, asset_type=TYPE_MAP.get(l.listing_type, "other"),
        description=l.description, category=l.category, tags=list(l.tags), author=l.seller,
        preview_url=l.preview_url(320), large_preview_url=l.preview_url(960),
        formats=l.format_names, license=", ".join(l.licenses), source_url=l.url,
        extra={"listing_type": l.listing_type, "rating": l.rating, "rating_count": l.rating_count,
               "published_at": l.published_at, "seller_url": l.seller_url, "detailed": l.detailed,
               "seller_id": l.seller_id, "price": l.price, "discounted": l.is_discounted, "format_codes": l.format_codes, "houdini": relevance, "houdini_why": why,
               "quixel": l.seller_id in QUIXEL_SELLER_IDS or l.seller.strip().lower() in QUIXEL_NAMES})


class FabProvider(AssetProvider):
    id = "fab"
    name = "Fab"
    attribution = ""
    can_download = False
    asset_types = ("model", "surface", "hdri", "decal", "plant", "environment", "other")

    def __init__(self, client: FabClient | None = None):
        self.client = client or FabClient()
        self._cursors: dict = {}

    supports_filters = True
    SORTS = {"newest": "-publishedAt", "name": "title", "popular": "-relevance"}

    def search(self, query="", asset_type=None, category=None, sort="popular", limit=24, offset=0, filters=None) -> SearchResult:
        """One page. ``filters`` = Fab server-side filters (sellers / listing_types / asset_formats). Paging follows Fab's own
        cursors, remembered per query, so scrolling deep costs one request per page (not a re-fetch from the start)."""
        if not query.strip():
            query = category or ""
        f = dict(filters or {})
        if sort in self.SORTS and sort != "popular" and "sort_by" not in f:
            f["sort_by"] = self.SORTS[sort]
        key = repr((query, tuple(sorted(f.items())), limit))
        cursors = self._cursors.setdefault(key, {0: None})
        try:
            cursor = cursors.get(offset)
            if offset and cursor is None:                        # never seen this offset (e.g. restart): walk forward
                pos, cur = 0, None
                while pos < offset:
                    page, cur = self.client.search(query, cursor=cur, count=min(48, limit), filters=f)
                    pos += len(page)
                    cursors[pos] = cur
                    if not cur or not page:
                        break
                cursor = cursors.get(offset)
            page, nxt = self.client.search(query, cursor=cursor, count=min(48, limit), filters=f)
            cursors[offset + len(page)] = nxt
        except FabError as exc:
            raise ProviderError(str(exc)) from exc
        assets = [asset_from_listing(l) for l in page]
        if asset_type:
            assets = [a for a in assets if a.asset_type == asset_type]
        # Fab's search reports no total: say "at least this many" instead of inventing a count
        return SearchResult(assets, offset + len(page) + (limit if nxt else 0), note="Fab's public search; ordered by Fab.")

    def fetch_image(self, url: str) -> bytes:
        try:
            return self.client.image(url)
        except FabError as exc:
            raise ProviderError(str(exc)) from exc

    def details(self, provider_id: str) -> ProviderAsset:
        try:
            return asset_from_listing(self.client.listing(provider_id))
        except FabError as exc:
            raise ProviderError(str(exc)) from exc
