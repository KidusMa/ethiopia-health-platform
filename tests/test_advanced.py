"""Phase 4: outbreak detection v2, point-in-time features, forecasting and registry."""

from datetime import date, timedelta

import pytest

from ethhealth import config
from ethhealth.advanced import detection
from ethhealth.advanced.features import build_features
from ethhealth.advanced.forecast import ForecastConfig, _conformal, last_complete_week

from .synthetic import make

pytest.importorskip("sklearn")


# -- detection ------------------------------------------------------------------------------


def test_ears_flags_a_jump_not_a_flat_series():
    flat = detection.ears([3.0] * 20)
    assert all(v is None or v[0] == 0 for v in flat["ears_c1"])
    jump = detection.ears([3.0] * 15 + [12.0])
    z, base = jump["ears_c1"][-1]
    assert base == 3.0 and z > detection.EARS_THRESHOLD


def test_ears_needs_history():
    stats = detection.ears([1.0] * 8)
    assert stats["ears_c1"][6] is None and stats["ears_c1"][7] is not None
    assert all(v is None for v in stats["ears_c2"])  # needs 9 weeks
    assert all(v is None for v in stats["ears_c3"])


def test_historical_limits_needs_five_baseline_windows():
    week = date(2026, 11, 16)
    # 3 windows per past year (same period, 4 weeks before, 4 after): 1 year = 3 < 5
    one_year = {week - timedelta(weeks=i): 5.0 for i in range(60)}
    assert detection.historical_limits(one_year, week) is None
    two_years = {week - timedelta(weeks=i): 5.0 for i in range(115)}
    current, expected, z = detection.historical_limits(two_years, week)
    assert (current, expected, z) == (20.0, 20.0, 0.0)


@pytest.fixture
def lake_with_weekly(lake):
    from ethhealth.gold.engine import GoldEngine

    engine = GoldEngine(config.get_settings())
    engine.write("gold/idsr_weekly", make(seed=0))
    return engine


def test_watchlist_catches_surge_and_spares_normal_seasons(lake_with_weekly):
    from ethhealth.gold.catalog import Gold

    g = Gold(config.get_settings(), config.get_sources())
    runs = {r.model: r for r in g.run(groups=["advanced"], publish=False)}
    assert {r.status for r in runs.values()} == {"success"}
    wl = g.engine.read("gold/outbreak_watchlist").to_pylist()
    last_weeks = sorted({r["week_start"] for r in wl})[-4:]
    surge = {r["week_start"]: r["level"] for r in wl if r["woreda"] == "W00"}
    assert all(surge.get(w) == "alert" for w in last_weeks)  # 4x surge: alert every week
    # Normal woredas with seasonal history: false alerts stay rare (EARS alone can't alert)
    normal = [
        r for r in wl if r["woreda"] != "W00" and r["seasonal_history"] and r["level"] == "alert"
    ]
    weeks_with_history = 19 * (185 - 111)
    assert len(normal) / weeks_with_history < 0.03
    fired = next(r for r in wl if r["woreda"] == "W00" and r["week_start"] == last_weeks[-1])
    assert "historical_limits" in fired["methods_fired"]


# -- features ------------------------------------------------------------------------------


def test_features_are_point_in_time():
    weekly = make(seed=1, woredas=2, weeks=70)
    feats = {
        (r["woreda"], r["week_start"]): r
        for r in build_features(weekly, ["malaria"], 4).to_pylist()
    }
    cases = {(r["woreda"], r["week_start"]): r["cases"] for r in weekly.to_pylist()}
    w, t = "W01", max(k[1] for k in feats)
    row = feats[(w, t - timedelta(weeks=10))]
    t0 = row["week_start"]
    assert row["cases"] == cases[(w, t0)]
    assert row["lag1"] == cases[(w, t0 - timedelta(weeks=1))]
    assert row["mean4"] == sum(cases[(w, t0 - timedelta(weeks=i))] for i in range(4)) / 4
    assert row["same_week_last_year"] == cases[(w, t0 - timedelta(weeks=52))]
    assert row["target_h2"] == cases[(w, t0 + timedelta(weeks=2))]
    assert feats[(w, t)]["target_h1"] is None  # the future is unknown


def test_last_complete_week():
    assert last_complete_week(date(2026, 11, 25)) == date(2026, 11, 16)  # Wed -> Monday before last
    assert last_complete_week(date(2026, 11, 23)) == date(2026, 11, 16)  # Monday


def test_conformal_widening():
    assert _conformal([], [0.1, 0.9]) == 0.0
    assert _conformal([-1.0] * 10, [0.1, 0.9]) == 0.0  # already covered: never narrows
    assert _conformal([float(i) for i in range(100)], [0.1, 0.9]) == pytest.approx(80.2, abs=0.5)


# -- forecasting ----------------------------------------------------------------------------


def _ml_settings(tmp_path, monkeypatch, **cfg):
    import yaml

    ml = tmp_path / "ml.yaml"
    ml.write_text(yaml.safe_dump({"forecast": {"backtest_origins": 3, **cfg}}))
    monkeypatch.setenv("ETHHEALTH_ML_FILE", str(ml))
    config.get_settings.cache_clear()
    return config.get_settings()


def test_forecast_beats_baselines_and_reuses_registry(lake_with_weekly, tmp_path, monkeypatch):
    from ethhealth.advanced.pipeline import run_ml

    s = _ml_settings(tmp_path, monkeypatch)
    out = run_ml(s, today=date(2026, 11, 25), publish=False)
    res = out["diseases"]["malaria"]
    assert out["status"] == "success" and not res["reused"]
    assert res["origin_week"] == "2026-11-16" and res["woredas"] == 20
    reg = lake_with_weekly.read("ml/model_registry").to_pylist()
    assert len(reg) == 4 and all(r["published"] for r in reg), [r["reason"] for r in reg]
    for r in reg:
        assert r["mae_model"] < min(r["mae_last"], r["mae_mean4"], r["mae_seasonal"])
        assert r["interval_adjustment"] >= 0 and r["artifact"].endswith(f"h{r['horizon']}.pkl")
    fc = lake_with_weekly.read("gold/forecast_weekly").to_pylist()
    assert len(fc) == 80
    assert all(f["p10"] <= f["p50"] <= f["p90"] and f["p10"] >= 0 for f in fc)
    assert {f["forecast_week"] for f in fc} == {
        date(2026, 11, 16) + timedelta(weeks=h) for h in range(1, 5)
    }

    again = run_ml(s, today=date(2026, 11, 25), publish=False)["diseases"]["malaria"]
    assert again["reused"] and again["version"] == res["version"] and again["rows"] == 80


def test_forecast_not_published_without_history(lake, tmp_path, monkeypatch):
    from ethhealth.advanced.pipeline import run_ml
    from ethhealth.gold.engine import GoldEngine

    engine = GoldEngine(config.get_settings())
    engine.write("gold/idsr_weekly", make(seed=2, woredas=3, weeks=40))
    out = run_ml(_ml_settings(tmp_path, monkeypatch), today=date(2026, 11, 25), publish=False)
    assert out["rows"] == 0
    horizons = out["diseases"]["malaria"]["horizons"]
    assert all("insufficient history" in v for v in horizons.values())


def test_ml_skips_without_gold(lake):
    from ethhealth.advanced.pipeline import run_ml

    assert run_ml(config.get_settings(), publish=False)["status"] == "skipped"


def test_forecast_config_matches_agreed_scope():
    cfg = ForecastConfig.load(config.REPO_ROOT / "conf" / "ml.yaml")
    assert cfg.diseases == ["malaria", "acute_watery_diarrhoea", "measles"]
    assert cfg.horizons == 4 and cfg.quantiles == [0.1, 0.5, 0.9]
