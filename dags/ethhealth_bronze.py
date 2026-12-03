"""Bronze ingestion DAGs, generated from ``conf/sources.yaml``.

    bronze_dhis2_metadata     daily 01:15  one task per metadata resource
    bronze_dhis2_data_values  every 6 h    incremental aggregate data values
    bronze_emr                hourly       one task per EMR table

All times are Africa/Addis_Ababa. Each task updates an Airflow asset for its Bronze table,
which triggers the Silver DAGs (``dags/ethhealth_silver.py``). Adding a table or metadata
resource to ``sources.yaml`` adds a task; no DAG code changes.

Concurrency: every Bronze table is written by exactly one task in exactly one DAG, and each
DAG has ``max_active_runs=1``. That guarantees one writer per Delta table, which matters
because delta-rs on self-hosted S3 has no distributed lock. ``catchup=False`` because incremental
windows come from the lake's run log, not from the Airflow logical date, so there is
nothing to backfill run by run.
"""

from __future__ import annotations

from datetime import timedelta

import pendulum
from airflow.exceptions import AirflowSkipException
from airflow.sdk import dag, task

from ethhealth.config import get_sources
from ethhealth.orchestration import tasks
from ethhealth.orchestration.assets import bronze_asset

TZ = pendulum.timezone("Africa/Addis_Ababa")
START = pendulum.datetime(2026, 1, 1, tz=TZ)

DEFAULT_ARGS = {
    "owner": "data-platform",
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(hours=1),
    "execution_timeout": timedelta(hours=3),
}

sources = get_sources()


if sources.dhis2 is not None:
    dhis2 = sources.dhis2

    @dag(
        dag_id="bronze_dhis2_metadata",
        description="DHIS2 metadata snapshots -> Bronze",
        schedule="15 1 * * *",
        start_date=START,
        catchup=False,
        max_active_runs=1,
        max_active_tasks=2,  # keep load on the national DHIS2 server modest
        default_args=DEFAULT_ARGS,
        tags=["bronze", "dhis2", dhis2.system_id],
    )
    def bronze_dhis2_metadata():
        @task
        def ingest_metadata(resource: str) -> dict:
            try:
                return tasks.run_dhis2_metadata(resource)
            except tasks.NotConfigured as exc:  # placeholders: skip with the reason, don't fail
                raise AirflowSkipException(str(exc)) from None

        for resource in dhis2.metadata:
            ingest_metadata.override(
                task_id=f"ingest_{resource}", outlets=[bronze_asset(dhis2.system_id, resource)]
            )(resource)

    @dag(
        dag_id="bronze_dhis2_data_values",
        description="Incremental DHIS2 aggregate data values -> Bronze",
        schedule="30 */6 * * *",
        start_date=START,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        tags=["bronze", "dhis2", dhis2.system_id],
    )
    def bronze_dhis2_data_values():
        @task(task_id="ingest_data_values", outlets=[bronze_asset(dhis2.system_id, "data_values")])
        def ingest_data_values() -> dict:
            try:
                return tasks.run_dhis2_data_values()
            except tasks.NotConfigured as exc:
                raise AirflowSkipException(str(exc)) from None

        ingest_data_values()

    bronze_dhis2_metadata()
    bronze_dhis2_data_values()


if sources.emr is not None:
    emr = sources.emr

    @dag(
        dag_id="bronze_emr",
        description=f"EMR {emr.system_id} tables -> Bronze (incremental)",
        schedule="0 * * * *",
        start_date=START,
        catchup=False,
        max_active_runs=1,
        max_active_tasks=3,  # parallel across tables, light on the EMR replica
        default_args=DEFAULT_ARGS,
        tags=["bronze", "emr", emr.system_id],
    )
    def bronze_emr():
        @task
        def ingest_table(table: str) -> dict:
            return tasks.run_emr_table(table)

        for table in emr.tables:
            ingest_table.override(
                task_id=f"ingest_{table.name}", outlets=[bronze_asset(emr.system_id, table.name)]
            )(table.name)

    bronze_emr()


if sources.weather is not None:
    wx = sources.weather

    @dag(
        dag_id="bronze_weather",
        description="Daily rainfall and temperature per woreda grid cell (NASA POWER) -> Bronze",
        schedule="17 3 * * *",
        start_date=START,
        catchup=False,
        max_active_runs=1,
        default_args=DEFAULT_ARGS,
        tags=["bronze", "weather", wx.system_id],
    )
    def bronze_weather():
        @task(task_id="ingest_weather_daily", outlets=[bronze_asset(wx.system_id, "weather_daily")])
        def ingest_weather() -> dict:
            return tasks.run_weather()

        ingest_weather()

    bronze_weather()
