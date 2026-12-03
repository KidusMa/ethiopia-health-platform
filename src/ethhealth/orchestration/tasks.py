"""Units of work the orchestrator schedules.

These functions have no dependency on Airflow. The DAGs in ``dags/`` are thin wrappers
around them, so the logic can be tested without a scheduler, and swapping the orchestrator
again would not touch the ingestion code.

Each function returns a small, JSON-serialisable summary. Airflow stores it as an XCom and
shows it in the UI. Payloads are never returned, because they can contain patient data.
"""

from __future__ import annotations

from typing import Any

from ethhealth.config import get_settings, get_sources
from ethhealth.ingestion.bronze import BronzeWriter, IngestionRun


class NotConfigured(RuntimeError):
    """A source is still on placeholder settings: nothing to ingest yet (not a failure)."""


def check_dhis2_configured() -> None:
    spec, settings = get_sources().dhis2, get_settings()
    problems = []
    if spec is None:
        problems.append("no dhis2 section in conf/sources.yaml")
    else:
        if "REPLACE" in spec.root_org_unit:
            problems.append("root_org_unit is still a placeholder")
        placeholders = [d.uid for d in spec.data_sets if "REPLACE" in d.uid]
        if placeholders:
            problems.append(f"data set UIDs are placeholders: {', '.join(placeholders)}")
    if "example" in settings.dhis2_base_url:
        problems.append(f"ETHHEALTH_DHIS2_BASE_URL is a placeholder ({settings.dhis2_base_url})")
    if not (settings.dhis2_pat or (settings.dhis2_username and settings.dhis2_password)):
        problems.append("no DHIS2 credentials (ETHHEALTH_DHIS2_PAT, or username and password)")
    if problems:
        raise NotConfigured(
            "DHIS2 is not configured yet: "
            + "; ".join(problems)
            + ". Fill in conf/sources.yaml and .env, then rebuild."
        )


def summary(run: IngestionRun) -> dict[str, Any]:
    return {
        "source_system": run.source_system,
        "source_entity": run.source_entity,
        "batch_id": run.batch_id,
        "status": run.status,
        "rows_received": run.rows_received,
        "rows_inserted": run.rows_inserted,
        "window_start": run.window_start,
        "watermark": run.watermark,
    }


def _writer() -> BronzeWriter:
    return BronzeWriter(get_settings())


def run_dhis2_metadata(resource: str) -> dict[str, Any]:
    from ethhealth.cli import _dhis2_client
    from ethhealth.ingestion.dhis2 import pipeline

    check_dhis2_configured()
    spec = get_sources().dhis2
    if spec is None:
        raise RuntimeError("no dhis2 source configured in sources.yaml")
    with _dhis2_client() as client:
        return summary(pipeline.ingest_metadata(client, _writer(), spec, resource))


def run_dhis2_data_values() -> dict[str, Any]:
    from ethhealth.cli import _dhis2_client
    from ethhealth.ingestion.dhis2 import pipeline

    check_dhis2_configured()
    spec = get_sources().dhis2
    if spec is None:
        raise RuntimeError("no dhis2 source configured in sources.yaml")
    with _dhis2_client() as client:
        return summary(pipeline.ingest_data_values(client, _writer(), spec))


def run_weather() -> dict[str, Any]:
    from ethhealth.ingestion.weather.nasa_power import PowerClient, ingest_weather, load_centroids

    spec = get_sources().weather
    if spec is None:
        raise RuntimeError("no weather source configured in sources.yaml")
    centroids = load_centroids(get_settings().reference_dir / spec.centroids_file)
    client = PowerClient(spec)
    try:
        return summary(ingest_weather(client, _writer(), spec, centroids))
    finally:
        client.close()


def run_emr_table(table: str) -> dict[str, Any]:
    from ethhealth.cli import _emr_engine
    from ethhealth.ingestion.emr import pipeline

    spec = get_sources().emr
    if spec is None:
        raise RuntimeError("no emr source configured in sources.yaml")
    table_spec = next((t for t in spec.tables if t.name == table), None)
    if table_spec is None:
        raise KeyError(f"EMR table {table!r} is not in sources.yaml")
    engine = _emr_engine()
    try:
        return summary(pipeline.ingest_table(engine, _writer(), spec, table_spec))
    finally:
        engine.dispose()


# -- Silver -------------------------------------------------------------------------------


def _silver():
    from ethhealth.silver.catalog import Silver

    return Silver(get_settings(), get_sources())


def run_silver_model(name: str, *, full_refresh: bool = False) -> dict[str, Any]:
    run = _silver().run(name, full_refresh=full_refresh)
    return {
        "model": run.model,
        "run_id": run.run_id,
        "status": run.status,
        "full_refresh": run.full_refresh,
        "rows_read": run.rows_read,
        "rows_quarantined": run.rows_quarantined,
        "rows_written": run.rows_written,
        "watermark": run.watermark,
    }


def run_mpi() -> dict[str, Any]:
    return _silver().run_mpi()


# -- Gold -------------------------------------------------------------------------------------


def run_gold(groups: list[str]) -> list[dict[str, Any]]:
    """Build (and publish) the Gold models in the given groups. Fails if any model failed."""
    from ethhealth.gold.catalog import Gold

    runs = Gold(get_settings(), get_sources()).run(groups=groups)
    return Gold.summary(runs)


# -- Phase 4: ML ------------------------------------------------------------------------------


def run_ml() -> dict[str, Any]:
    from ethhealth.advanced.pipeline import run_ml as _run

    return _run(get_settings())
