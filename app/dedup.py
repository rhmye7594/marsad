"""Duplicate and incident-grouping engine.

Several outlets publish the same event with different headlines. The engine
compares the URL first, then the headline and body similarity, and groups
matching items under one ``Incident`` while keeping every original article and
its source. A new article is never dropped just because it resembles an older
one: when it adds a development it is stored as an update on the same incident.
"""
from __future__ import annotations

import datetime as dt
import difflib
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from .arabic import normalize, stem, tokens
from .taxonomy import UPDATE_MARKERS

TYPE_FAMILY = {
    "drowning": "water_incident",
    "body_found": "water_incident",
    "boat_capsize": "water_incident",
    "nile_accident": "water_incident",
    "rescue": "water_incident",
    "lake_incident": "water_incident",
    "fertilizer_seizure": "enforcement",
    "vet_drugs_seizure": "enforcement",
    "illegal_fishing": "enforcement",
    "fishermen_arrest": "enforcement",
    "nile_encroachment": "enforcement",
    "canal_encroachment": "enforcement",
    "pollution": "environment",
    "fish_dieoff": "environment",
}

_STRIP_TOKENS = {"عاجل", "بالصور", "بالفيديو", "فيديو", "صور", "خاص", "تفاصيل", "الان", "الآن"}


def title_signature(title: str) -> set[str]:
    sig = set()
    for token in tokens(title):
        if token in _STRIP_TOKENS:
            continue
        sig.add(stem(token))
    return sig


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def containment(a: set[str], b: set[str]) -> float:
    """Overlap relative to the shorter headline.

    Two outlets write the same event with different length: one adds a detail,
    the other drops it. Containment catches that where Jaccard punishes it.
    """
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def headline_similarity(title_a: str, title_b: str) -> float:
    a_norm, b_norm = normalize(title_a), normalize(title_b)
    if not a_norm or not b_norm:
        return 0.0
    if a_norm == b_norm:
        return 1.0
    seq = difflib.SequenceMatcher(None, a_norm, b_norm).ratio()
    sig_a, sig_b = title_signature(title_a), title_signature(title_b)
    return round(0.5 * containment(sig_a, sig_b) + 0.3 * jaccard(sig_a, sig_b) + 0.2 * seq, 3)


def body_similarity(text_a: str, text_b: str) -> float:
    a, b = title_signature(text_a), title_signature(text_b)
    return jaccard(a, b)


def looks_like_update(title: str, body: str = "") -> bool:
    norm = normalize(f"{title} {body}")
    hits = sum(1 for marker in UPDATE_MARKERS if normalize(marker) in norm)
    return hits >= 2


@dataclass
class Match:
    article_id: int
    score: float
    incident_id: Optional[int]
    title: str
    incident_type: str
    governorate: Optional[str]
    published_at: Optional[dt.datetime]


class SimilarityIndex:
    """In-memory inverted index over recent articles.

    Built once per monitoring cycle so a run over hundreds of new items stays
    cheap: only articles sharing at least two signature tokens are compared.
    """

    def __init__(self, rows: Iterable[dict]):
        self.rows = list(rows)
        self._by_token: dict[str, list[int]] = {}
        self._sigs: list[set[str]] = []
        for idx, row in enumerate(self.rows):
            sig = title_signature(row["title"])
            self._sigs.append(sig)
            for token in sig:
                self._by_token.setdefault(token, []).append(idx)

    def add(self, row: dict) -> None:
        """Index a freshly stored article so later items in the same cycle
        can be compared against it."""
        idx = len(self.rows)
        self.rows.append(row)
        sig = title_signature(row["title"])
        self._sigs.append(sig)
        for token in sig:
            self._by_token.setdefault(token, []).append(idx)

    def candidates(self, title: str, min_shared: int = 2) -> list[dict]:
        sig = title_signature(title)
        if not sig:
            return []
        counts: dict[int, int] = {}
        for token in sig:
            for idx in self._by_token.get(token, ()):  # type: ignore[arg-type]
                counts[idx] = counts.get(idx, 0) + 1
        picked = [idx for idx, n in counts.items() if n >= min_shared]
        if not picked:
            # very short headlines: fall back to single-token overlap
            picked = list(counts.keys())
        return [self.rows[i] for i in picked]

    def best_match(
        self,
        title: str,
        *,
        incident_type: str,
        governorate: Optional[str],
        threshold: float = 0.62,
    ) -> Optional[Match]:
        best: Optional[Match] = None
        for row in self.candidates(title):
            # two clearly different incident types are two different events
            other_type = row.get("incident_type") or "other"
            fam_a = TYPE_FAMILY.get(incident_type)
            fam_b = TYPE_FAMILY.get(other_type)
            if fam_a and fam_b and fam_a != fam_b:
                continue
            if governorate and row.get("governorate") and governorate != row["governorate"]:
                continue
            score = headline_similarity(title, row["title"])
            if score < threshold:
                continue
            if best is None or score > best.score:
                best = Match(
                    article_id=row["id"],
                    score=round(score, 3),
                    incident_id=row.get("incident_id"),
                    title=row["title"],
                    incident_type=row.get("incident_type") or "other",
                    governorate=row.get("governorate"),
                    published_at=row.get("published_at"),
                )
        return best


def relation_for(score: float, new_title: str, new_body: str, existing_published) -> str:
    """``duplicate`` | ``update`` | ``same_incident``."""
    if score >= 0.93:
        return "duplicate"
    if looks_like_update(new_title, new_body):
        return "update"
    return "same_incident"
