"""The set of providers the application knows about. Adding a source = implement AssetProvider and register it."""
from __future__ import annotations

from pathlib import Path

from .base import AssetProvider, ProviderError
from .fab import FabProvider
from .polyhaven import PolyHavenProvider


class ProviderRegistry:
    def __init__(self):
        self._providers: dict[str, AssetProvider] = {}

    def register(self, provider: AssetProvider) -> None:
        self._providers[provider.id] = provider

    def get(self, provider_id: str) -> AssetProvider:
        try:
            return self._providers[provider_id]
        except KeyError:
            raise ProviderError(f"Unknown provider {provider_id!r}") from None

    def all(self) -> list[AssetProvider]:
        return list(self._providers.values())

    def ids(self) -> list[str]:
        return list(self._providers)

    @classmethod
    def default(cls, cache_dir: str | Path, fab_client=None, polyhaven_client=None) -> "ProviderRegistry":
        r = cls()
        r.register(PolyHavenProvider(cache_dir, polyhaven_client))
        r.register(FabProvider(fab_client))
        return r
