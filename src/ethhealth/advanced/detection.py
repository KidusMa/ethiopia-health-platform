"""Outbreak detection v2: statistical aberration methods on weekly case series.

Runs beside the Phase 3 alert rules (``idsr_weekly.alert``) and adds:

* **EARS C1, C2, C3** (CDC Early Aberration Reporting System), adapted to weekly data.
  These need only a short history, so they work for woredas that started reporting recently.
    - C1: z-score of this week against the previous 7 weeks; signal if > 3.
    - C2: the same with a 2-week gap before the baseline, so a slowly building outbreak
      doesn't raise its own baseline; signal if > 3.
    - C3: sum over the last 3 weeks of max(0, C2 - 1); signal if > 2 (sustained rise).
  The baseline SD is floored at 0.5 so near-zero baselines don't turn 1 case into a z of 100.
* **Historical limits** (CDC): the last 4 weeks' total against 4-week totals around the same
  time in each of the previous 5 years (same period, 4 weeks before, 4 weeks after: up to 15
  values). Signal if above mean + 2 SD. This is the method for seasonal diseases like malaria:
  a rainy-season rise that happens every year doesn't signal, an unusual one does.

Every method needs at least ``min_cases`` cases this week (2) or this 4-week window
(4 for historical limits) to signal, so single cases are left to the Phase 3 any-case rules.

Output ``gold/outbreak_signals``: one row per series x week x method, with the statistic,
its threshold and whether it signalled. ``gold/outbreak_watchlist`` combines them.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean, stdev

import pyarrow as pa

SD_FLOOR = 0.5
EARS_THRESHOLD = 3.0
C3_THRESHOLD = 2.0
EARS_MIN_CASES = 2
HL_YEARS = 5
HL_MIN_BASELINE = 5
HL_MIN_CASES = 4

SIGNALS_SCHEMA = pa.schema(
    [
        ("idsr_disease", pa.string()),
        ("region", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("week_start", pa.date32()),
        ("iso_year", pa.int32()),
        ("iso_week", pa.int32()),
        ("cases", pa.int64()),
        ("method", pa.string()),
        ("observed", pa.float64()),  # this week's cases, or the 4-week total (historical limits)
        ("expected", pa.float64()),  # baseline mean
        ("statistic", pa.float64()),  # z-score (EARS C1/C2, historical limits) or C3 sum
        ("threshold", pa.float64()),
        ("signal", pa.bool_()),
    ]
)


def _z(x: float, base: list[float]) -> tuple[float, float]:
    m = mean(base)
    sd = stdev(base) if len(base) > 1 else 0.0
    return (x - m) / max(sd, SD_FLOOR), m


def ears(cases: list[float]) -> dict[str, list[tuple[float, float] | None]]:
    """C1, C2, C3 for every week of a zero-filled weekly series: (statistic, baseline mean)."""
    n = len(cases)
    c1: list[tuple[float, float] | None] = [None] * n
    c2: list[tuple[float, float] | None] = [None] * n
    c3: list[tuple[float, float] | None] = [None] * n
    for t in range(n):
        if t >= 7:
            c1[t] = _z(cases[t], cases[t - 7 : t])
        if t >= 9:
            c2[t] = _z(cases[t], cases[t - 9 : t - 2])
        if t >= 11 and all(c2[t - i] is not None for i in range(3)):
            total = sum(max(0.0, c2[t - i][0] - 1.0) for i in range(3))  # type: ignore[index]
            c3[t] = (total, c2[t][1])  # type: ignore[index]
    return {"ears_c1": c1, "ears_c2": c2, "ears_c3": c3}


def historical_limits(by_week: dict[date, float], week: date) -> tuple[float, float, float] | None:
    """(4-week total, baseline mean, z) for ``week``, or None without enough history."""

    def window(end: date) -> float | None:
        vals = [by_week.get(end - timedelta(weeks=i)) for i in range(4)]
        return None if any(v is None for v in vals) else float(sum(vals))  # type: ignore[arg-type]

    current = window(week)
    if current is None:
        return None
    baseline = []
    for y in range(1, HL_YEARS + 1):
        for offset in (-4, 0, 4):
            v = window(week - timedelta(weeks=52 * y + offset))
            if v is not None:
                baseline.append(v)
    if len(baseline) < HL_MIN_BASELINE:
        return None
    m, sd = mean(baseline), stdev(baseline)
    return current, m, (current - m) / max(sd, SD_FLOOR)


def build_outbreak_signals(tables: dict[str, pa.Table]) -> pa.Table:
    weekly = tables["idsr_weekly"].select(
        ["idsr_disease", "region", "zone", "woreda", "week_start", "iso_year", "iso_week", "cases"]
    )
    series: dict[tuple, list[dict]] = defaultdict(list)
    for r in weekly.to_pylist():
        series[(r["idsr_disease"], r["region"], r["zone"], r["woreda"])].append(r)

    out: list[dict] = []
    for rows in series.values():
        rows.sort(key=lambda r: r["week_start"])
        cases = [float(r["cases"]) for r in rows]
        stats = ears(cases)
        by_week = {r["week_start"]: float(r["cases"]) for r in rows}
        for t, r in enumerate(rows):
            base = {
                k: r[k]
                for k in (
                    "idsr_disease",
                    "region",
                    "zone",
                    "woreda",
                    "week_start",
                    "iso_year",
                    "iso_week",
                    "cases",
                )
            }
            for method, values in stats.items():
                v = values[t]
                if v is None:
                    continue
                stat, expected = v
                thr = C3_THRESHOLD if method == "ears_c3" else EARS_THRESHOLD
                out.append(
                    {
                        **base,
                        "method": method,
                        "observed": cases[t],
                        "expected": expected,
                        "statistic": round(stat, 3),
                        "threshold": thr,
                        "signal": stat > thr and cases[t] >= EARS_MIN_CASES,
                    }
                )
            hl = historical_limits(by_week, r["week_start"])
            if hl is not None:
                current, expected, z = hl
                out.append(
                    {
                        **base,
                        "method": "historical_limits",
                        "observed": current,
                        "expected": round(expected, 3),
                        "statistic": round(z, 3),
                        "threshold": 2.0,
                        "signal": z > 2.0 and current >= HL_MIN_CASES,
                    }
                )
    for row in out:
        for k in ("statistic", "expected"):
            if row[k] is not None and not math.isfinite(row[k]):
                row[k] = None
    return pa.Table.from_pylist(out, schema=SIGNALS_SCHEMA)
