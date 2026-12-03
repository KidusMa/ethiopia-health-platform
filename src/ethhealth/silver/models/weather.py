"""Silver model for daily weather per grid cell (NASA POWER)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pyarrow as pa

from ethhealth.config import WeatherSourceSpec
from ethhealth.silver.engine import Output, SilverModel
from ethhealth.silver.quality import not_null, rule

WEATHER_SCHEMA = pa.schema(
    [
        ("cell_lat", pa.float64()),
        ("cell_lon", pa.float64()),
        ("date", pa.date32()),
        ("precip_mm", pa.float64()),
        ("t2m_c", pa.float64()),
    ]
)

# Plausible daily bounds for Ethiopia; values outside are set to null and flagged.
PRECIP_MAX_MM = 300.0
T2M_RANGE_C = (-15.0, 50.0)


def _num(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def weather_model(spec: WeatherSourceSpec) -> SilverModel:
    def transform(p: dict[str, Any], meta: dict[str, Any], ctx) -> dict[str, Any]:
        rain, temp = _num(p.get("PRECTOTCORR")), _num(p.get("T2M"))
        rain_ok = rain is None or 0 <= rain <= PRECIP_MAX_MM
        temp_ok = temp is None or T2M_RANGE_C[0] <= temp <= T2M_RANGE_C[1]
        return {
            "cell_lat": _num(p.get("cell_lat")),
            "cell_lon": _num(p.get("cell_lon")),
            "date": date.fromisoformat(p["date"]) if p.get("date") else None,
            "precip_mm": rain if rain_ok else None,
            "t2m_c": temp if temp_ok else None,
            "precip_implausible": not rain_ok,
            "t2m_implausible": not temp_ok,
        }

    rules = [
        not_null("precip_mm", severity="warn"),
        not_null("t2m_c", severity="warn"),
        rule(
            "precip_plausible",
            lambda r: not r["precip_implausible"],
            description=f"rainfall outside 0-{PRECIP_MAX_MM:.0f} mm/day (set to null)",
        ),
        rule(
            "t2m_plausible",
            lambda r: not r["t2m_implausible"],
            description="temperature outside -15..50 C (set to null)",
        ),
    ]

    return SilverModel(
        name=f"{spec.system_id}.weather_daily",
        system=spec.system_id,
        entity="weather_daily",
        transform=transform,
        rules=rules,
        outputs=[
            Output(
                "weather_daily",
                WEATHER_SCHEMA,
                ["cell_lat", "cell_lon", "date"],
                lambda r: {f.name: r[f.name] for f in WEATHER_SCHEMA},
            ),
        ],
        description="Daily rainfall and temperature per 0.5-degree grid cell",
    )


def models(spec: WeatherSourceSpec) -> list[SilverModel]:
    return [weather_model(spec)]
