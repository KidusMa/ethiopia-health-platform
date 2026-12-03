"""Python-built Gold inputs: date and facility dimensions, and reference tables."""

from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import yaml

from ethhealth.common.ethiopian_calendar import MONTH_NAMES, ethiopian_fiscal_year, to_ethiopian
from ethhealth.common.regions import REGIONS, normalize_region

DIM_DATE_SCHEMA = pa.schema(
    [
        ("date", pa.date32()),
        ("year", pa.int16()),
        ("month", pa.int8()),
        ("day", pa.int8()),
        ("day_of_week", pa.int8()),  # 1 = Monday
        ("iso_year", pa.int16()),
        ("iso_week", pa.int8()),
        ("week_start", pa.date32()),  # Monday of the ISO / epi week
        ("ec_year", pa.int16()),
        ("ec_month", pa.int8()),
        ("ec_day", pa.int8()),
        ("ec_month_name", pa.string()),
        ("ec_quarter", pa.int8()),
        ("ec_year_month", pa.string()),  # e.g. "2017-01": sorts, and matches DHIS2 period IDs
        ("efy", pa.int16()),  # Ethiopian fiscal year (Hamle 1 - Sene 30)
        ("efy_quarter", pa.int8()),
    ]
)


def build_dim_date(start: date = date(2010, 1, 1), end: date = date(2036, 12, 31)) -> pa.Table:
    rows = []
    d = start
    while d <= end:
        ec = to_ethiopian(d)
        iso = d.isocalendar()
        # EFY quarters: Q1 Hamle-Meskerem (months 11, 12, 13, 1), then three months each.
        efy_q = {11: 1, 12: 1, 13: 1, 1: 1, 2: 2, 3: 2, 4: 2, 5: 3, 6: 3, 7: 3, 8: 4, 9: 4, 10: 4}
        rows.append(
            {
                "date": d,
                "year": d.year,
                "month": d.month,
                "day": d.day,
                "day_of_week": iso.weekday,
                "iso_year": iso.year,
                "iso_week": iso.week,
                "week_start": d - timedelta(days=iso.weekday - 1),
                "ec_year": ec.year,
                "ec_month": ec.month,
                "ec_day": ec.day,
                "ec_month_name": MONTH_NAMES[ec.month - 1],
                "ec_quarter": 4 if ec.month >= 10 else (ec.month - 1) // 3 + 1,
                "ec_year_month": f"{ec.year:04d}-{ec.month:02d}",
                "efy": ethiopian_fiscal_year(d),
                "efy_quarter": efy_q[ec.month],
            }
        )
        d += timedelta(days=1)
    return pa.Table.from_pylist(rows, schema=DIM_DATE_SCHEMA)


DIM_FACILITY_SCHEMA = pa.schema(
    [
        ("mfr_id", pa.string()),
        ("facility_name", pa.string()),
        ("facility_type", pa.string()),
        ("region", pa.string()),
        ("region_name", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("status", pa.string()),
        ("dhis2_org_unit_id", pa.string()),
    ]
)


def build_dim_facility(registry_csv: Path, org_units: pa.Table | None) -> pa.Table:
    """MFR facilities, with the DHIS2 org unit each is matched to (if any)."""
    links: dict[str, str] = {}
    if org_units is not None and org_units.num_rows:
        for r in org_units.select(["org_unit_id", "mfr_id"]).to_pylist():
            if r["mfr_id"]:
                links.setdefault(r["mfr_id"], r["org_unit_id"])
    rows = []
    with registry_csv.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            code = normalize_region(r.get("region"))
            rows.append(
                {
                    "mfr_id": r["mfr_id"],
                    "facility_name": r["facility_name"],
                    "facility_type": r.get("facility_type") or None,
                    "region": code,
                    "region_name": REGIONS.get(code) if code else r.get("region"),
                    "zone": r.get("zone") or None,
                    "woreda": r.get("woreda") or None,
                    "status": r.get("status") or "active",
                    "dhis2_org_unit_id": links.get(r["mfr_id"]),
                }
            )
    return pa.Table.from_pylist(rows, schema=DIM_FACILITY_SCHEMA)


ALERT_RULES_SCHEMA = pa.schema(
    [
        ("idsr_disease", pa.string()),
        ("rule", pa.string()),  # any_case | threshold
        ("sd_multiplier", pa.float64()),
        ("min_cases", pa.int32()),
    ]
)


def load_alert_rules(path: Path) -> pa.Table:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = [
            {
                "idsr_disease": r["idsr_disease"],
                "rule": r["rule"],
                "sd_multiplier": float(r["sd_multiplier"] or 2),
                "min_cases": int(r["min_cases"] or 1),
            }
            for r in csv.DictReader(fh)
        ]
    return pa.Table.from_pylist(rows, schema=ALERT_RULES_SCHEMA)


INDICATOR_DEFS_SCHEMA = pa.schema(
    [
        ("indicator_id", pa.string()),
        ("indicator_name", pa.string()),
        ("role", pa.string()),  # numerator | denominator
        ("data_element", pa.string()),
        ("category_option_combo", pa.string()),  # null = all disaggregations
        ("sign", pa.int8()),  # +1 add, -1 subtract
        ("multiplier", pa.float64()),
        ("unit", pa.string()),
        ("has_denominator", pa.bool_()),
    ]
)


def load_indicators(path: Path) -> pa.Table:
    """Flatten ``conf/indicators.yaml`` into one row per (indicator, role, data element)."""
    spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    rows = []
    for ind in spec.get("indicators", []):
        has_den = bool(ind.get("denominator"))
        for role in ("numerator", "denominator"):
            for part in ind.get(role) or []:
                part = part if isinstance(part, dict) else {"data_element": part}
                rows.append(
                    {
                        "indicator_id": ind["id"],
                        "indicator_name": ind["name"],
                        "role": role,
                        "data_element": part["data_element"],
                        "category_option_combo": part.get("category_option_combo"),
                        "sign": -1 if int(part.get("sign", 1)) < 0 else 1,
                        "multiplier": float(ind.get("multiplier", 1)),
                        "unit": ind.get("unit"),
                        "has_denominator": has_den,
                    }
                )
    return pa.Table.from_pylist(rows, schema=INDICATOR_DEFS_SCHEMA)


CENTROIDS_SCHEMA = pa.schema(
    [
        ("region", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("latitude", pa.float64()),
        ("longitude", pa.float64()),
        ("cell_lat", pa.float64()),
        ("cell_lon", pa.float64()),
    ]
)


def load_centroids(path: Path, grid: float) -> pa.Table:
    """Woreda centroids with the weather grid cell each falls in."""
    from ethhealth.ingestion.weather.nasa_power import load_centroids as _load
    from ethhealth.ingestion.weather.nasa_power import snap

    rows = [
        {
            "region": c.region,
            "zone": c.zone,
            "woreda": c.woreda,
            "latitude": c.latitude,
            "longitude": c.longitude,
            "cell_lat": snap(c.latitude, grid),
            "cell_lon": snap(c.longitude, grid),
        }
        for c in _load(path)
    ]
    return pa.Table.from_pylist(rows, schema=CENTROIDS_SCHEMA)
