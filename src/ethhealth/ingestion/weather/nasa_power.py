"""NASA POWER -> Bronze: daily rainfall and temperature for every grid cell holding a woreda.

POWER data sits on a 0.5-degree grid, and NASA asks clients to request each cell once rather
than many nearby points. Woreda centroids are therefore snapped to their cell, and each cell
is requested once per run, however many woredas it covers. The woreda-to-cell mapping is
applied later, in Gold.

Requests: ``/api/temporal/daily/point?parameters=PRECTOTCORR,T2M&community=AG&latitude=..
&longitude=..&start=YYYYMMDD&end=YYYYMMDD&format=JSON&time-standard=LST``; no API key.
The response is GeoJSON with series under ``properties.parameter.<NAME>`` keyed by YYYYMMDD,
and missing days set to the header's ``fill_value`` (-999). Fill values become null.

Incremental: each run starts ``lookback_days`` before the last date loaded, because POWER
fills recent days in with a delay, and ends yesterday. A first load is fetched year by year.
"""

from __future__ import annotations

import csv
import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from ethhealth.common.regions import normalize_region
from ethhealth.config import WeatherSourceSpec
from ethhealth.ingestion.bronze import BronzeWriter, IngestionRun
from ethhealth.logging import get_logger

log = get_logger(__name__)
FILL_DEFAULT = -999.0


class WeatherFormatError(RuntimeError):
    pass


@dataclass(frozen=True)
class Centroid:
    region: str | None  # normalised region code, as in Gold
    zone: str | None
    woreda: str
    latitude: float
    longitude: float


def snap(value: float, grid: float) -> float:
    """Centre of the grid cell containing ``value`` (0.5 deg grid: 8.89 -> 8.75)."""
    return round(math.floor(value / grid) * grid + grid / 2, 4)


def load_centroids(path: Path) -> list[Centroid]:
    with path.open(encoding="utf-8", newline="") as fh:
        return [
            Centroid(
                normalize_region(r["region"]),
                r.get("zone") or None,
                r["woreda"],
                float(r["latitude"]),
                float(r["longitude"]),
            )
            for r in csv.DictReader(fh)
            if r.get("latitude") and r.get("longitude")
        ]


def cells(centroids: list[Centroid], grid: float) -> list[tuple[float, float]]:
    return sorted({(snap(c.latitude, grid), snap(c.longitude, grid)) for c in centroids})


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return False


class PowerClient:
    def __init__(
        self,
        spec: WeatherSourceSpec,
        *,
        transport: httpx.BaseTransport | None = None,
        max_attempts: int = 5,
    ) -> None:
        self.spec = spec
        self._http = httpx.Client(base_url=spec.base_url, timeout=180.0, transport=transport)
        self._get = retry(
            retry=retry_if_exception(_retryable),
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential_jitter(initial=2, max=120),
            reraise=True,
        )(self._get_once)

    def close(self) -> None:
        self._http.close()

    def _get_once(self, params: dict[str, Any]) -> dict[str, Any]:
        resp = self._http.get("/api/temporal/daily/point", params=params)
        resp.raise_for_status()
        return resp.json()

    def daily(self, lat: float, lon: float, start: date, end: date) -> Iterator[dict[str, Any]]:
        """One record per day: {cell_lat, cell_lon, date, <PARAM>: value or None}."""
        body = self._get(
            {
                "parameters": ",".join(self.spec.parameters),
                "community": "AG",
                "latitude": lat,
                "longitude": lon,
                "start": start.strftime("%Y%m%d"),
                "end": end.strftime("%Y%m%d"),
                "format": "JSON",
                "time-standard": "LST",
            }
        )
        try:
            series = body["properties"]["parameter"]
        except (KeyError, TypeError):
            raise WeatherFormatError(
                f"unexpected NASA POWER response (no properties.parameter): {str(body)[:300]}"
            ) from None
        fill = float((body.get("header") or {}).get("fill_value", FILL_DEFAULT))
        days = sorted(set().union(*(s.keys() for s in series.values())))
        for d in days:
            rec: dict[str, Any] = {
                "cell_lat": lat,
                "cell_lon": lon,
                "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}",
            }
            for name in self.spec.parameters:
                v = series.get(name, {}).get(d)
                rec[name] = None if v is None or float(v) == fill or float(v) <= -990 else v
            yield rec


def _year_windows(start: date, end: date) -> Iterator[tuple[date, date]]:
    cur = start
    while cur <= end:
        stop = min(end, date(cur.year, 12, 31))
        yield cur, stop
        cur = stop + timedelta(days=1)


def ingest_weather(
    client: PowerClient,
    writer: BronzeWriter,
    spec: WeatherSourceSpec,
    centroids: list[Centroid],
    *,
    today: date | None = None,
) -> IngestionRun:
    entity = "weather_daily"
    end = (today or date.today()) - timedelta(days=1)
    previous = writer.last_watermark(spec.system_id, entity)
    start = (
        date.fromisoformat(previous) - timedelta(days=spec.lookback_days)
        if previous
        else date.fromisoformat(spec.start)
    )
    run = IngestionRun(spec.system_id, entity, window_start=start.isoformat())
    high: str | None = previous
    try:
        for lat, lon in cells(centroids, spec.grid_degrees):
            for w_start, w_end in _year_windows(start, end):
                records = list(client.daily(lat, lon, w_start, w_end))
                writer.write(
                    run,
                    records,
                    key=lambda r: f"{r['cell_lat']}|{r['cell_lon']}|{r['date']}",
                    updated_at=lambda r: r["date"],
                )
                complete = [
                    r["date"] for r in records if all(r[p] is not None for p in spec.parameters)
                ]
                if complete:
                    high = max(filter(None, [high, max(complete)]))
            log.info("weather.cell", lat=lat, lon=lon, start=str(start), end=str(end))
    except Exception as exc:
        writer.finish(run, status="failed", error=repr(exc))
        raise
    run.watermark = high
    writer.finish(run)
    return run
