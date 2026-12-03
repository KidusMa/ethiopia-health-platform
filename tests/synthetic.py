"""Synthetic gold/idsr_weekly for Phase 4 tests: seasonal malaria, Poisson noise.

Main season peaks around ISO week 40, a smaller one around week 18. ``surge_woreda`` gets 4x
its normal rate in the last ``surge_weeks`` weeks: an outbreak the detectors should catch.
"""

import math
import random
from datetime import date, timedelta

import pyarrow as pa


def make(seed=0, woredas=20, weeks=185, surge_woreda="W00", surge_weeks=4, end=date(2026, 11, 16)):
    rnd = random.Random(seed)
    start = end - timedelta(weeks=weeks - 1)
    rows = []
    for w in range(woredas):
        name = f"W{w:02d}"
        level = 3 + w * 1.5
        for i in range(weeks):
            ws = start + timedelta(weeks=i)
            iso = ws.isocalendar()
            # main season peak around ISO week 40 (Sept-Oct), small one around week 18
            season = (
                1
                + 1.6 * math.exp(-(((iso.week - 40) / 5) ** 2))
                + 0.6 * math.exp(-(((iso.week - 18) / 4) ** 2))
            )
            lam = level * season
            if name == surge_woreda and i >= weeks - surge_weeks:
                lam *= 4
            # poisson
            L, k, p = math.exp(-lam), 0, 1.0
            while True:
                p *= rnd.random()
                if p <= L:
                    break
                k += 1
            rows.append(
                {
                    "idsr_disease": "malaria",
                    "region": "oromia",
                    "zone": "Z1",
                    "woreda": name,
                    "week_start": ws,
                    "iso_year": iso.year,
                    "iso_week": iso.week,
                    "cases": k,
                    "diagnoses": k,
                    "alert_rule": "threshold",
                    "baseline_mean": None,
                    "baseline_sd": None,
                    "baseline_weeks": 8,
                    "threshold": 5,
                    "alert": False,
                }
            )
    schema = pa.schema(
        [
            ("idsr_disease", pa.string()),
            ("region", pa.string()),
            ("zone", pa.string()),
            ("woreda", pa.string()),
            ("week_start", pa.date32()),
            ("iso_year", pa.int32()),
            ("iso_week", pa.int32()),
            ("cases", pa.int64()),
            ("diagnoses", pa.int64()),
            ("alert_rule", pa.string()),
            ("baseline_mean", pa.float64()),
            ("baseline_sd", pa.float64()),
            ("baseline_weeks", pa.int64()),
            ("threshold", pa.int32()),
            ("alert", pa.bool_()),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _poisson(rnd, lam):
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= L:
            return k
        k += 1


WEEKLY_SCHEMA = pa.schema(
    [
        ("idsr_disease", pa.string()),
        ("region", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("week_start", pa.date32()),
        ("iso_year", pa.int32()),
        ("iso_week", pa.int32()),
        ("cases", pa.int64()),
        ("diagnoses", pa.int64()),
        ("alert_rule", pa.string()),
        ("baseline_mean", pa.float64()),
        ("baseline_sd", pa.float64()),
        ("baseline_weeks", pa.int64()),
        ("threshold", pa.int32()),
        ("alert", pa.bool_()),
    ]
)
WEATHER_SCHEMA = pa.schema(
    [
        ("region", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("week_start", pa.date32()),
        ("rain_mm", pa.float64()),
        ("t2m_mean_c", pa.float64()),
        ("rain_days_observed", pa.int64()),
        ("temp_days_observed", pa.int64()),
    ]
)


def make_rain_driven(seed=0, woredas=20, weeks=260, end=date(2026, 11, 16), lag=6):
    """Malaria driven by rainfall `lag` weeks earlier, with wet and dry years; plus AWD and
    measles. Returns (idsr_weekly, weather_woreda_week)."""
    rnd = random.Random(seed)
    start = end - timedelta(weeks=weeks - 1)
    weeks_list = [start + timedelta(weeks=i) for i in range(weeks)]
    year_factor = {y: rnd.choice([0.4, 0.7, 1.0, 1.4, 1.9]) for y in range(2015, 2028)}
    rows, wx = [], []
    for w in range(woredas):
        name, level = f"W{w:02d}", 2 + w
        rain = []
        for ws in weeks_list:
            iso = ws.isocalendar()
            clim = 10 + 60 * math.exp(-(((iso.week - 30) / 7) ** 2))  # kiremt rains peak ~July-Aug
            r = max(0.0, clim * year_factor[ws.year] * rnd.uniform(0.6, 1.4))
            rain.append(r)
            wx.append(
                {
                    "region": "oromia",
                    "zone": "Z1",
                    "woreda": name,
                    "week_start": ws,
                    "rain_mm": round(r, 1),
                    "t2m_mean_c": 20 + 3 * math.sin(iso.week / 52 * 6.28),
                    "rain_days_observed": 7,
                    "temp_days_observed": 7,
                }
            )
        for i, ws in enumerate(weeks_list):
            iso = ws.isocalendar()
            lagged = sum(rain[max(0, i - lag - 2) : i - lag + 3]) / 5 if i >= lag + 2 else 20
            series = {
                "malaria": level * (0.3 + lagged / 25),
                "acute_watery_diarrhoea": 4
                + level * 0.3 * (1 + 0.4 * math.sin(iso.week / 52 * 6.28)),
                "measles": 0.15,
            }
            for disease, lam in series.items():
                k = _poisson(rnd, lam)
                rows.append(
                    {
                        "idsr_disease": disease,
                        "region": "oromia",
                        "zone": "Z1",
                        "woreda": name,
                        "week_start": ws,
                        "iso_year": iso.year,
                        "iso_week": iso.week,
                        "cases": k,
                        "diagnoses": k,
                        "alert_rule": "threshold",
                        "baseline_mean": None,
                        "baseline_sd": None,
                        "baseline_weeks": 8,
                        "threshold": 5,
                        "alert": False,
                    }
                )
    return pa.Table.from_pylist(rows, schema=WEEKLY_SCHEMA), pa.Table.from_pylist(
        wx, schema=WEATHER_SCHEMA
    )
