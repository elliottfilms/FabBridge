"""Batch downloads: one quality choice for many assets.

Pure logic (no Qt, no network) so it can be tested anywhere:

* a common quality scale, ``1K/Low`` ... ``8K/Original``, that both Poly Haven resolutions (``1k``..``8k``) and Fab's quality
  labels (``Low``, ``Medium``, ``High``, ``Original``/``Raw``, or ``4K`` in the text) map onto;
* ``pick_nearest_below``: the wanted quality if offered, else the nearest one below it, else (only when nothing lower exists)
  the lowest one above, and a note saying so, so the batch never stops on an asset that lacks the chosen quality;
* ``BatchTracker``: which assets are in the batch and how each ended (done, skipped, failed + reason, fallback note).
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

# (label shown in the dialog, scale value, stored name)
TIERS = [("1K / Low", 1, "1k"), ("2K / Medium", 2, "2k"), ("4K / High", 3, "4k"), ("8K / Original", 4, "8k")]
TIER_BY_NAME = {name: value for _, value, name in TIERS}
BEST = "best"                                    # "best available": the top of the scale for each asset
DEFAULT_QUALITY = "4k"


def tier_of(label) -> int | None:
    """Scale value of a resolution or quality label, or None if it does not say."""
    s = str(label or "").strip().lower()
    if not s:
        return None
    m = re.search(r"(?<![0-9a-z])(\d{1,2})\s*k(?![a-z])", s)         # '4k', '4 K', '_4K_' but not 'ok' / 'week'
    if m:
        n = int(m.group(1))
        return 1 if n <= 1 else 2 if n == 2 else 3 if n <= 4 else 4
    for words, value in ((("original", "raw", "source", "ultra", "highest"), 4), (("high",), 3), (("medium", "mid", "standard"), 2),
                         (("low", "small", "preview", "lowest"), 1)):
        if any(w in s for w in words):
            return value
    return None


def wanted_tier(name: str | None) -> int:
    """The scale value for a stored quality name ('4k', 'best', ...)."""
    if not name or name == BEST:
        return 99
    return TIER_BY_NAME.get(str(name).lower(), 3)


def tier_name(value: int) -> str:
    return next((label for label, v, _ in TIERS if v == value), "?")


def pick_nearest_below(offered: dict[int, object], wanted: int):
    """``offered`` maps scale value -> item. Returns (item, note): the wanted tier, else the nearest below it, else the lowest
    above it. ``note`` is '' when the wanted quality was available, otherwise says what was used instead."""
    if not offered:
        return None, "nothing offered"
    if wanted >= 99:
        top = max(offered)
        return offered[top], ""
    if wanted in offered:
        return offered[wanted], ""
    below = [t for t in offered if t < wanted]
    if below:
        use = max(below)
        return offered[use], f"{tier_name(wanted)} not offered, used {tier_name(use)}"
    use = min(offered)
    return offered[use], f"{tier_name(wanted)} not offered and nothing lower exists, used {tier_name(use)}"


def pick_resolution(variants: list[dict], wanted: str | None):
    """Poly Haven: choose one of ``available_variants`` (dicts with 'resolution'; 'format' for models/HDRIs).
    Returns (choice dict for ``plan_download``, note). A format is chosen by the caller's own rules, so when several formats
    exist at the chosen resolution the first listed (the provider's own preference order) is used."""
    by_tier: dict[int, dict] = {}
    for v in variants:
        t = tier_of(v.get("resolution"))
        if t is not None and t not in by_tier:
            by_tier[t] = v
    item, note = pick_nearest_below(by_tier, wanted_tier(wanted))
    if item is None:
        return None, note
    choice = {"resolution": item["resolution"]}
    if item.get("format"):
        choice["format"] = item["format"]
    return choice, note


def pick_fab_option(options: list[dict], wanted: str | None, fmt: str | None = None):
    """Fab: choose one of the annotated download options (format x quality) for the batch's quality.
    ``fmt`` None = the Houdini-preferred usable format (decided by ``fab_meta``). Returns (option or None, note)."""
    from .providers.fab_meta import default_format
    fmt = fmt or default_format(options)
    rows = [o for o in options if o.get("usable") and (fmt is None or o["format"] == fmt)]
    by_tier: dict[int, dict] = {}
    for o in rows:
        t = tier_of(o.get("quality"))
        if t is None:
            t = tier_of(o.get("filename"))
        if t is not None and t not in by_tier:
            by_tier[t] = o
    if by_tier:
        return pick_nearest_below(by_tier, wanted_tier(wanted))
    if rows:                                     # no label says a quality: fall back to the provider's own default row
        from .providers.fab_meta import default_option
        return default_option(options, fmt), "no quality labels on this asset, used Fab's default"
    return None, "no usable download option"


@dataclass
class Member:
    key: str                                     # "provider:id"
    title: str
    quality: str = ""                            # stored quality name for this asset ('' = the batch default)
    state: str = "pending"                       # pending | running | done | skipped | failed
    note: str = ""                               # fallback note, skip reason or failure reason


@dataclass
class BatchTracker:
    """The state of one batch. Thread-safe: results arrive from download workers and from the GUI thread."""
    default_quality: str = DEFAULT_QUALITY
    members: dict[str, Member] = field(default_factory=dict)
    started: float = field(default_factory=time.time)
    cancelled: bool = False
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def add(self, key: str, title: str, quality: str = "") -> Member:
        with self._lock:
            m = self.members[key] = Member(key, title, quality)
            return m

    def effective_quality(self, key: str) -> str:
        with self._lock:
            m = self.members.get(key)
            return (m.quality if m and m.quality else self.default_quality) or DEFAULT_QUALITY

    def set(self, key: str, state: str, note: str = "") -> None:
        with self._lock:
            m = self.members.get(key)
            if m is None or m.state in ("done", "skipped", "failed"):
                return
            m.state = state
            if note:
                m.note = note

    def note_fallback(self, key: str, note: str) -> None:
        with self._lock:
            m = self.members.get(key)
            if m and note:
                m.note = (m.note + "; " if m.note else "") + note

    def counts(self) -> dict[str, int]:
        with self._lock:
            out = {"pending": 0, "running": 0, "done": 0, "skipped": 0, "failed": 0}
            for m in self.members.values():
                out[m.state] = out.get(m.state, 0) + 1
            return out

    @property
    def finished(self) -> bool:
        c = self.counts()
        return bool(self.members) and c["pending"] == 0 and c["running"] == 0

    def cancel(self) -> list[str]:
        """Mark everything not yet finished as cancelled; returns the keys that were running or pending."""
        with self._lock:
            self.cancelled = True
            open_ = [k for k, m in self.members.items() if m.state in ("pending", "running")]
            for k in open_:
                self.members[k].state = "failed"
                self.members[k].note = "Cancelled"
            return open_

    def progress(self) -> tuple[int, int]:
        c = self.counts()
        total = len(self.members)
        return total - c["pending"] - c["running"], total

    def summary(self) -> str:
        with self._lock:
            groups = {s: [m for m in self.members.values() if m.state == s] for s in ("done", "skipped", "failed")}
            lines = [f"Batch finished: {len(groups['done'])} downloaded, {len(groups['skipped'])} skipped, {len(groups['failed'])} failed."]
            fell = [m for m in groups["done"] if m.note]
            if fell:
                lines.append("")
                lines.append("Different quality used:")
                lines += [f"  • {m.title}: {m.note}" for m in fell]
            if groups["skipped"]:
                lines.append("")
                lines.append("Skipped:")
                lines += [f"  • {m.title}: {m.note or 'already downloaded'}" for m in groups["skipped"]]
            if groups["failed"]:
                lines.append("")
                lines.append("Failed:")
                lines += [f"  • {m.title}: {m.note or 'unknown reason'}" for m in groups["failed"]]
            return "\n".join(lines)
