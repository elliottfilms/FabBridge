"""Poly Haven provider, built on the official public API (https://api.polyhaven.com).

Verified against the live API and its OpenAPI spec while writing this (see documentation/archive/assessment-and-plan.md):
keyless v1 endpoints ``/assets?type=``, ``/info/{id}``, ``/files/{id}``, ``/categories/{type}``; file trees are
``map -> resolution -> format -> {url, md5, size}`` (HDRIs: ``hdri -> resolution -> hdr|exr``); models/textures also
carry ``blend/gltf/fbx/usd/mtlx`` containers with an ``include`` map of dependent files.

Rules honoured: a unique User-Agent on every request, no website scraping, catalogue cached on disk (the API
may change without notice, so parsing is tolerant and a stale cache is used if the network fails), a visible
attribution string, and downloads restricted to Poly Haven's own hosts. Assets are CC0.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode, urlparse

from .formats import choose_format, compatibility
from .base import (AssetProvider, DownloadItem, DownloadPlan, ProviderAsset, ProviderError, SearchResult)

log = logging.getLogger(__name__)

API = "https://api.polyhaven.com"
USER_AGENT = "FabBridge/0.1 (desktop asset browser for Houdini)"
ALLOWED_HOSTS = ("api.polyhaven.com", "cdn.polyhaven.com", "dl.polyhaven.org")
ATTRIBUTION = "Powered by Poly Haven (polyhaven.com). Assets are CC0."
TTL = 12 * 3600
TYPE_FROM_API = {"hdris": "hdri", "textures": "surface", "models": "model"}
API_FROM_TYPE = {v: k for k, v in TYPE_FROM_API.items()}
TYPE_FROM_INT = {0: "hdri", 1: "surface", 2: "model"}
CONTAINERS = {"blend", "gltf", "fbx", "usd", "mtlx"}

# map key (as the API names it) -> preferred file formats. Colour maps default to jpg (small, as published);
# data maps prefer lossless. ``high_quality`` flips data maps to exr first.
_COLOUR = ("jpg", "png", "exr")
_DATA = ("png", "exr", "jpg")
_DATA_HQ = ("exr", "png", "jpg")
DEFAULT_MAPS = ("Diffuse", "Rough", "nor_gl", "nor_dx", "Displacement", "AO", "arm")
COLOUR_MAPS = {"Diffuse"}
MODEL_FORMAT_ORDER = ("usd", "fbx", "gltf", "blend")      # listing order only; the download default comes from formats.choose_format


class PolyHavenClient:
    def __init__(self, opener=None, timeout: float = 25.0, min_interval: float = 0.15):
        self._open = opener or urllib.request.urlopen
        self.timeout, self.min_interval = timeout, min_interval
        self._last = 0.0
        self._lock = threading.Lock()

    def get_bytes(self, url: str, accept: str = "application/json") -> bytes:
        u = urlparse(url)
        if u.scheme != "https" or (u.hostname or "").lower() not in ALLOWED_HOSTS:
            raise ProviderError(f"Refusing to contact {u.hostname or url!r}: not a Poly Haven host")
        for attempt in (1, 2):
            with self._lock:
                wait = self.min_interval - (time.monotonic() - self._last)
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
            try:
                with self._open(req, timeout=self.timeout) as resp:
                    return resp.read(64 << 20)
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 1:                      # rate limited: honour Retry-After once
                    try:
                        delay = min(float(e.headers.get("Retry-After", "2")), 10.0)
                    except (TypeError, ValueError):
                        delay = 2.0
                    time.sleep(delay)
                    continue
                if e.code == 404:
                    raise ProviderError("Poly Haven has no such asset (404).") from e
                if e.code == 429:
                    raise ProviderError("Poly Haven is rate-limiting requests; try again in a minute.") from e
                raise ProviderError(f"Poly Haven returned HTTP {e.code}.") from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise ProviderError(f"Could not reach Poly Haven ({getattr(e, 'reason', e)}).") from e
        raise ProviderError("Poly Haven request failed.")

    def get_json(self, path: str, **params):
        url = f"{API}{path}" + (f"?{urlencode(params)}" if params else "")
        raw = self.get_bytes(url)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ProviderError("Poly Haven returned something that is not JSON (the API may have changed).") from e


def _asset_from_api(pid: str, d: dict, type_hint: str | None = None) -> ProviderAsset:
    """Tolerant mapping of one /assets or /info entry. Missing fields stay empty; extras are preserved."""
    d = d if isinstance(d, dict) else {}
    atype = TYPE_FROM_INT.get(d.get("type")) or type_hint or "other"
    authors = d.get("authors") if isinstance(d.get("authors"), dict) else {}
    dims = d.get("dimensions")
    cat = d.get("category") or ""
    if not cat and isinstance(d.get("categories"), list) and d["categories"]:
        cat = str(d["categories"][0])
    known = {"type", "name", "description", "authors", "dimensions", "category", "categories", "tags",
             "thumbnail_url", "date_published", "download_count", "polycount", "max_resolution"}
    return ProviderAsset(
        provider="polyhaven", provider_id=pid, name=str(d.get("name") or pid), asset_type=atype,
        description=str(d.get("description") or ""), category=str(cat),
        tags=[str(t) for t in d.get("tags") or [] if isinstance(t, (str, int))],
        author=", ".join(authors) if authors else "",
        preview_url=_jpeg(d.get("thumbnail_url")) if isinstance(d.get("thumbnail_url"), str) else None,
        large_preview_url=_large_preview(pid, d),
        license="CC0 1.0 (public domain)", source_url=f"https://polyhaven.com/a/{pid}",
        date_published=d.get("date_published") if isinstance(d.get("date_published"), int) else None,
        downloads=d.get("download_count") if isinstance(d.get("download_count"), int) else None,
        dimensions=tuple(dims) if isinstance(dims, list) and dims else None,
        polycount=d.get("polycount") if isinstance(d.get("polycount"), int) else None,
        extra={k: v for k, v in d.items() if k not in known} | {"max_resolution": d.get("max_resolution")})


def _jpeg(url: str) -> str:
    """The CDN serves webp by default; ask for JPEG (verified to be honoured) so every viewer can open it."""
    return url.replace("format=webp", "format=jpg") if "format=webp" in url else url


def _large_preview(pid: str, d: dict) -> str | None:
    """The API documents ``img_version`` for cache-busting the primary image; the exact large-image URL is the
    site's own CDN pattern. Verified to resolve before this was relied on (see tests/test_providers.py)."""
    v = d.get("img_version") if isinstance(d, dict) else None
    suffix = f"&v={v}" if v else ""
    return f"https://cdn.polyhaven.com/asset_img/primary/{pid}.png?height=780&format=jpg{suffix}"


class PolyHavenProvider(AssetProvider):
    id = "polyhaven"
    name = "Poly Haven"
    attribution = ATTRIBUTION
    can_download = True
    asset_types = ("model", "surface", "hdri")
    allowed_hosts = ALLOWED_HOSTS

    def __init__(self, cache_dir: str | Path, client: PolyHavenClient | None = None, ttl: float = TTL):
        self.cache = Path(cache_dir) / "polyhaven"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.client, self.ttl = client or PolyHavenClient(), ttl
        self._mem: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    # -- cache ----------------------------------------------------------------------------
    def clear_cache(self) -> None:
        """Forget every cached API response so the next call re-reads the live catalogue."""
        with self._lock:
            self._mem.clear()
        for f in self.cache.glob("*.json"):
            try:
                f.unlink()
            except OSError:
                pass

    def _cached(self, key: str, path: str, **params):
        """JSON from memory/disk if fresh, else the network; falls back to a stale copy. Returns (data, stale)."""
        f = self.cache / (re.sub(r"[^A-Za-z0-9_.-]", "_", key) + ".json")
        now = time.time()
        with self._lock:
            hit = self._mem.get(key)
        if hit and now - hit[0] < self.ttl:
            return hit[1], False
        disk = None
        if f.is_file():
            try:
                disk = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                disk = None
        if disk and now - disk.get("fetched_at", 0) < self.ttl:
            with self._lock:
                self._mem[key] = (disk["fetched_at"], disk["data"])
            return disk["data"], False
        try:
            data = self.client.get_json(path, **params)
        except ProviderError as exc:
            if disk:
                log.warning("Poly Haven unreachable (%s); using cached %s", exc, key)
                return disk["data"], True
            raise
        try:
            f.write_text(json.dumps({"fetched_at": now, "data": data}), encoding="utf-8")
        except OSError as exc:
            log.warning("Could not write cache %s: %s", f, exc)
        with self._lock:
            self._mem[key] = (now, data)
        return data, False

    # -- catalogue ------------------------------------------------------------------------
    def _catalogue(self, asset_type: str | None):
        types = [asset_type] if asset_type else list(self.asset_types)
        assets, stale = [], False
        for t in types:
            api_t = API_FROM_TYPE.get(t)
            if not api_t:
                continue
            data, s = self._cached(f"assets_{api_t}", "/assets", type=api_t)
            stale |= s
            if isinstance(data, dict):
                assets += [_asset_from_api(pid, d, t) for pid, d in data.items()]
        return assets, stale

    def search(self, query="", asset_type=None, category=None, sort="popular", limit=60, offset=0) -> SearchResult:
        assets, stale = self._catalogue(asset_type)
        terms = [t for t in re.split(r"\s+", query.lower().strip()) if t]
        if category:
            c = category.lower()
            assets = [a for a in assets if c in a.category.lower() or c in " ".join(a.extra.get("categories") or []).lower()
                      or c in (t.lower() for t in a.tags)]

        def score(a: ProviderAsset) -> float | None:
            if not terms:
                return 0.0
            name, hay_tags = a.name.lower(), " ".join(a.tags).lower()
            hay_other = f"{a.category} {a.author} {a.description}".lower()
            total = 0.0
            for t in terms:                                   # every term must match somewhere
                if name.startswith(t):
                    total += 3
                elif t in name:
                    total += 2
                elif t in hay_tags:
                    total += 1.5
                elif t in hay_other:
                    total += 1
                else:
                    return None
            return total

        scored = [(s, a) for a in assets if (s := score(a)) is not None]
        key = {"newest": lambda p: -(p[1].date_published or 0), "name": lambda p: p[1].name.lower(),
               "popular": lambda p: -(p[1].downloads or 0)}.get(sort, lambda p: -(p[1].downloads or 0))
        scored.sort(key=lambda p: (-p[0], key(p)) if terms else key(p))
        page = [a for _, a in scored[offset: offset + limit]]
        return SearchResult(page, len(scored), stale, "Showing cached results (Poly Haven is unreachable)." if stale else "")

    def categories(self, asset_type=None) -> dict[str, int]:
        out: dict[str, int] = {}
        for t in ([asset_type] if asset_type else list(self.asset_types)):
            api_t = API_FROM_TYPE.get(t)
            if api_t:
                data, _ = self._cached(f"categories_{api_t}", f"/categories/{api_t}")
                if isinstance(data, dict):
                    for k, v in data.items():
                        if k != "all" and isinstance(v, int):
                            out[k] = out.get(k, 0) + v
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))

    def fetch_image(self, url: str) -> bytes:
        return self.client.get_bytes(url, accept="image/*")

    def details(self, provider_id: str) -> ProviderAsset:
        data, _ = self._cached(f"info_{provider_id}", f"/info/{provider_id}")
        return _asset_from_api(provider_id, data)

    # -- files and download planning ----------------------------------------------------------
    def files(self, provider_id: str) -> dict:
        data, _ = self._cached(f"files_{provider_id}", f"/files/{provider_id}")
        if not isinstance(data, dict):
            raise ProviderError("Poly Haven returned an unexpected file listing.")
        return data

    @staticmethod
    def _leaf(d) -> bool:
        return isinstance(d, dict) and isinstance(d.get("url"), str)

    @classmethod
    def _container_leaf(cls, node, fmt: str):
        """A container (blend/gltf/fbx/usd) is ``container -> resolution -> format -> file`` in the live API
        (verified); a flatter ``resolution -> file`` layout is tolerated in case the API changes."""
        if cls._leaf(node):
            return node
        if isinstance(node, dict):
            if cls._leaf(node.get(fmt)):
                return node[fmt]
            return next((v for v in node.values() if cls._leaf(v)), None)
        return None

    @staticmethod
    def _res_key(r: str) -> int:
        m = re.fullmatch(r"(\d+)k", r.lower())
        return int(m.group(1)) if m else 0

    def available_variants(self, provider_id: str) -> list[dict]:
        """Real choices from the real file tree: nothing offered that the API does not list."""
        info = self.details(provider_id)
        tree = self.files(provider_id)
        out: list[dict] = []
        if info.asset_type == "hdri":
            for res, fmts in (tree.get("hdri") or {}).items():
                for fmt, leaf in (fmts or {}).items():
                    if self._leaf(leaf):
                        out.append({"resolution": res, "format": fmt, "size": leaf.get("size") or 0})
        elif info.asset_type == "model":
            for fmt in MODEL_FORMAT_ORDER:
                for res, node in (tree.get(fmt) or {}).items():
                    leaf = self._container_leaf(node, fmt)
                    if leaf:
                        size = (leaf.get("size") or 0) + sum((i.get("size") or 0) for i in (leaf.get("include") or {}).values()
                                                            if isinstance(i, dict))
                        out.append({"resolution": res, "format": fmt, "size": size, "houdini": compatibility(fmt)})
        else:
            ress = {r for k, v in tree.items() if k not in CONTAINERS and isinstance(v, dict) for r in v}
            for res in ress:
                try:
                    size = self.plan_download(provider_id, resolution=res).total_size
                except ProviderError:
                    continue
                out.append({"resolution": res, "format": None, "size": size})
        out.sort(key=lambda v: (self._res_key(v["resolution"]), v["format"] or ""))
        return out

    def unusable_formats(self, provider_id: str) -> dict:
        """Formats this provider knows are unfit for Houdini for this asset (none known for Poly Haven)."""
        return {}

    def format_choice(self, provider_id: str):
        """What FabBridge would download for Houdini, and why (shown in the info panel)."""
        tree = self.files(provider_id)
        formats = [f for f in MODEL_FORMAT_ORDER
                   if isinstance(tree.get(f), dict) and any(self._container_leaf(n, f) for n in tree[f].values())]
        return choose_format(formats, self.unusable_formats(provider_id))

    def plan_download(self, provider_id: str, resolution: str | None = None, format: str | None = None,
                      high_quality: bool = False, maps: list[str] | None = None, **_) -> DownloadPlan:
        info = self.details(provider_id)
        tree = self.files(provider_id)
        if info.asset_type == "hdri":
            return self._plan_hdri(info, tree, resolution, format)
        if info.asset_type == "model":
            return self._plan_model(info, tree, resolution, format)
        return self._plan_textures(info, tree, resolution, high_quality, maps)

    def _pick_res(self, wanted: str | None, avail: list[str], what: str) -> str:
        avail = sorted(set(avail), key=self._res_key)
        if not avail:
            raise ProviderError(f"Poly Haven lists no downloadable {what} for this asset.")
        if wanted is None:
            return avail[-1]
        if wanted.lower() not in {a.lower() for a in avail}:
            raise ProviderError(f"{wanted.upper()} is not available for this asset (available: "
                                f"{', '.join(a.upper() for a in avail)}).")
        return next(a for a in avail if a.lower() == wanted.lower())

    def _plan_hdri(self, info, tree, resolution, fmt) -> DownloadPlan:
        node = tree.get("hdri") or {}
        res = self._pick_res(resolution, [r for r, f in node.items() if isinstance(f, dict)], "HDRI files")
        fmts = {k: v for k, v in (node[res] or {}).items() if self._leaf(v)}
        fmt = (fmt or ("exr" if "exr" in fmts else next(iter(fmts), ""))).lower()
        if fmt not in fmts:
            raise ProviderError(f"{fmt.upper()} is not available at {res.upper()} (available: "
                                f"{', '.join(k.upper() for k in fmts)}).")
        leaf = fmts[fmt]
        name = Path(urlparse(leaf["url"]).path).name
        return DownloadPlan("polyhaven", info.provider_id, f"{info.name} · {res.upper()} {fmt.upper()}", "hdri",
                            [DownloadItem(leaf["url"], name, leaf.get("size"), leaf.get("md5"))],
                            variant=f"{res.upper()}", allowed_hosts=ALLOWED_HOSTS)

    def _plan_model(self, info, tree, resolution, fmt) -> DownloadPlan:
        formats = [f for f in MODEL_FORMAT_ORDER
                   if isinstance(tree.get(f), dict) and any(self._container_leaf(n, f) for n in tree[f].values())]
        if not formats:
            raise ProviderError("Poly Haven lists no downloadable model files for this asset.")
        choice = choose_format(formats, self.unusable_formats(info.provider_id))
        if fmt is None:
            if not choice.ok:                                   # e.g. only a Blender file: never download it silently
                raise ProviderError(choice.reason + " Pick a format manually if you want the source file anyway.")
            fmt = choice.format
        fmt = fmt.lower()
        if fmt not in formats:
            raise ProviderError(f"{fmt.upper()} is not available for this asset (available: {', '.join(f.upper() for f in formats)}).")
        res = self._pick_res(resolution, [r for r, n in tree[fmt].items() if self._container_leaf(n, fmt)], f"{fmt.upper()} files")
        node = self._container_leaf(tree[fmt][res], fmt)
        items = [DownloadItem(node["url"], Path(urlparse(node["url"]).path).name, node.get("size"), node.get("md5"))]
        for rel, leaf in (node.get("include") or {}).items():
            if self._leaf(leaf) and self._safe_rel(rel):
                items.append(DownloadItem(leaf["url"], rel.replace("\\", "/"), leaf.get("size"), leaf.get("md5")))
        return DownloadPlan("polyhaven", info.provider_id, f"{info.name} · {fmt.upper()} {res.upper()}", "model", items,
                            variant=f"{fmt}_{res.upper()}", allowed_hosts=ALLOWED_HOSTS)

    @staticmethod
    def _safe_rel(rel: str) -> bool:
        p = Path(rel.replace("\\", "/"))
        return not p.is_absolute() and ".." not in p.parts and bool(rel.strip())

    def _plan_textures(self, info, tree, resolution, hq, maps) -> DownloadPlan:
        maps_tree = {k: v for k, v in tree.items() if k not in CONTAINERS and isinstance(v, dict)}
        res = self._pick_res(resolution, [r for v in maps_tree.values() for r in v], "texture maps")
        wanted = list(maps) if maps else [m for m in DEFAULT_MAPS if m in maps_tree]
        if not maps and "nor_gl" in wanted and "nor_dx" in wanted:
            wanted.remove("nor_dx")                           # one normal convention is enough (GL is what MaterialX uses)
        items, notes = [], []
        for m in wanted:
            by_res = maps_tree.get(m, {})
            fmts = {k: v for k, v in (by_res.get(res) or {}).items() if self._leaf(v)}
            if not fmts:
                notes.append(f"{m} is not available at {res.upper()}")
                continue
            order = _COLOUR if m in COLOUR_MAPS else (_DATA_HQ if hq else _DATA)
            fmt = next((f for f in order if f in fmts), next(iter(fmts)))
            leaf = fmts[fmt]
            items.append(DownloadItem(leaf["url"], Path(urlparse(leaf["url"]).path).name, leaf.get("size"), leaf.get("md5")))
        if not items:
            raise ProviderError(f"No texture files could be planned at {res.upper()}.")
        return DownloadPlan("polyhaven", info.provider_id, f"{info.name} · {res.upper()}", "surface", items,
                            variant=res.upper(), notes=notes, allowed_hosts=ALLOWED_HOSTS)
