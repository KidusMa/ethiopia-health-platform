"""EMR database -> Bronze, incremental by an ``updated_at``-style watermark column.

Point the DSN at a read-only replica or reporting user, never at the live clinical primary.
Table and column names come from ``conf/sources.yaml`` and are resolved by schema
reflection, so no SQL is built from strings.

The filter is ``watermark >= last_watermark`` (not ``>``): rows sharing the boundary
timestamp, or committed late with it, are re-read, and the Bronze writer drops the ones it
already holds. The new watermark is the highest value *seen in the data*, never the
extractor's clock, which keeps it safe from clock skew between servers.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sqlalchemy import Engine, MetaData, Table, select

from ethhealth.config import EmrSourceSpec, EmrTableSpec
from ethhealth.ingestion.bronze import BronzeWriter, IngestionRun
from ethhealth.logging import get_logger

log = get_logger(__name__)


def _iter_chunks(
    engine: Engine, table_spec: EmrTableSpec, since: str | None, chunk_size: int
) -> Iterator[list[dict[str, Any]]]:
    table = Table(table_spec.name, MetaData(), autoload_with=engine)
    wm_col = table.c[table_spec.watermark_column]
    pk_col = table.c[table_spec.primary_key]
    stmt = select(table).order_by(wm_col, pk_col)
    if since is not None:
        stmt = stmt.where(wm_col >= since)
    with engine.connect() as conn:
        result = conn.execution_options(stream_results=True, yield_per=chunk_size).execute(stmt)
        for part in result.mappings().partitions(chunk_size):
            yield [dict(row) for row in part]


def ingest_table(
    engine: Engine, writer: BronzeWriter, spec: EmrSourceSpec, table_spec: EmrTableSpec
) -> IngestionRun:
    entity = table_spec.name
    since = writer.last_watermark(spec.system_id, entity)
    run = IngestionRun(spec.system_id, entity, window_start=since)
    high: Any = None
    try:
        for chunk in _iter_chunks(engine, table_spec, since, spec.chunk_size):
            writer.write(
                run,
                chunk,
                key=lambda r: str(r[table_spec.primary_key]),
                updated_at=lambda r: r[table_spec.watermark_column],
            )
            chunk_high = chunk[-1][table_spec.watermark_column]  # ordered by watermark
            high = chunk_high if high is None else max(high, chunk_high)
    except Exception as exc:
        writer.finish(run, status="failed", error=repr(exc))
        raise
    run.watermark = str(high) if high is not None else since
    writer.finish(run)
    return run


def ingest_all(engine: Engine, writer: BronzeWriter, spec: EmrSourceSpec) -> list[IngestionRun]:
    return [ingest_table(engine, writer, spec, t) for t in spec.tables]
