"""Match facility references from any source system to the Master Facility Registry (MFR).

Matching runs in order, and every result records how it was made (``method``):

1. ``crosswalk``  -- the (source_system, source_code) pair was confirmed by a data steward.
2. ``exact_name`` -- normalised name and facility type match exactly within the
   geographic block (woreda, else zone, else region).
3. ``fuzzy``      -- the best fuzzy score is >= ``auto_threshold`` and clearly ahead of the
   runner-up. Otherwise a candidate scoring >= ``review_threshold`` gets
   ``status="review"`` for a human to confirm; confirmed pairs go into the crosswalk.

Facility *type* has to agree (when both sides have one). That stops "Gelan Health Post"
being matched to "Gelan Health Center", which is the most common error in name matching.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from rapidfuzz import fuzz, process

from ethhealth.common.regions import normalize_region
from ethhealth.common.text import fold as _fold

FacilityType = Literal[
    "hospital", "health_center", "health_post", "clinic", "pharmacy", "laboratory"
]

# Ordered: longer phrases first. Values are the canonical type.
_TYPE_PATTERNS: list[tuple[re.Pattern[str], FacilityType]] = [
    (re.compile(rf"\b{p}\b"), t)
    for p, t in [
        (
            r"(comprehensive speciali[sz]ed|speciali[sz]ed|referral|general|primary|district)"
            r" hospital",
            "hospital",
        ),
        (r"hospital|hosp", "hospital"),
        (r"health cent(er|re)|h c|hc", "health_center"),
        (r"health post|h p|hp", "health_post"),
        (r"(medium|higher|specialty|special) clinic|clinic", "clinic"),
        (r"pharmacy|drug store|drug vendor", "pharmacy"),
        (r"laboratory|lab", "laboratory"),
    ]
]

_FILLER = re.compile(r"\b(the|of|and|university|medical|center|centre)\b")


def _basic(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).casefold()
    t = t.replace("&", " and ").replace("'", "")
    t = re.sub(r"[/.\-_,()]", " ", t)
    t = re.sub(r"[^\w\s]", "", t)
    return re.sub(r"\s+", " ", t).strip()


def detect_type(name: str) -> FacilityType | None:
    t = _basic(name)
    for pattern, ftype in _TYPE_PATTERNS:
        if pattern.search(t):
            return ftype
    return None


def name_key(name: str) -> str:
    """Matching key: facility-type words and filler removed, transliteration folded."""
    t = _basic(name)
    for pattern, _ in _TYPE_PATTERNS:
        t = pattern.sub(" ", t)
    t = _FILLER.sub(" ", t)
    return " ".join(_fold(w) for w in t.split())


def _geo(text: str | None) -> str | None:
    if not text:
        return None
    return _basic(text).replace("woreda", "").replace("zone", "").strip() or None


@dataclass(frozen=True, slots=True)
class Facility:
    mfr_id: str
    name: str
    facility_type: str | None
    region: str | None
    zone: str | None
    woreda: str | None
    key: str = field(compare=False)


MatchStatus = Literal["matched", "review", "unmatched"]
MatchMethod = Literal["crosswalk", "exact_name", "fuzzy", "none"]


@dataclass(frozen=True, slots=True)
class FacilityMatch:
    status: MatchStatus
    method: MatchMethod
    mfr_id: str | None = None
    score: float = 0.0
    candidates: tuple[tuple[str, float], ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == "matched"


class FacilityRegistry:
    def __init__(
        self,
        facilities: Iterable[Facility],
        crosswalk: dict[tuple[str, str], str] | None = None,
        *,
        auto_threshold: float = 92.0,
        review_threshold: float = 80.0,
        min_margin: float = 5.0,
    ) -> None:
        self.facilities = {f.mfr_id: f for f in facilities}
        self.crosswalk = dict(crosswalk or {})
        self.auto_threshold = auto_threshold
        self.review_threshold = review_threshold
        self.min_margin = min_margin

    # -- loading --------------------------------------------------------------
    @classmethod
    def from_csv(cls, registry: Path, crosswalk: Path | None = None, **kw) -> FacilityRegistry:
        with registry.open(encoding="utf-8", newline="") as fh:
            facilities = [
                Facility(
                    mfr_id=r["mfr_id"],
                    name=r["facility_name"],
                    facility_type=r.get("facility_type") or detect_type(r["facility_name"]),
                    region=normalize_region(r.get("region")),
                    zone=_geo(r.get("zone")),
                    woreda=_geo(r.get("woreda")),
                    key=name_key(r["facility_name"]),
                )
                for r in csv.DictReader(fh)
                if (r.get("status") or "active") == "active"
            ]
        xwalk: dict[tuple[str, str], str] = {}
        if crosswalk and crosswalk.exists():
            with crosswalk.open(encoding="utf-8", newline="") as fh:
                xwalk = {
                    (r["source_system"], r["source_code"]): r["mfr_id"] for r in csv.DictReader(fh)
                }
        return cls(facilities, xwalk, **kw)

    # -- matching -------------------------------------------------------------
    def _block(self, region: str | None, zone: str | None, woreda: str | None) -> list[Facility]:
        """Candidates in the narrowest geography that has any (woreda > zone > region)."""
        pool = list(self.facilities.values())
        if region:
            pool = [f for f in pool if f.region == region] or pool
        for attr, value in (("zone", zone), ("woreda", woreda)):
            if value:
                narrowed = [f for f in pool if getattr(f, attr) == value]
                if narrowed:
                    pool = narrowed
        return pool

    def match(
        self,
        name: str | None,
        *,
        source_system: str | None = None,
        source_code: str | None = None,
        region: str | None = None,
        zone: str | None = None,
        woreda: str | None = None,
    ) -> FacilityMatch:
        if source_system and source_code:
            mfr_id = self.crosswalk.get((source_system, source_code))
            if mfr_id and mfr_id in self.facilities:
                return FacilityMatch("matched", "crosswalk", mfr_id, 100.0)
        if not name or not name.strip():
            return FacilityMatch("unmatched", "none")

        src_type = detect_type(name)
        key = name_key(name)
        pool = [
            f
            for f in self._block(normalize_region(region), _geo(zone), _geo(woreda))
            if src_type is None or f.facility_type in (None, src_type)
        ]
        if not pool or not key:
            return FacilityMatch("unmatched", "none")

        exact = [f for f in pool if f.key == key]
        if len(exact) == 1:
            return FacilityMatch("matched", "exact_name", exact[0].mfr_id, 100.0)

        choices = {f.mfr_id: f.key for f in pool}
        ranked = process.extract(key, choices, scorer=fuzz.token_sort_ratio, limit=3)
        candidates = tuple((mfr_id, round(score, 1)) for _, score, mfr_id in ranked)
        best_id, best = candidates[0]
        runner_up = candidates[1][1] if len(candidates) > 1 else 0.0

        if best >= self.auto_threshold and best - runner_up >= self.min_margin:
            return FacilityMatch("matched", "fuzzy", best_id, best, candidates)
        if best >= self.review_threshold:
            return FacilityMatch("review", "fuzzy", best_id, best, candidates)
        return FacilityMatch("unmatched", "none", None, best, candidates)
