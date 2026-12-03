"""Gold DAG: rebuilds the reporting tables whenever Silver changes, then publishes them.

    dimensions (dim_date, dim_facility)
        -> emr      fact_diagnosis, dim_person, idsr_weekly, idsr_alerts
        -> dhis2    hmis_values, hmis_region_monthly, hmis_indicators, reporting_completeness
        -> weather  weather_woreda_week
        -> advanced outbreak_signals, outbreak_watchlist (after emr)
        -> quality  dq_scorecard, dq_trend

Triggered by any Silver table or the MPI (Airflow assets). Models whose inputs don't exist
yet are skipped, so the DAG works before every source has data. Each Gold table is copied
to Postgres (analytics.gold) for dashboards.
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import dag, task

from ethhealth.config import get_settings, get_sources
from ethhealth.gold.catalog import gold_models
from ethhealth.orchestration import tasks
from ethhealth.orchestration.assets import MPI_ASSET, gold_asset, silver_asset
from ethhealth.silver.catalog import silver_models

TZ = pendulum.timezone("Africa/Addis_Ababa")

sources = get_sources()
models = gold_models(get_settings(), sources)
groups: dict[str, list[str]] = {}
for m in models:
    groups.setdefault(m.group, []).append(m.name)

silver_assets = [
    silver_asset(m.system, o.name)
    for m in silver_models(sources)
    for o in m.outputs
    if o.zone == "silver"
]
schedule = MPI_ASSET
for a in silver_assets:
    schedule = schedule | a


@dag(
    dag_id="gold",
    description="Gold reporting tables: surveillance, HMIS, quality; published to Postgres",
    schedule=schedule,
    start_date=pendulum.datetime(2026, 1, 1, tz=TZ),
    catchup=False,
    max_active_runs=1,
    default_args={
        "owner": "data-platform",
        "retries": 2,
        "retry_delay": timedelta(minutes=5),
        "execution_timeout": timedelta(hours=2),
    },
    tags=["gold"],
)
def gold():
    @task
    def build(group: str) -> list[dict]:
        return tasks.run_gold([group])

    def group_task(group: str):
        return build.override(
            task_id=f"gold_{group}", outlets=[gold_asset(n) for n in groups[group]]
        )(group)

    dims = group_task("common")
    marts = {g: group_task(g) for g in ("emr", "dhis2") if g in groups}
    quality = group_task("quality")
    if marts:
        dims >> list(marts.values()) >> quality
    else:
        dims >> quality
    if "weather" in groups:
        dims >> group_task("weather") >> quality  # weekly weather per woreda, for the ML step
    if "advanced" in groups and "emr" in marts:
        advanced = group_task("advanced")  # outbreak detection v2 needs idsr_weekly
        marts["emr"] >> advanced >> quality


gold()
