"""Provider abstraction: one interface, many asset sources (Poly Haven, Fab, future ones).

The UI and the library only ever see ``ProviderAsset`` and the ``AssetProvider`` interface, never a provider's
internal API. Provider-specific data that does not fit the common model is kept verbatim in ``meta`` (nothing
is discarded and nothing is invented: unknown fields are ``None``/empty).
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field

# Normalised asset types. Providers map their own vocabulary onto these.
TYPES = ("model", "surface", "hdri", "decal", "plant", "environment", "other")


class ProviderError(Exception):
    """A provider call failed. The message is written for the user."""


@dataclass
class DownloadItem:
    url: str
    rel_path: str                 # where it goes under the asset's download folder (forward slashes)
    size: int | None = None
    md5: str | None = None


@dataclass
class DownloadPlan:
    """Everything needed to fetch one choice (e.g. 'concrete_floor_01 at 2K') and where it belongs."""
    provider: str
    provider_id: str
    label: str
    asset_type: str
    items: list[DownloadItem]
    variant: str = ""             # e.g. "2K", "fbx_2K": becomes a sub-folder under source/
    notes: list[str] = field(default_factory=list)
    allowed_hosts: tuple = ()     # when set, the downloader refuses any URL (even from a cached listing) outside these

    @property
    def total_size(self) -> int:
        return sum(i.size or 0 for i in self.items)


@dataclass
class ProviderAsset:
    provider: str
    provider_id: str
    name: str
    asset_type: str = "other"
    description: str = ""
    category: str = ""
    tags: list[str] = field(default_factory=list)
    author: str = ""
    preview_url: str | None = None          # small thumbnail
    large_preview_url: str | None = None    # bigger image when the provider has one
    formats: list[str] = field(default_factory=list)
    resolutions: list[str] = field(default_factory=list)
    license: str = ""
    source_url: str = ""
    date_published: int | None = None       # epoch seconds
    downloads: int | None = None            # popularity, when the provider reports it
    dimensions: tuple | None = None         # mm, when reported
    polycount: int | None = None
    extra: dict = field(default_factory=dict)   # provider-specific attributes, preserved as received

    @property
    def uid(self) -> str:
        """Provider-prefixed id: assets from different sources can never collide."""
        return f"{self.provider}:{self.provider_id}"

    def to_meta(self) -> dict:
        """JSON-safe record stored in asset.json."""
        return {"provider": self.provider, "provider_id": self.provider_id, "name": self.name,
                "asset_type": self.asset_type, "description": self.description, "category": self.category,
                "tags": self.tags, "author": self.author, "formats": self.formats, "resolutions": self.resolutions,
                "license": self.license, "source_url": self.source_url, "date_published": self.date_published,
                "dimensions": list(self.dimensions) if self.dimensions else None, "polycount": self.polycount,
                "extra": self.extra}


@dataclass
class SearchResult:
    assets: list[ProviderAsset]
    total: int
    stale: bool = False                     # True when served from an out-of-date cache because the network failed
    note: str = ""


class AssetProvider(abc.ABC):
    id: str = ""
    name: str = ""
    attribution: str = ""                   # text the UI must show when displaying this provider's content
    can_download: bool = False              # False = hand-off provider (e.g. Fab): the user acquires files themselves
    asset_types: tuple[str, ...] = ()

    @abc.abstractmethod
    def search(self, query: str = "", asset_type: str | None = None, category: str | None = None,
               sort: str = "popular", limit: int = 60, offset: int = 0) -> SearchResult: ...

    @abc.abstractmethod
    def details(self, provider_id: str) -> ProviderAsset: ...

    def categories(self, asset_type: str | None = None) -> dict[str, int]:
        return {}

    def fetch_image(self, url: str) -> bytes:
        """Download a preview image through the provider's own (host-restricted) client."""
        raise ProviderError(f"{self.name} cannot fetch images")

    def plan_download(self, provider_id: str, **choice) -> DownloadPlan:
        raise ProviderError(f"{self.name} does not support direct downloads; get the asset on the provider's site "
                            "and FabBridge will pick up the files.")

    def available_variants(self, provider_id: str) -> list[dict]:
        """Download choices the user can pick from, e.g. [{'resolution': '2k', 'formats': ['jpg'], 'size': 123}]."""
        return []

    def license_info(self, asset: ProviderAsset) -> str:
        return asset.license
