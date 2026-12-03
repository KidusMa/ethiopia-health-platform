"""DHIS2 -> Bronze pipelines."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from ethhealth.config import Dhis2SourceSpec
from ethhealth.ingestion.bronze import BronzeWriter, IngestionRun
from ethhealth.ingestion.dhis2.client import Dhis2Client
from ethhealth.logging import get_logger

log = get_logger(__name__)


def _dv_key(dv: dict[str, Any]) -> str:
    return "|".join(
        str(dv.get(k, ""))
        for k in ("dataElement", "period", "orgUnit", "categoryOptionCombo", "attributeOptionCombo")
    )


def ingest_metadata(
    client: Dhis2Client, writer: BronzeWriter, spec: Dhis2SourceSpec, resource: str
) -> IngestionRun:
    """Full snapshot of a metadata resource. Unchanged objects are skipped by the writer."""
    run = IngestionRun(spec.system_id, resource)
    try:
        chunk: list[dict[str, Any]] = []
        for obj in client.iter_metadata(resource, page_size=spec.page_size):
            chunk.append(obj)
            if len(chunk) >= 5000:
                writer.write(
                    run, chunk, key=lambda o: o.get("id"), updated_at=lambda o: o.get("lastUpdated")
                )
                chunk = []
        writer.write(
            run, chunk, key=lambda o: o.get("id"), updated_at=lambda o: o.get("lastUpdated")
        )
    except Exception as exc:
        writer.finish(run, status="failed", error=repr(exc))
        raise
    writer.finish(run)
    return run


def ingest_data_values(
    client: Dhis2Client,
    writer: BronzeWriter,
    spec: Dhis2SourceSpec,
    *,
    now: datetime | None = None,
) -> IngestionRun:
    """Incremental pull of aggregate data values changed since the last successful run.

    The window restarts ``lookback_hours`` before the last watermark, because offline
    facilities sync late and DHIS2's lastUpdated reflects server receipt time. The overlap
    costs nothing: identical records are not re-inserted.
    Extraction is split by org units at ``partition_level`` (e.g. regions) so that no
    single response is national-sized.
    """
    now = now or datetime.now(UTC)
    entity = "data_values"
    previous = writer.last_watermark(spec.system_id, entity)
    if previous:
        since = datetime.fromisoformat(previous) - timedelta(hours=spec.lookback_hours)
    else:
        since = datetime.fromisoformat(spec.initial_load_from).replace(tzinfo=UTC)
    since_str = since.strftime("%Y-%m-%dT%H:%M:%S")

    run = IngestionRun(spec.system_id, entity, window_start=since_str)
    try:
        org_units = [spec.root_org_unit]
        if spec.partition_level:
            org_units = [
                ou["id"]
                for ou in client.org_units_at_level(spec.partition_level, spec.root_org_unit)
            ] or org_units
        for ds in spec.data_sets:
            for ou in org_units:
                values = client.data_values(ds.uid, ou, last_updated=since_str)
                for v in values:
                    v.setdefault("dataSet", ds.uid)
                writer.write(run, values, key=_dv_key, updated_at=lambda v: v.get("lastUpdated"))
                log.info("dhis2.chunk", data_set=ds.uid, org_unit=ou, rows=len(values))
    except Exception as exc:
        writer.finish(run, status="failed", error=repr(exc))
        raise
    # Watermark = time the extract started, so changes made during the run are re-read next time.
    run.watermark = now.isoformat()
    writer.finish(run)
    return run
