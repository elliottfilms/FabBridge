"""Fuzzy matching for the asset search (pure: no Qt, no database).

Every typed term must match somewhere in the asset's name, tags, category, publisher, description or id. A term matches when it
is a substring (best), a prefix of a word, or within a small edit distance of a word (typos: "grnite" finds "granite").
``score`` returns 0 when any term fails to match, otherwise a relevance number (higher = better; name hits count most).
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_WORD = re.compile(r"[a-z0-9]+")
FIELD_WEIGHTS = {"name": 5.0, "tags": 3.0, "category": 2.5, "id": 4.0, "publisher": 1.5, "description": 1.0}


def terms_of(query: str) -> list[str]:
    return [t for t in re.split(r"\s+", (query or "").lower().strip()) if t]


def _term_score(term: str, text: str, words: list[str]) -> float:
    """0 = no match; 1.0 exact substring; 0.9 word prefix is covered by substring; <0.9 fuzzy."""
    if not text:
        return 0.0
    if term in text:
        return 1.0
    if len(term) < 4:                                       # too short to guess at typos
        return 0.0
    best = 0.0
    for w in words:
        if abs(len(w) - len(term)) > 2:
            continue
        r = SequenceMatcher(None, term, w).ratio()
        if r > best:
            best = r
    return best * 0.85 if best >= 0.8 else 0.0


def score(query: str, fields: dict[str, str]) -> float:
    ts = terms_of(query)
    if not ts:
        return 1.0
    low = {k: (v or "").lower() for k, v in fields.items()}
    words = {k: _WORD.findall(v) for k, v in low.items()}
    total = 0.0
    for t in ts:
        best = 0.0
        for k, text in low.items():
            s = _term_score(t, text, words[k]) * FIELD_WEIGHTS.get(k, 1.0)
            if s > best:
                best = s
        if best <= 0:
            return 0.0
        total += best
    return total
