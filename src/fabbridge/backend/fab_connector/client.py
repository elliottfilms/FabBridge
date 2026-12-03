"""HTTP client for Fab's *public*, unofficial listing endpoints.

Risks (also in documentation/archive/phase1-feasibility.md): these endpoints are not an
Epic-supported API, may change or be rate-limited or blocked at any time, and
carry no stability promise. Hence: conservative request rate, strict host
allow-lists, size caps, and clear errors instead of silent failure. No login, no
cookies, no personal data are sent; only a generic User-Agent.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlparse

from .listing import FabListing, parse_listing, parse_search

log = logging.getLogger(__name__)

API_HOST = "www.fab.com"
MEDIA_HOSTS = {"media.fab.com", "cdn1.epicgames.com", "cdn2.epicgames.com", "cdn.fab.com"}
MAX_JSON = 8 << 20
MAX_IMAGE = 12 << 20
USER_AGENT = "FabBridge/0.1 (desktop asset manager)"


class FabError(Exception):
    """A lookup failed. The message is written for the user."""


SEARCH_FILTERS = ("sellers", "listing_types", "asset_formats", "sort_by")


class FabClient:
    def __init__(self, opener=None, min_interval: float = 0.4, timeout: float = 20.0):
        self._open = opener or urllib.request.urlopen
        self.min_interval = min_interval
        self.timeout = timeout
        self._last = 0.0
        self._lock = threading.Lock()

    # -- transport ------------------------------------------------------
    def _get(self, url: str, hosts: set[str], limit: int, accept: str, paced: bool = True) -> bytes:
        u = urlparse(url)
        if u.scheme != "https" or (u.hostname or "").lower() not in hosts:
            raise FabError(f"Refusing to contact {u.hostname or url!r}: not an allowed Fab host")
        if paced:                      # pacing protects the listing API; thumbnails come from a CDN and must load in parallel
            with self._lock:
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        try:
            with self._open(req, timeout=self.timeout) as resp:
                data = resp.read(limit + 1)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise FabError("Fab has no listing at that address (404).") from e
            if e.code in (403, 429):
                raise FabError(f"Fab refused the request (HTTP {e.code}). It may be rate-limiting or blocking "
                               "automated lookups; wait a bit and try again.") from e
            raise FabError(f"Fab returned HTTP {e.code}.") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise FabError(f"Could not reach Fab ({getattr(e, 'reason', e)}). Check your connection.") from e
        if len(data) > limit:
            raise FabError("Fab's response was larger than expected; ignored.")
        return data

    def _json(self, url: str) -> dict:
        raw = self._get(url, {API_HOST}, MAX_JSON, "application/json")
        try:
            d = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise FabError("Fab returned something that is not JSON (the endpoint may have changed).") from e
        if not isinstance(d, dict):
            raise FabError("Fab returned an unexpected response shape (the endpoint may have changed).")
        return d

    # -- operations -----------------------------------------------------
    def listing(self, uid: str) -> FabListing:
        d = self._json(f"https://{API_HOST}/i/listings/{uid}")
        item = parse_listing(d)
        if item is None:
            raise FabError("The listing response was not in the expected format (the endpoint may have changed).")
        return item

    def search(self, query: str, cursor: str | None = None, count: int = 24,
               filters: dict | None = None) -> tuple[list[FabListing], str | None]:
        """``filters`` are Fab's own server-side search parameters, verified live: ``sellers`` (a sellerId),
        ``listing_types`` (3d-model, material, ...), ``asset_formats`` (fbx, usd, gltf, blender, ...) and ``sort_by``
        (-publishedAt, title, -relevance). Unknown keys are dropped, never forwarded."""
        params = {"q": query, "count": max(1, min(count, 48))}
        params.update({k: v for k, v in (filters or {}).items() if k in SEARCH_FILTERS and v})
        if cursor:
            params["cursor"] = cursor
        return parse_search(self._json(f"https://{API_HOST}/i/listings/search?{urlencode(params)}"))

    def image(self, url: str) -> bytes:
        return self._get(url, MEDIA_HOSTS, MAX_IMAGE, "image/*", paced=False)
