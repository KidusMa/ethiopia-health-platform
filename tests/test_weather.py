"""Weather (NASA POWER) -> Bronze -> Silver -> Gold -> features, and per-disease forecasts."""

from datetime import date, timedelta

import httpx
import pytest
import respx

from ethhealth import config
from ethhealth.advanced.features import build_features, weather_features
from ethhealth.config import WeatherSourceSpec
from ethhealth.ingestion.weather.nasa_power import (
    Centroid,
    PowerClient,
    WeatherFormatError,
    cells,
    ingest_weather,
    snap,
)

from .synthetic import make_rain_driven

BASE = "https://power.test"
SPEC = WeatherSourceSpec(base_url=BASE, start="2025-12-20", lookback_days=7)


def _power_response(request: httpx.Request) -> httpx.Response:
    p = request.url.params
    start = date(int(p["start"][:4]), int(p["start"][4:6]), int(p["start"][6:]))
    end = date(int(p["end"][:4]), int(p["end"][4:6]), int(p["end"][6:]))
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    rain, temp = {}, {}
    for d in days:
        key = d.strftime("%Y%m%d")
        rain[key] = -999.0 if d == end else 2.5  # the last day isn't processed yet
        temp[key] = 18.0
    return httpx.Response(
        200,
        json={
            "type": "Feature",
            "header": {"fill_value": -999.0},
            "properties": {"parameter": {"PRECTOTCORR": rain, "T2M": temp}},
        },
    )


def test_snap_and_cells_share_requests():
    assert snap(8.89, 0.5) == 8.75 and snap(38.78, 0.5) == 38.75 and snap(9.01, 0.5) == 9.25
    centroids = [
        Centroid("addis_ababa", "Akaki Kality", "Woreda 06", 8.89, 38.78),
        Centroid("addis_ababa", "Bole", "Woreda 03", 8.99, 38.80),  # same cell as Woreda 06
        Centroid("oromia", "Jimma", "Jimma Town", 7.67, 36.83),
    ]
    assert cells(centroids, 0.5) == [(7.75, 36.75), (8.75, 38.75)]


@respx.mock
def test_client_parses_and_nulls_fill_values():
    respx.get(f"{BASE}/api/temporal/daily/point").mock(side_effect=_power_response)
    recs = list(PowerClient(SPEC).daily(8.75, 38.75, date(2026, 1, 1), date(2026, 1, 3)))
    assert [r["date"] for r in recs] == ["2026-01-01", "2026-01-02", "2026-01-03"]
    assert recs[0]["PRECTOTCORR"] == 2.5 and recs[-1]["PRECTOTCORR"] is None
    assert recs[0]["cell_lat"] == 8.75 and recs[0]["T2M"] == 18.0


@respx.mock
def test_unexpected_response_fails_loudly():
    respx.get(f"{BASE}/api/temporal/daily/point").respond(json={"messages": ["oops"]})
    with pytest.raises(WeatherFormatError):
        list(PowerClient(SPEC).daily(8.75, 38.75, date(2026, 1, 1), date(2026, 1, 3)))


@respx.mock
def test_ingest_incremental_by_cell_and_year(lake):
    from ethhealth.ingestion.bronze import BronzeWriter

    route = respx.get(f"{BASE}/api/temporal/daily/point").mock(side_effect=_power_response)
    writer = BronzeWriter(config.get_settings())
    centroids = [
        Centroid("addis_ababa", "Akaki Kality", "Woreda 06", 8.89, 38.78),
        Centroid("addis_ababa", "Bole", "Woreda 03", 8.99, 38.80),
    ]
    first = ingest_weather(PowerClient(SPEC), writer, SPEC, centroids, today=date(2026, 1, 6))
    # one cell, split at the year boundary: 2025-12-20..31 and 2026-01-01..05
    assert route.call_count == 2 and first.rows_inserted == 17
    assert first.watermark == "2026-01-04"  # 01-05 had a fill value: not complete yet
    second = ingest_weather(PowerClient(SPEC), writer, SPEC, centroids, today=date(2026, 1, 9))
    assert second.window_start == "2025-12-28"  # watermark - 7 days lookback
    assert route.calls[-1].request.url.params["end"] == "20260108"


@pytest.fixture
def weather_lake(lake, land):
    days = [date(2026, 1, 5) + timedelta(days=i) for i in range(14)]  # two ISO weeks
    rows = [
        {
            "cell_lat": 8.75,
            "cell_lon": 38.75,
            "date": d.isoformat(),
            "PRECTOTCORR": None
            if (d.day in (6, 7) and d < date(2026, 1, 12))
            or (d >= date(2026, 1, 12) and d.day in (12, 13, 14))
            else 4.0,
            "T2M": 20.0 if d.day != 8 else 999.0,
        }
        for d in days
    ]
    land("nasa_power", "weather_daily", rows, "date", updated="date")
    from ethhealth.gold.catalog import Gold
    from ethhealth.silver.catalog import Silver

    s = config.get_settings()
    Silver(s, config.get_sources()).run("nasa_power.weather_daily")
    return Gold(s, config.get_sources())


def test_silver_weather_flags_implausible(weather_lake):
    silver = weather_lake.engine.read("silver/nasa_power/weather_daily").to_pylist()
    bad = next(r for r in silver if r["date"] == date(2026, 1, 8))
    assert bad["t2m_c"] is None and "t2m_plausible" in bad["_dq_warnings"]


def test_gold_weekly_weather_per_woreda(weather_lake):
    runs = {
        r.model: r for r in weather_lake.run(["dim_date", "weather_woreda_week"], publish=False)
    }
    assert runs["weather_woreda_week"].status == "success"
    weeks = {
        (r["woreda"], r["week_start"]): r
        for r in weather_lake.engine.read("gold/weather_woreda_week").to_pylist()
    }
    # Week 1: 5 of 7 days observed -> scaled to a 7-day total; week 2: 4 days -> null
    w1 = weeks[("Woreda 06", date(2026, 1, 5))]
    assert (w1["rain_days_observed"], w1["rain_mm"]) == (5, 28.0)
    assert weeks[("Woreda 06", date(2026, 1, 12))]["rain_mm"] is None
    assert w1["t2m_mean_c"] == 20.0  # the implausible 999 C was dropped
    # Woreda 03 shares the grid cell, so it gets the same weather
    assert weeks[("Woreda 03", date(2026, 1, 5))]["rain_mm"] == 28.0
    assert ("Jimma Town", date(2026, 1, 5)) not in weeks  # its cell has no data


def test_weather_features_are_point_in_time_and_need_full_windows():
    t = date(2026, 6, 1)
    wx = {t - timedelta(weeks=i): (10.0 * (i + 1), 20.0) for i in range(9)}
    for y in (1, 2):
        for i in range(4, 9):
            wx[t - timedelta(weeks=52 * y + i)] = (5.0, 19.0)
    f = weather_features(wx, t)
    assert f["rain_wk"] == 10.0 and f["rain_sum4"] == 100.0  # weeks t..t-3
    assert f["rain_sum_lag4_8"] == 50 + 60 + 70 + 80 + 90
    assert f["rain_anomaly_lag4_8"] == 350.0 - 25.0
    del wx[t - timedelta(weeks=6)]
    assert weather_features(wx, t)["rain_sum_lag4_8"] is None  # gap: no partial sums


def test_forecasts_per_disease_use_weather(lake):
    from ethhealth.advanced.forecast import ForecastConfig, forecast_diseases
    from ethhealth.common.lake import BlobStore
    from ethhealth.gold.engine import GoldEngine

    weekly, wx = make_rain_driven(seed=1, woredas=6, weeks=170)
    cfg = ForecastConfig(
        diseases=["malaria", "acute_watery_diarrhoea", "measles", "cholera"],
        backtest_origins=2,
        min_training_rows=100,
    )
    feats = build_features(weekly, cfg.diseases, 4, wx)
    assert feats.filter(feats["rain_sum_lag4_8"].is_valid()).num_rows > 0
    s = config.get_settings()
    engine = GoldEngine(s)
    res = forecast_diseases(engine, BlobStore(s), cfg, feats, today=date(2026, 11, 25))
    diseases = res["summary"]["diseases"]
    assert diseases["cholera"]["detail"].startswith("no cases")
    reg = engine.read("ml/model_registry").to_pylist()
    assert {r["model_name"] for r in reg} == {
        "weekly_cases_malaria",
        "weekly_cases_acute_watery_diarrhoea",
        "weekly_cases_measles",
    }
    table = res["table"].to_pylist()
    published = {r["model_name"] for r in reg if r["published"]}
    assert {f"weekly_cases_{r['idsr_disease']}" for r in table} == published
    assert "weekly_cases_malaria" in published
