"""Silver DAGs: triggered when their Bronze tables update (Airflow assets), not by a clock.

    silver_emr     patient, encounter, diagnosis (parallel) -> mpi (after patient)
    silver_dhis2   org_units -> data_values (data values need org units' MFR IDs/regions)

Trigger manually with ``{"full_refresh": true}`` to rebuild a Silver table and its quarantine
from all of Bronze, e.g. after changing a transform, a rule or the reference data.
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.sdk import Param, dag, get_current_context, task

from ethhealth.config import get_sources
from ethhealth.orchestration import tasks
from ethhealth.orchestration.assets import MPI_ASSET, bronze_asset, silver_asset
from ethhealth.silver.catalog import silver_models

TZ = pendulum.timezone("Africa/Addis_Ababa")
START = pendulum.datetime(2026, 1, 1, tz=TZ)
DEFAULT_ARGS = {
    "owner": "data-platform",
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
    "retry_exponential_backoff": True,
    "execution_timeout": timedelta(hours=3),
}
PARAMS = {"full_refresh": Param(False, type="boolean", description="Rebuild from all of Bronze")}

sources = get_sources()
models = {m.name: m for m in silver_models(sources)}


def _any(assets):
    out = assets[0]
    for a in assets[1:]:
        out = out | a
    return out


@task
def run_model(name: str) -> dict:
    full = bool(get_current_context()["params"].get("full_refresh", False))
    return tasks.run_silver_model(name, full_refresh=full)


def _model_task(name: str):
    m = models[name]
    return run_model.override(
        task_id=f"silver_{m.entity}",
        outlets=[silver_asset(m.system, o.name) for o in m.outputs if o.zone == "silver"],
    )(name)


if sources.emr is not None:
    emr = sources.emr

    @dag(
        dag_id="silver_emr",
        description=f"EMR {emr.system_id}: Bronze -> Silver, then the Master Patient Index",
        schedule=_any([bronze_asset(emr.system_id, t.name) for t in emr.tables]),
        start_date=START,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        params=PARAMS,
        tags=["silver", "emr", emr.system_id],
    )
    def silver_emr():
        names = [n for n, m in models.items() if m.system == emr.system_id]
        results = {models[n].entity: _model_task(n) for n in names}

        @task(task_id="mpi", outlets=[MPI_ASSET])
        def mpi() -> dict:
            return tasks.run_mpi()

        if "patient" in results:
            results["patient"] >> mpi()

    silver_emr()


if sources.dhis2 is not None:
    dhis2 = sources.dhis2

    @dag(
        dag_id="silver_dhis2",
        description="DHIS2: Bronze -> Silver (org units, then data values)",
        schedule=_any(
            [bronze_asset(dhis2.system_id, e) for e in ("organisationUnits", "data_values")]
        ),
        start_date=START,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        params=PARAMS,
        tags=["silver", "dhis2", dhis2.system_id],
    )
    def silver_dhis2():
        org_units = _model_task(f"{dhis2.system_id}.org_units")
        data_values = _model_task(f"{dhis2.system_id}.data_values")
        org_units >> data_values

    silver_dhis2()


if sources.weather is not None:
    wx = sources.weather

    @dag(
        dag_id="silver_weather",
        description="Weather: Bronze -> Silver (typed, plausibility-checked daily values)",
        schedule=bronze_asset(wx.system_id, "weather_daily"),
        start_date=START,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        params=PARAMS,
        tags=["silver", "weather", wx.system_id],
    )
    def silver_weather():
        _model_task(f"{wx.system_id}.weather_daily")

    silver_weather()
