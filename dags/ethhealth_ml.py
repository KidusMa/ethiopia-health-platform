"""ML DAG: features -> forecasts per disease -> publish, when Gold's weekly IDSR or weather
tables change.

The registered model is reused for ``retrain_after_days`` (conf/ml.yaml, default 7), so
forecasts refresh with every Gold update and the models retrain about once a week.
A horizon is only published if its model beat the simple baselines in the backtest.
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import dag, task

from ethhealth.orchestration import tasks
from ethhealth.orchestration.assets import gold_asset

TZ = pendulum.timezone("Africa/Addis_Ababa")


@dag(
    dag_id="ml",
    description="Weekly case forecasts per disease and woreda (with weather when available)",
    schedule=gold_asset("idsr_weekly") | gold_asset("weather_woreda_week"),
    start_date=pendulum.datetime(2026, 1, 1, tz=TZ),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "data-platform",
        "retries": 1,
        "retry_delay": timedelta(minutes=10),
        "execution_timeout": timedelta(hours=2),
    },
    tags=["ml", "phase4"],
)
def ml():
    @task(task_id="forecast", outlets=[gold_asset("forecast_weekly")])
    def forecast() -> dict:
        return tasks.run_ml()

    forecast()


ml()
