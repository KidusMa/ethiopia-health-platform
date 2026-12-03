"""ML feature table: one row per disease x woreda x week (``ml/features/woreda_week``).

Point-in-time correct: every feature for week *t* uses only weeks <= *t*, so a model trained
on history sees exactly what it will see when used. Targets (``target_h1`` .. ``target_hN``,
the cases *h* weeks later) are stored beside the features for training; they are null where
the future isn't known yet.

Weather (``gold/weather_woreda_week``, NASA POWER) is joined on region/zone/woreda/week when
available. Malaria responds to rainfall with a delay of roughly 4-8 weeks (mosquito breeding
and parasite development), so the features include lagged rainfall and its anomaly against
the same weeks in earlier years. Without weather data the columns are null and the models
learn from case history alone.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, timedelta

import pyarrow as pa

FEATURES = [
    "cases",
    "lag1",
    "lag2",
    "lag3",
    "lag4",
    "mean4",
    "mean8",
    "mean12",
    "trend4",
    "same_week_last_year",
    "around_week_last_year",
    "week_sin",
    "week_cos",
    "all_idsr_diagnoses_mean4",
    "rain_wk",
    "rain_sum4",
    "rain_sum_lag4_8",
    "rain_anomaly_lag4_8",
    "t2m_mean4",
    "t2m_mean_lag4_8",
]


def _schema(horizons: int) -> pa.Schema:
    fields = [
        ("idsr_disease", pa.string()),
        ("region", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("week_start", pa.date32()),
        ("iso_week", pa.int32()),
        ("history_weeks", pa.int32()),
    ]
    fields += [(f, pa.float64()) for f in FEATURES]
    fields += [(f"target_h{h}", pa.float64()) for h in range(1, horizons + 1)]
    return pa.schema(fields)


def _mean(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def _weather_index(weather: pa.Table | None) -> dict[tuple, dict[date, tuple]]:
    """(region, zone, woreda) -> {week_start: (rain_mm, t2m_mean_c)}."""
    index: dict[tuple, dict[date, tuple]] = defaultdict(dict)
    if weather is None or weather.num_rows == 0:
        return index
    for r in weather.select(
        ["region", "zone", "woreda", "week_start", "rain_mm", "t2m_mean_c"]
    ).to_pylist():
        index[(r["region"], r["zone"], r["woreda"])][r["week_start"]] = (
            r["rain_mm"],
            r["t2m_mean_c"],
        )
    return index


def _sum_all(values: list[float | None]) -> float | None:
    """Sum only when every week is present: a partial sum would look like a dry spell."""
    return None if not values or any(v is None for v in values) else float(sum(values))


def weather_features(wx: dict[date, tuple], t: date) -> dict[str, float | None]:
    def rain(w: date) -> float | None:
        return (wx.get(w) or (None, None))[0]

    def temp(w: date) -> float | None:
        return (wx.get(w) or (None, None))[1]

    weeks = [t - timedelta(weeks=i) for i in range(9)]
    lag4_8 = _sum_all([rain(w) for w in weeks[4:9]])
    # Anomaly: lagged rainfall minus its average at the same time in earlier years.
    past = [_sum_all([rain(w - timedelta(weeks=52 * y)) for w in weeks[4:9]]) for y in range(1, 6)]
    past = [p for p in past if p is not None]
    return {
        "rain_wk": rain(t),
        "rain_sum4": _sum_all([rain(w) for w in weeks[:4]]),
        "rain_sum_lag4_8": lag4_8,
        "rain_anomaly_lag4_8": (
            lag4_8 - sum(past) / len(past) if lag4_8 is not None and past else None
        ),
        "t2m_mean4": _mean([temp(w) for w in weeks[:4]]),
        "t2m_mean_lag4_8": _mean([temp(w) for w in weeks[4:9]]),
    }


def build_features(
    weekly: pa.Table, diseases: list[str], horizons: int, weather: pa.Table | None = None
) -> pa.Table:
    rows = weekly.select(
        ["idsr_disease", "region", "zone", "woreda", "week_start", "iso_week", "cases", "diagnoses"]
    ).to_pylist()

    # Healthcare-use proxy: all IDSR diagnoses in the woreda that week. A drop in it alongside
    # a drop in cases suggests under-reporting rather than less disease.
    utilisation: dict[tuple, float] = defaultdict(float)
    series: dict[tuple, dict[date, dict]] = defaultdict(dict)
    for r in rows:
        utilisation[(r["region"], r["zone"], r["woreda"], r["week_start"])] += r["diagnoses"]
        if r["idsr_disease"] in diseases:
            series[(r["idsr_disease"], r["region"], r["zone"], r["woreda"])][r["week_start"]] = r

    wx_index = _weather_index(weather)
    out = []
    for (disease, region, zone, woreda), by_week in series.items():
        wx = wx_index.get((region, zone, woreda), {})
        weeks = sorted(by_week)
        first = weeks[0]
        cases = {w: float(by_week[w]["cases"]) for w in weeks}

        def c(w: date, cases: dict[date, float] = cases) -> float | None:
            return cases.get(w)

        for t in weeks:
            back = [c(t - timedelta(weeks=i)) for i in range(12)]
            last_year = t - timedelta(weeks=52)
            mean4, prev4 = _mean(back[:4]), _mean(back[4:8])
            angle = 2 * math.pi * by_week[t]["iso_week"] / 52.0
            util = [
                utilisation.get((region, zone, woreda, t - timedelta(weeks=i))) for i in range(4)
            ]
            row = {
                "idsr_disease": disease,
                "region": region,
                "zone": zone,
                "woreda": woreda,
                "week_start": t,
                "iso_week": by_week[t]["iso_week"],
                "history_weeks": (t - first).days // 7 + 1,
                "cases": back[0],
                "lag1": back[1],
                "lag2": back[2],
                "lag3": back[3],
                "lag4": back[4] if len(back) > 4 else None,
                "mean4": mean4,
                "mean8": _mean(back[:8]),
                "mean12": _mean(back),
                "trend4": None if mean4 is None or prev4 is None else mean4 - prev4,
                "same_week_last_year": c(last_year),
                "around_week_last_year": _mean(
                    [c(last_year + timedelta(weeks=k)) for k in (-1, 0, 1)]
                ),
                "week_sin": math.sin(angle),
                "week_cos": math.cos(angle),
                "all_idsr_diagnoses_mean4": _mean(util),
                **weather_features(wx, t),
            }
            for h in range(1, horizons + 1):
                row[f"target_h{h}"] = c(t + timedelta(weeks=h))
            out.append(row)
    return pa.Table.from_pylist(out, schema=_schema(horizons))
