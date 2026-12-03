"""Fab listing model and tolerant parsing of Fab's public listing JSON.

Field names here were verified against real responses from
``fab.com/i/listings/search`` and ``fab.com/i/listings/{uid}`` (see tests/fixtures).
These endpoints are **unofficial and undocumented**: every field is optional,
unknown shapes degrade to empty values, and nothing is invented. Price is
deliberately not modelled (its semantics were not verified).
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlparse

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
LISTING_URL = "https://www.fab.com/listings/{uid}"


def parse_listing_ref(text: str) -> str | None:
    """Return a listing uid from a fab.com listing URL or a bare UUID; None for anything else.

    The host is checked strictly (fab.com / www.fab.com) so a look-alike domain is never accepted.
    """
    text = (text or "").strip()
    if UUID_RE.fullmatch(text):
        return text.lower()
    try:
        u = urlparse(text if "//" in text else "https://" + text)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or (u.hostname or "").lower() not in ("fab.com", "www.fab.com"):
        return None
    m = re.search(r"/listings/(" + UUID_RE.pattern + ")", unquote(u.path))
    return m.group(1).lower() if m else None


class _Text(HTMLParser):
    BLOCK = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def html_to_text(src: str | None) -> str:
    if not src:
        return ""
    p = _Text()
    p.feed(src)
    text = html.unescape("".join(p.out)).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


@dataclass
class FabListing:
    uid: str
    title: str = ""
    seller: str = ""
    seller_url: str = ""
    price: float | None = None            # Fab's own catalogue price (startingPrice.price); 0.0 = free
    is_discounted: bool = False
    seller_id: str = ""                   # Fab's stable publisher id (user.sellerId), the reliable way to identify a publisher
    description: str = ""                 # plain text (HTML stripped)
    listing_type: str = ""
    category: str = ""                    # e.g. "Rocks & Stones"
    category_path: str = ""
    tags: list[str] = field(default_factory=list)
    formats: list[dict] = field(default_factory=list)    # {code,name,extensions,group}
    licenses: list[str] = field(default_factory=list)
    published_at: str = ""
    rating: float | None = None
    rating_count: int = 0
    # each entry: list of {url,width,height}; one entry per gallery image / thumbnail
    gallery: list[list[dict]] = field(default_factory=list)
    detailed: bool = False                # True when parsed from the full detail endpoint

    @property
    def url(self) -> str:
        return LISTING_URL.format(uid=self.uid)

    @property
    def format_codes(self) -> list[str]:
        return [f["code"] for f in self.formats if f.get("code")]

    @property
    def format_names(self) -> list[str]:
        return [f["name"] for f in self.formats if f.get("name")]

    @staticmethod
    def pick_image(images: list[dict], width: int = 640) -> str | None:
        """Smallest image at least ``width`` wide, else the largest available."""
        sized = sorted((i for i in images if i.get("url")), key=lambda i: i.get("width") or 0)
        if not sized:
            return None
        for i in sized:
            if (i.get("width") or 0) >= width:
                return i["url"]
        return sized[-1]["url"]

    def preview_url(self, width: int = 640) -> str | None:
        return self.pick_image(self.gallery[0], width) if self.gallery else None

    def to_meta(self) -> dict:
        """Compact, JSON-safe record stored in asset.json and the database."""
        return {"uid": self.uid, "title": self.title, "seller": self.seller, "url": self.url,
                "category": self.category_path or self.category, "listing_type": self.listing_type,
                "tags": self.tags, "formats": self.formats, "licenses": self.licenses, "seller_id": self.seller_id,
                "description": self.description, "published_at": self.published_at,
                "rating": self.rating, "rating_count": self.rating_count}


def _images(raw: Any) -> list[dict]:
    out = []
    for i in raw if isinstance(raw, list) else []:
        if isinstance(i, dict) and isinstance(i.get("url"), str):
            out.append({"url": i["url"], "width": i.get("width"), "height": i.get("height")})
    return out


def parse_listing(d: dict) -> FabListing | None:
    """Parse a search result or a full listing. Returns None if there is no usable uid."""
    if not isinstance(d, dict):
        return None
    uid = d.get("uid")
    if not isinstance(uid, str) or not UUID_RE.fullmatch(uid):
        return None
    user = d.get("user") if isinstance(d.get("user"), dict) else {}
    cat = d.get("category") if isinstance(d.get("category"), dict) else {}
    ratings = d.get("ratings") if isinstance(d.get("ratings"), dict) else {}
    formats = []
    for f in d.get("assetFormats") or []:
        t = f.get("assetFormatType") if isinstance(f, dict) else None
        if isinstance(t, dict) and t.get("code"):
            formats.append({"code": t["code"], "name": t.get("name") or t["code"],
                            "extensions": t.get("extensions") or [], "group": t.get("groupName")})
    gallery: list[list[dict]] = []
    for m in d.get("medias") or []:                       # full listing: real gallery
        if isinstance(m, dict) and m.get("type", "image") == "image":
            imgs = _images(m.get("images"))
            if imgs:
                gallery.append(imgs)
    if not gallery:                                      # search results / fallback: thumbnails
        for t in d.get("thumbnails") or []:
            imgs = _images(t.get("images") if isinstance(t, dict) else None)
            if imgs:
                gallery.append(imgs)
    total = ratings.get("total")
    return FabListing(
        uid=uid.lower(),
        title=str(d.get("title") or ""),
        seller=str(user.get("sellerName") or ""),
        seller_url=str(user.get("profileUrl") or ""),
        seller_id=str(user.get("sellerId") or ""),
        price=(d.get("startingPrice") or {}).get("price") if isinstance(d.get("startingPrice"), dict)
        and isinstance((d.get("startingPrice") or {}).get("price"), (int, float)) else None,
        is_discounted=bool(d.get("isDiscounted")),
        description=html_to_text(d.get("description")),
        listing_type=str(d.get("listingType") or ""),
        category=str(cat.get("name") or ""),
        category_path=str(cat.get("path") or ""),
        tags=[t["name"] for t in d.get("tags") or [] if isinstance(t, dict) and t.get("name")],
        formats=formats,
        licenses=[l["name"] for l in d.get("licenses") or [] if isinstance(l, dict) and l.get("name")],
        published_at=str(d.get("publishedAt") or ""),
        rating=ratings.get("averageRating") if isinstance(total, int) and total > 0 else None,
        rating_count=total if isinstance(total, int) else 0,
        gallery=gallery,
        detailed="description" in d or "medias" in d,
    )


def parse_search(d: dict) -> tuple[list[FabListing], str | None]:
    results = [x for x in (parse_listing(r) for r in (d.get("results") or [])) if x]
    cursors = d.get("cursors") if isinstance(d.get("cursors"), dict) else {}
    return results, cursors.get("next")
