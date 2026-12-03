"""Declarative data-quality rules, evaluated on every Silver record.

* ``severity="error"`` -- the record is not trustworthy; it goes to the model's quarantine
  table with its raw payload and the list of failed rules, never to Silver.
* ``severity="warn"`` -- the record is usable but imperfect; it goes to Silver with the
  rule names in ``_dq_warnings`` so analysts can filter on them.

Counts per rule and run are written to ``silver/_ops/dq_results``: the quality trend per
source over time, which is also what feeds a data-quality dashboard.

Rules are plain Python so they can call the Ethiopian calendar and registry libraries.
They could be exported to Great Expectations or Soda later; those aren't used here because
of their size and dependency clashes with Airflow's constraints.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

Severity = Literal["error", "warn"]
Record = Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    check: Callable[[Record], bool]  # True = passes
    severity: Severity = "error"
    description: str = ""


def _present(v: Any) -> bool:
    return v is not None and not (isinstance(v, str) and not v.strip())


def not_null(fieldname: str, severity: Severity = "error") -> Rule:
    return Rule(
        f"{fieldname}_not_null",
        lambda r: _present(r.get(fieldname)),
        severity,
        f"{fieldname} is required",
    )


def in_set(
    fieldname: str, allowed: Iterable[Any], severity: Severity = "warn", allow_null: bool = True
) -> Rule:
    values = frozenset(allowed)

    def check(r: Record) -> bool:
        v = r.get(fieldname)
        return (allow_null and v is None) or v in values

    return Rule(f"{fieldname}_in_set", check, severity, f"{fieldname} in {sorted(values)}")


def matches(fieldname: str, pattern: str, severity: Severity = "warn") -> Rule:
    rx = re.compile(pattern)

    def check(r: Record) -> bool:
        v = r.get(fieldname)
        return v is None or bool(rx.fullmatch(str(v)))

    return Rule(f"{fieldname}_format", check, severity, f"{fieldname} matches {pattern}")


def between(fieldname: str, lo: Any = None, hi: Any = None, severity: Severity = "warn") -> Rule:
    def check(r: Record) -> bool:
        v = r.get(fieldname)
        if v is None:
            return True
        return (lo is None or v >= lo) and (hi is None or v <= hi)

    return Rule(f"{fieldname}_range", check, severity, f"{lo} <= {fieldname} <= {hi}")


def rule(
    name: str, check: Callable[[Record], bool], severity: Severity = "warn", description: str = ""
) -> Rule:
    return Rule(name, check, severity, description)


@dataclass
class RuleStats:
    checked: int = 0
    failed: int = 0


@dataclass
class Evaluation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.errors


class RuleSet:
    def __init__(self, rules: Iterable[Rule]) -> None:
        self.rules = list(rules)
        self.stats: dict[str, RuleStats] = {r.name: RuleStats() for r in self.rules}

    def evaluate(self, record: Record) -> Evaluation:
        ev = Evaluation()
        for r in self.rules:
            st = self.stats[r.name]
            st.checked += 1
            try:
                ok = bool(r.check(record))
            except Exception:  # a crashing rule is a failed rule, never a crashed pipeline
                ok = False
            if not ok:
                st.failed += 1
                (ev.errors if r.severity == "error" else ev.warnings).append(r.name)
        return ev

    def results(self) -> list[dict[str, Any]]:
        return [
            {
                "rule": r.name,
                "severity": r.severity,
                "description": r.description,
                "checked": self.stats[r.name].checked,
                "failed": self.stats[r.name].failed,
            }
            for r in self.rules
        ]
