"""The ML step: features -> forecast -> Gold + Postgres. Run by the ``ml`` DAG."""

from __future__ import annotations

from datetime import date
from typing import Any

from ethhealth.advanced.features import build_features
from ethhealth.advanced.forecast import ForecastConfig, forecast_diseases
from ethhealth.common.lake import BlobStore
from ethhealth.config import Settings
from ethhealth.gold.engine import GoldEngine


def ml_config(settings: Settings) -> ForecastConfig:
    path = settings.ml_file or settings.sources_file.parent / "ml.yaml"
    return ForecastConfig.load(path) if path.exists() else ForecastConfig()


def run_ml(
    settings: Settings,
    *,
    today: date | None = None,
    force_retrain: bool = False,
    publish: bool = True,
) -> dict[str, Any]:
    engine = GoldEngine(settings)
    weekly = engine.read("gold/idsr_weekly")
    if weekly is None or weekly.num_rows == 0:
        return {"status": "skipped", "detail": "gold/idsr_weekly does not exist yet"}
    cfg = ml_config(settings)

    weather = engine.read("gold/weather_woreda_week")  # None until weather is ingested
    features = build_features(weekly, cfg.diseases, cfg.horizons, weather)
    engine.write("ml/features/woreda_week", features)

    result = forecast_diseases(
        engine, BlobStore(settings), cfg, features, today=today, force_retrain=force_retrain
    )
    engine.write("gold/forecast_weekly", result["table"])

    published = False
    if publish and settings.serving_dsn:
        from ethhealth.gold.serving import Publisher

        pub = Publisher(settings)
        try:
            pub.publish("forecast_weekly", result["table"])
            registry = engine.read("ml/model_registry")
            if registry is not None:
                pub.publish("ml_model_registry", registry)
            published = True
        finally:
            pub.close()
    return {
        "status": "success",
        "feature_rows": features.num_rows,
        "published": published,
        **result["summary"],
    }
