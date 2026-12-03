"""Master Patient Index (MPI) v1: link patient records that belong to the same person.

There is no universal patient ID yet, so records are matched on what they share. Ethiopian
names follow the pattern *given name, father's name, grandfather's name*, which this uses.

1. **Blocking** -- only records sharing a cheap key are compared: the same phone number, the
   same sex + birth year, or the same sex + father's name. That keeps it far from n².
2. **Scoring** -- weighted agreement (Fellegi-Sunter style) on given name, father's and
   grandfather's names (Jaro-Winkler on cross-script ``match_key``), birth date, sex,
   phone and kebele. Disagreement is penalised; a missing value is neutral.
3. **Decision** -- ``score >= link_threshold`` links; ``review_threshold <= score <
   link_threshold`` goes to a review queue for data stewards; below that, no link.
4. **Clustering** -- linked records are grouped (union-find) and each group gets a
   ``person_id``.

Outputs
  ``silver/mpi/person_xref``           patient_key -> person_id (no PII; join key for Gold)
  ``silver/mpi/review_queue``          pairs to confirm, with per-field agreement flags
  ``silver_restricted/mpi/match_pairs`` every scored pair, for audit and tuning

v1 recomputes everything on each run. ``person_id`` is derived from the smallest
patient_key in the cluster, so it is stable unless clusters merge or split.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from itertools import combinations
from typing import Any

import pyarrow as pa
from rapidfuzz.distance import JaroWinkler

from ethhealth.silver.engine import SilverEngine

MAX_BLOCK = 200  # blocks larger than this are too generic to be useful (e.g. a shared phone)


@dataclass(frozen=True)
class Weights:
    name_strong: float = 4.0  # JW >= 0.93
    name_weak: float = 2.0  # JW >= 0.85
    name_disagree: float = -3.0
    grandfather_strong: float = 2.0
    grandfather_weak: float = 1.0
    grandfather_disagree: float = -1.0
    dob_exact: float = 5.0
    dob_partial: float = 2.0  # same year+month, or day/month swapped
    dob_near: float = 1.0  # within one year
    dob_disagree: float = -4.0
    sex_disagree: float = -10.0
    phone_agree: float = 6.0
    kebele_agree: float = 1.0
    link_threshold: float = 12.0
    review_threshold: float = 7.0


DEFAULT_WEIGHTS = Weights()


@dataclass
class PairResult:
    a: str
    b: str
    score: float
    decision: str
    agreement: dict[str, str] = field(default_factory=dict)


def _jw(x: str | None, y: str | None) -> float | None:
    if not x or not y:
        return None
    return JaroWinkler.similarity(x.replace(" ", ""), y.replace(" ", ""))


def _name(score: float | None, strong: float, weak: float, disagree: float) -> tuple[float, str]:
    if score is None:
        return 0.0, "missing"
    if score >= 0.93:
        return strong, "agree"
    if score >= 0.85:
        return weak, "partial"
    return disagree, "disagree"


def _dob(a: date | None, b: date | None, w: Weights) -> tuple[float, str]:
    if a is None or b is None:
        return 0.0, "missing"
    if a == b:
        return w.dob_exact, "agree"
    if (a.year, a.month) == (b.year, b.month) or (a.year, a.month, a.day) == (
        b.year,
        b.day,
        b.month,
    ):
        return w.dob_partial, "partial"
    if abs((a - b).days) <= 366:
        return w.dob_near, "near"
    return w.dob_disagree, "disagree"


def score_pair(a: dict[str, Any], b: dict[str, Any], w: Weights = DEFAULT_WEIGHTS) -> PairResult:
    total, agree = 0.0, {}
    for fieldname, strong, weak, dis in (
        ("given_name_key", w.name_strong, w.name_weak, w.name_disagree),
        ("father_name_key", w.name_strong, w.name_weak, w.name_disagree),
        ("grandfather_name_key", w.grandfather_strong, w.grandfather_weak, w.grandfather_disagree),
    ):
        s, flag = _name(_jw(a.get(fieldname), b.get(fieldname)), strong, weak, dis)
        total += s
        agree[fieldname.removesuffix("_key")] = flag
    s, agree["birth_date"] = _dob(a.get("birth_date"), b.get("birth_date"), w)
    total += s
    if a.get("sex") and b.get("sex"):
        agree["sex"] = "agree" if a["sex"] == b["sex"] else "disagree"
        total += 0.0 if a["sex"] == b["sex"] else w.sex_disagree
    else:
        agree["sex"] = "missing"
    if a.get("phone_e164") and b.get("phone_e164"):
        same = a["phone_e164"] == b["phone_e164"]
        agree["phone"] = "agree" if same else "differ"  # people change numbers: no penalty
        total += w.phone_agree if same else 0.0
    else:
        agree["phone"] = "missing"
    if a.get("kebele") and b.get("kebele") and a["kebele"] == b["kebele"]:
        agree["kebele"] = "agree"
        total += w.kebele_agree
    else:
        agree["kebele"] = "missing" if not (a.get("kebele") and b.get("kebele")) else "differ"
    if total >= w.link_threshold:
        decision = "link"
    elif total >= w.review_threshold:
        decision = "review"
    else:
        decision = "no_link"
    ka, kb = sorted((a["patient_key"], b["patient_key"]))
    return PairResult(ka, kb, round(total, 2), decision, agree)


def candidate_pairs(records: list[dict[str, Any]]) -> set[tuple[int, int]]:
    blocks: dict[tuple, list[int]] = defaultdict(list)
    for i, r in enumerate(records):
        if r.get("phone_e164"):
            blocks[("phone", r["phone_e164"])].append(i)
        if r.get("birth_date"):
            blocks[("sex_year", r.get("sex"), r["birth_date"].year)].append(i)
        if r.get("father_name_key"):
            blocks[("sex_father", r.get("sex"), r["father_name_key"].replace(" ", "")[:5])].append(
                i
            )
    pairs: set[tuple[int, int]] = set()
    for members in blocks.values():
        if 1 < len(members) <= MAX_BLOCK:
            pairs.update(combinations(sorted(members), 2))
    return pairs


class _UnionFind:
    def __init__(self, items: Iterable[str]) -> None:
        self.parent = {i: i for i in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def person_id(anchor_key: str) -> str:
    return "P" + hashlib.sha256(anchor_key.encode()).hexdigest()[:20]


@dataclass
class MpiResult:
    records: int
    pairs_scored: int
    links: int
    reviews: int
    persons: int
    xref: list[dict[str, Any]]
    pairs: list[PairResult]


def resolve(records: list[dict[str, Any]], w: Weights = DEFAULT_WEIGHTS) -> MpiResult:
    scored = [score_pair(records[i], records[j], w) for i, j in candidate_pairs(records)]
    uf = _UnionFind(r["patient_key"] for r in records)
    for p in scored:
        if p.decision == "link":
            uf.union(p.a, p.b)
    clusters: dict[str, list[str]] = defaultdict(list)
    for r in records:
        clusters[uf.find(r["patient_key"])].append(r["patient_key"])
    xref = []
    for root, members in clusters.items():
        pid = person_id(root)
        for key in members:
            xref.append(
                {
                    "patient_key": key,
                    "person_id": pid,
                    "cluster_size": len(members),
                    "link_method": "probabilistic" if len(members) > 1 else "singleton",
                }
            )
    return MpiResult(
        records=len(records),
        pairs_scored=len(scored),
        links=sum(p.decision == "link" for p in scored),
        reviews=sum(p.decision == "review" for p in scored),
        persons=len(clusters),
        xref=xref,
        pairs=scored,
    )


XREF_SCHEMA = pa.schema(
    [
        ("patient_key", pa.string()),
        ("person_id", pa.string()),
        ("cluster_size", pa.int32()),
        ("link_method", pa.string()),
        ("mpi_run_at", pa.timestamp("us", tz="UTC")),
    ]
)
PAIR_SCHEMA = pa.schema(
    [
        ("patient_key_a", pa.string()),
        ("patient_key_b", pa.string()),
        ("score", pa.float32()),
        ("decision", pa.string()),
        ("agreement", pa.map_(pa.string(), pa.string())),
        ("mpi_run_at", pa.timestamp("us", tz="UTC")),
    ]
)


def run_mpi(
    engine: SilverEngine, emr_systems: list[str], w: Weights = DEFAULT_WEIGHTS
) -> MpiResult:
    """Rebuild the MPI from every EMR's restricted patient_identity table."""
    records: list[dict[str, Any]] = []
    for system in emr_systems:
        t = engine.read_output("silver_restricted", system, "patient_identity")
        if t is not None:
            records.extend(t.to_pylist())
    result = resolve(records, w)
    now = datetime.now(UTC)
    root = engine.root

    def pairs_rows(decisions: set[str]) -> list[dict[str, Any]]:
        return [
            {
                "patient_key_a": p.a,
                "patient_key_b": p.b,
                "score": p.score,
                "decision": p.decision,
                "agreement": list(p.agreement.items()),
                "mpi_run_at": now,
            }
            for p in result.pairs
            if p.decision in decisions
        ]

    engine._write(
        f"{root}/silver/mpi/person_xref",
        pa.Table.from_pylist([{**x, "mpi_run_at": now} for x in result.xref], schema=XREF_SCHEMA),
        "overwrite",
    )
    engine._write(
        f"{root}/silver/mpi/review_queue",
        pa.Table.from_pylist(pairs_rows({"review"}), schema=PAIR_SCHEMA),
        "overwrite",
    )
    engine._write(
        f"{root}/silver_restricted/mpi/match_pairs",
        pa.Table.from_pylist(pairs_rows({"link", "review", "no_link"}), schema=PAIR_SCHEMA),
        "overwrite",
    )
    return result
