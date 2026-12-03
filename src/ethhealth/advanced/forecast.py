"""Weekly case forecasting per woreda (malaria first), with a model registry.

For each horizon h (1-4 weeks ahead) and quantile (p10, p50, p90) a gradient-boosted model
(scikit-learn ``HistGradientBoostingRegressor``, quantile loss) is trained on the feature table,
pooled across woredas. It is compared with three simple baselines that any forecast must beat:

* ``last``      next weeks = this week
* ``mean4``     next weeks = the mean of the last 4 weeks
* ``seasonal``  next weeks = the same week last year

**Rolling-origin backtest:** at each of the last N forecast dates the model is trained only on
rows whose outcome was already known on that date, then scored on that date's real outcomes.
The model's median must have a lower mean absolute error than the best baseline, or that
horizon is **not published**. The registry records why. Quantile models tend to give ranges
that are too narrow, so the p10-p90 range is widened by conformal calibration on the backtest
errors until 80% of backtest outcomes fall inside it.

Forecasts start from the last *complete* week, so a week still being reported is never used
as if it were final.

Registry: each version's models are pickled to ``ml/models/<name>/<version>/h<h>.pkl``, and
one row per horizon (training window, rows, backtest errors, decision) goes to
``ml/model_registry``. A registered version younger than ``retrain_after_days`` is reused
instead of retraining. The pickles are only ever written by this platform; never load
model files from elsewhere.
"""

from __future__ import annotations

import io
import json
import pickle
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import yaml

from ethhealth.advanced.features import FEATURES
from ethhealth.logging import get_logger

log = get_logger(__name__)


@dataclass
class ForecastConfig:
    diseases: list[str] = field(default_factory=lambda: ["malaria"])
    horizons: int = 4
    quantiles: list[float] = field(default_factory=lambda: [0.1, 0.5, 0.9])
    min_history_weeks: int = 52
    min_training_rows: int = 200
    backtest_origins: int = 6
    backtest_step_weeks: int = 4
    retrain_after_days: int = 7

    @classmethod
    def load(cls, path: Path) -> ForecastConfig:
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("forecast", {})
        return cls(**raw)


REGISTRY_SCHEMA = pa.schema(
    [
        ("model_name", pa.string()),
        ("version", pa.string()),
        ("horizon", pa.int32()),
        ("trained_at", pa.timestamp("us", tz="UTC")),
        ("train_rows", pa.int64()),
        ("train_start", pa.date32()),
        ("train_end", pa.date32()),
        ("features", pa.string()),
        ("backtest_origins", pa.int32()),
        ("mae_model", pa.float64()),
        ("mae_last", pa.float64()),
        ("mae_mean4", pa.float64()),
        ("mae_seasonal", pa.float64()),
        ("best_baseline", pa.string()),
        ("coverage_80", pa.float64()),  # raw model range, on the backtest
        ("interval_adjustment", pa.float64()),  # conformal widening of p10/p90, in cases
        ("published", pa.bool_()),
        ("reason", pa.string()),
        ("artifact", pa.string()),
    ]
)

FORECAST_SCHEMA = pa.schema(
    [
        ("idsr_disease", pa.string()),
        ("region", pa.string()),
        ("zone", pa.string()),
        ("woreda", pa.string()),
        ("origin_week", pa.date32()),
        ("forecast_week", pa.date32()),
        ("horizon", pa.int32()),
        ("p10", pa.float64()),
        ("p50", pa.float64()),
        ("p90", pa.float64()),
        ("model_name", pa.string()),
        ("model_version", pa.string()),
        ("backtest_mae", pa.float64()),
        ("baseline_mae", pa.float64()),
    ]
)


def last_complete_week(today: date) -> date:
    """Monday of the most recent week that has fully ended before ``today``."""
    this_monday = today - timedelta(days=today.weekday())
    return this_monday - timedelta(weeks=1)


def _matrix(rows: list[dict]) -> np.ndarray:
    return np.array(
        [[np.nan if r[f] is None else r[f] for f in FEATURES] for r in rows], dtype=float
    )


def _fit(rows: list[dict], h: int, quantiles: list[float]) -> dict[Any, Any]:
    """Quantile models keyed by quantile, plus ``"columns"``: the feature columns used.

    Columns with no values at all in training (e.g. weather before it is ingested) are left
    out; the same columns are then used at prediction time.
    """
    from sklearn.ensemble import HistGradientBoostingRegressor

    X = _matrix(rows)
    keep = [i for i in range(X.shape[1]) if not np.isnan(X[:, i]).all()]
    X = X[:, keep]
    y = np.array([r[f"target_h{h}"] for r in rows], dtype=float)
    models: dict[Any, Any] = {"columns": [FEATURES[i] for i in keep]}
    for q in quantiles:
        m = HistGradientBoostingRegressor(
            loss="quantile",
            quantile=q,
            max_iter=200,
            learning_rate=0.05,
            max_leaf_nodes=15,
            min_samples_leaf=20,
            random_state=0,
        )
        models[q] = m.fit(X, y)
    return models


def _predict(models: dict[Any, Any], rows: list[dict]) -> np.ndarray:
    """(n, len(quantiles)) predictions, non-negative and non-crossing."""
    cols = [FEATURES.index(c) for c in models["columns"]]
    X = _matrix(rows)[:, cols]
    quantiles = sorted(k for k in models if k != "columns")
    preds = np.column_stack([models[q].predict(X) for q in quantiles])
    return np.sort(np.clip(preds, 0, None), axis=1)


def _baselines(rows: list[dict], h: int, lookup: dict) -> dict[str, np.ndarray]:
    def seasonal(r):
        key = (
            r["idsr_disease"],
            r["region"],
            r["zone"],
            r["woreda"],
            r["week_start"] + timedelta(weeks=h - 52),
        )
        v = lookup.get(key)
        return r["mean4"] if v is None else v

    return {
        "last": np.array([r["cases"] for r in rows], dtype=float),
        "mean4": np.array([r["mean4"] for r in rows], dtype=float),
        "seasonal": np.array([seasonal(r) for r in rows], dtype=float),
    }


@dataclass
class HorizonResult:
    horizon: int
    published: bool
    reason: str
    metrics: dict[str, Any]
    models: dict[float, Any] | None = None


def _conformal(scores: list[float], quantiles: list[float]) -> float:
    """Conformalised quantile regression: widen [p_lo, p_hi] by this many cases so that the
    backtest coverage reaches the nominal level (e.g. 80% for p10-p90)."""
    if not scores:
        return 0.0
    nominal = max(quantiles) - min(quantiles)
    n = len(scores)
    level = min(1.0, nominal * (1 + 1 / n))
    return max(0.0, float(np.quantile(np.array(scores), level)))


def _known(r: dict, h: int, cutoff: date) -> bool:
    return r[f"target_h{h}"] is not None and r["week_start"] + timedelta(weeks=h) <= cutoff


def evaluate_and_train(
    rows: list[dict], h: int, cfg: ForecastConfig, cutoff: date, lookup: dict
) -> HorizonResult:
    usable = [r for r in rows if r["history_weeks"] >= cfg.min_history_weeks]
    train_all = [r for r in usable if _known(r, h, cutoff)]
    if len(train_all) < cfg.min_training_rows:
        return HorizonResult(
            h,
            False,
            f"insufficient history: {len(train_all)} training rows (need {cfg.min_training_rows})",
            {"train_rows": len(train_all)},
        )

    last_origin = cutoff - timedelta(weeks=h)
    origins = [
        last_origin - timedelta(weeks=cfg.backtest_step_weeks * k)
        for k in range(cfg.backtest_origins)
    ]
    errors: dict[str, list[float]] = {"model": [], "last": [], "mean4": [], "seasonal": []}
    covered, n_scored, used = 0, 0, 0
    conformity: list[float] = []
    for origin in origins:
        train = [r for r in usable if _known(r, h, origin)]
        test = [r for r in usable if r["week_start"] == origin and r[f"target_h{h}"] is not None]
        if len(train) < cfg.min_training_rows or not test:
            continue
        used += 1
        models = _fit(train, h, cfg.quantiles)
        pred = _predict(models, test)
        y = np.array([r[f"target_h{h}"] for r in test], dtype=float)
        median = pred[:, len(cfg.quantiles) // 2]
        errors["model"].extend(np.abs(median - y))
        for name, b in _baselines(test, h, lookup).items():
            errors[name].extend(np.abs(np.nan_to_num(b) - y))
        covered += int(((y >= pred[:, 0]) & (y <= pred[:, -1])).sum())
        conformity.extend(np.maximum(pred[:, 0] - y, y - pred[:, -1]))
        n_scored += len(y)
    if used == 0:
        return HorizonResult(
            h, False, "no backtest origin had enough training data", {"train_rows": len(train_all)}
        )

    mae = {k: float(np.mean(v)) for k, v in errors.items()}
    best = min(("last", "mean4", "seasonal"), key=lambda k: mae[k])
    metrics = {
        "train_rows": len(train_all),
        "train_start": min(r["week_start"] for r in train_all),
        "train_end": max(r["week_start"] for r in train_all),
        "backtest_origins": used,
        "mae_model": mae["model"],
        "mae_last": mae["last"],
        "mae_mean4": mae["mean4"],
        "mae_seasonal": mae["seasonal"],
        "best_baseline": best,
        "coverage_80": covered / n_scored if n_scored else None,
        "interval_adjustment": _conformal(conformity, cfg.quantiles),
    }
    if mae["model"] >= mae[best]:
        return HorizonResult(
            h,
            False,
            f"model MAE {mae['model']:.2f} did not beat baseline '{best}' MAE {mae[best]:.2f}",
            metrics,
        )
    models = _fit(train_all, h, cfg.quantiles)
    return HorizonResult(
        h, True, f"model MAE {mae['model']:.2f} < '{best}' {mae[best]:.2f}", metrics, models
    )


class Forecaster:
    def __init__(self, engine, blobs, cfg: ForecastConfig, model_name: str = "weekly_cases"):
        self.engine, self.blobs, self.cfg, self.model_name = engine, blobs, cfg, model_name

    def latest_version(self, now: datetime) -> tuple[str, list[dict]] | None:
        reg = self.engine.read("ml/model_registry")
        if reg is None or reg.num_rows == 0:
            return None
        reg = reg.filter(pc.equal(reg["model_name"], self.model_name)).to_pylist()
        if not reg:
            return None
        version = max(r["version"] for r in reg)
        rows = [r for r in reg if r["version"] == version]
        trained = rows[0]["trained_at"]
        same_features = json.loads(rows[0]["features"]) == FEATURES
        if not same_features or now - trained > timedelta(days=self.cfg.retrain_after_days):
            return None
        return version, rows

    def run(
        self, features: pa.Table, *, today: date | None = None, force_retrain: bool = False
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        cutoff = last_complete_week(today or now.date())
        rows = [r for r in features.to_pylist() if r["week_start"] <= cutoff]
        lookup = {
            (r["idsr_disease"], r["region"], r["zone"], r["woreda"], r["week_start"]): r["cases"]
            for r in rows
        }
        origin_rows = [
            r
            for r in rows
            if r["week_start"] == cutoff and r["history_weeks"] >= self.cfg.min_history_weeks
        ]

        reused = None if force_retrain else self.latest_version(now)
        results: list[HorizonResult] = []
        if reused:
            version, reg_rows = reused
            for r in reg_rows:
                models = pickle.loads(self.blobs.get(r["artifact"])) if r["published"] else None
                results.append(
                    HorizonResult(
                        r["horizon"],
                        r["published"],
                        r["reason"],
                        {
                            "mae_model": r["mae_model"],
                            "interval_adjustment": r["interval_adjustment"],
                            "best": r[f"mae_{r['best_baseline']}"] if r["best_baseline"] else None,
                        },
                        models,
                    )
                )
        else:
            version = now.strftime("%Y%m%dT%H%M%SZ")
            registry = []
            for h in range(1, self.cfg.horizons + 1):
                res = evaluate_and_train(rows, h, self.cfg, cutoff, lookup)
                results.append(res)
                artifact = None
                if res.models is not None:
                    buf = io.BytesIO()
                    pickle.dump(res.models, buf)
                    artifact = f"ml/models/{self.model_name}/{version}/h{h}.pkl"
                    self.blobs.put(artifact, buf.getvalue())
                m = res.metrics
                registry.append(
                    {
                        "model_name": self.model_name,
                        "version": version,
                        "horizon": h,
                        "trained_at": now,
                        "train_rows": m.get("train_rows"),
                        "train_start": m.get("train_start"),
                        "train_end": m.get("train_end"),
                        "features": json.dumps(FEATURES),
                        "backtest_origins": m.get("backtest_origins"),
                        "mae_model": m.get("mae_model"),
                        "mae_last": m.get("mae_last"),
                        "mae_mean4": m.get("mae_mean4"),
                        "mae_seasonal": m.get("mae_seasonal"),
                        "best_baseline": m.get("best_baseline"),
                        "coverage_80": m.get("coverage_80"),
                        "interval_adjustment": m.get("interval_adjustment"),
                        "published": res.published,
                        "reason": res.reason,
                        "artifact": artifact,
                    }
                )
                if res.metrics.get("best_baseline"):
                    res.metrics["best"] = m[f"mae_{m['best_baseline']}"]
            self.engine.write(
                "ml/model_registry",
                pa.Table.from_pylist(registry, schema=REGISTRY_SCHEMA),
                "append",
            )

        out = []
        for res in results:
            if not res.published or res.models is None or not origin_rows:
                continue
            pred = _predict(res.models, origin_rows)
            adj = res.metrics.get("interval_adjustment") or 0.0
            pred[:, 0] = np.clip(pred[:, 0] - adj, 0, None)
            pred[:, -1] = pred[:, -1] + adj
            for r, p in zip(origin_rows, pred, strict=True):
                out.append(
                    {
                        "idsr_disease": r["idsr_disease"],
                        "region": r["region"],
                        "zone": r["zone"],
                        "woreda": r["woreda"],
                        "origin_week": cutoff,
                        "forecast_week": cutoff + timedelta(weeks=res.horizon),
                        "horizon": res.horizon,
                        "p10": round(float(p[0]), 2),
                        "p50": round(float(p[len(p) // 2]), 2),
                        "p90": round(float(p[-1]), 2),
                        "model_name": self.model_name,
                        "model_version": version,
                        "backtest_mae": res.metrics.get("mae_model"),
                        "baseline_mae": res.metrics.get("best"),
                    }
                )
        table = pa.Table.from_pylist(out, schema=FORECAST_SCHEMA)
        summary = {
            "version": version,
            "reused": bool(reused),
            "origin_week": cutoff.isoformat(),
            "woredas": len(origin_rows),
            "rows": table.num_rows,
            "horizons": {res.horizon: res.reason for res in results},
        }
        log.info("ml.forecast", **{k: v for k, v in summary.items() if k != "horizons"})
        return {"table": table, "summary": summary}


def forecast_diseases(
    engine,
    blobs,
    cfg: ForecastConfig,
    features: pa.Table,
    *,
    today: date | None = None,
    force_retrain: bool = False,
) -> dict[str, Any]:
    """One model per disease (``weekly_cases_<disease>``), each with its own backtest decision.

    Diseases behave differently (malaria is seasonal, measles sporadic), so they are never
    pooled into one model. A disease whose model can't beat the baselines publishes nothing.
    """
    tables, summaries = [], {}
    for disease in cfg.diseases:
        subset = features.filter(pc.equal(features["idsr_disease"], disease))
        if subset.num_rows == 0:
            summaries[disease] = {"rows": 0, "detail": "no cases of this disease in Gold yet"}
            continue
        res = Forecaster(engine, blobs, cfg, model_name=f"weekly_cases_{disease}").run(
            subset, today=today, force_retrain=force_retrain
        )
        tables.append(res["table"])
        summaries[disease] = res["summary"]
    table = pa.concat_tables(tables) if tables else FORECAST_SCHEMA.empty_table()
    return {"table": table, "summary": {"rows": table.num_rows, "diseases": summaries}}
