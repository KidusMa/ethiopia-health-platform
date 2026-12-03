"""Bronze layer writer.

Every source entity lands in its own Delta table at ``<lake>/bronze/<system>/<entity>``,
all with the same envelope schema:

    _record_id          sha256(system | entity | canonical payload) -- identical data => same id
    _source_system      e.g. dhis2_ehmis, emr_facility_a
    _source_entity      e.g. data_values, organisationUnits, patient
    _source_key         natural key in the source, if known (Silver dedupes on it)
    _source_updated_at  source's own last-modified value, as text
    _batch_id           ingestion run that delivered the row
    _ingested_at        UTC timestamp
    _ingest_date        partition column
    _payload            the record exactly as received, as canonical JSON

Bronze is append-only and holds no business logic. Writes are idempotent at record level:
re-running an extract, or the overlapping lookback window used to catch late syncs from
offline facilities, never duplicates a byte-identical record (insert-only MERGE on
``_record_id``). A changed record gets a new ``_record_id``, so Bronze keeps the full
history of versions.

Each run is logged in ``<lake>/bronze/_ops/ingestion_runs``. The next incremental run reads
its watermark from there, so the lake is the only state store.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import TableNotFoundError

from ethhealth.common import lake
from ethhealth.config import Settings
from ethhealth.logging import get_logger

log = get_logger(__name__)

SCHEMA_VERSION = 1

BRONZE_SCHEMA = pa.schema(
    [
        ("_record_id", pa.string()),
        ("_source_system", pa.string()),
        ("_source_entity", pa.string()),
        ("_source_key", pa.string()),
        ("_source_updated_at", pa.string()),
        ("_batch_id", pa.string()),
        ("_ingested_at", pa.timestamp("us", tz="UTC")),
        ("_ingest_date", pa.date32()),
        ("_schema_version", pa.int16()),
        ("_payload", pa.string()),
    ]
)

RUNS_SCHEMA = pa.schema(
    [
        ("batch_id", pa.string()),
        ("source_system", pa.string()),
        ("source_entity", pa.string()),
        ("status", pa.string()),
        ("started_at", pa.timestamp("us", tz="UTC")),
        ("finished_at", pa.timestamp("us", tz="UTC")),
        ("window_start", pa.string()),
        ("watermark", pa.string()),
        ("rows_received", pa.int64()),
        ("rows_inserted", pa.int64()),
        ("error", pa.string()),
    ]
)


def canonical_json(record: Mapping[str, Any]) -> str:
    return json.dumps(
        record, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":")
    )


def record_id(system: str, entity: str, payload_json: str) -> str:
    h = hashlib.sha256()
    for part in (system, entity, payload_json):
        h.update(part.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


@dataclass
class IngestionRun:
    source_system: str
    source_entity: str
    batch_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    status: str = "running"
    window_start: str | None = None
    watermark: str | None = None
    rows_received: int = 0
    rows_inserted: int = 0
    error: str | None = None


class BronzeWriter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.lake_root.rstrip("/")
        self.storage_options = settings.storage_options()

    # -- paths ------------------------------------------------------------------
    def table_uri(self, system: str, entity: str) -> str:
        return f"{self.root}/bronze/{system}/{entity}"

    @property
    def runs_uri(self) -> str:
        return f"{self.root}/bronze/_ops/ingestion_runs"

    def _open(self, uri: str) -> DeltaTable | None:
        try:
            return DeltaTable(uri, storage_options=self.storage_options)
        except TableNotFoundError:
            return None

    # -- records ----------------------------------------------------------------
    def write(
        self,
        run: IngestionRun,
        records: Iterable[Mapping[str, Any]],
        *,
        key: Callable[[Mapping[str, Any]], str | None] | None = None,
        updated_at: Callable[[Mapping[str, Any]], Any] | None = None,
    ) -> int:
        """Append one chunk of raw records. Returns how many were new."""
        now = datetime.now(UTC)
        rows: dict[str, dict[str, Any]] = {}
        received = 0
        for rec in records:
            received += 1
            payload = canonical_json(rec)
            rid = record_id(run.source_system, run.source_entity, payload)
            upd = updated_at(rec) if updated_at else None
            rows[rid] = {
                "_record_id": rid,
                "_source_system": run.source_system,
                "_source_entity": run.source_entity,
                "_source_key": key(rec) if key else None,
                "_source_updated_at": None if upd is None else str(upd),
                "_batch_id": run.batch_id,
                "_ingested_at": now,
                "_ingest_date": now.date(),
                "_schema_version": SCHEMA_VERSION,
                "_payload": payload,
            }
        run.rows_received += received
        if not rows:
            return 0

        batch = pa.Table.from_pylist(list(rows.values()), schema=BRONZE_SCHEMA)
        uri = self.table_uri(run.source_system, run.source_entity)
        table = self._open(uri)
        if table is None:
            write_deltalake(
                uri, batch, partition_by=["_ingest_date"], storage_options=self.storage_options
            )
            inserted = batch.num_rows
        else:
            metrics = (
                table.merge(
                    source=batch,
                    predicate="t._record_id = s._record_id",
                    source_alias="s",
                    target_alias="t",
                )
                .when_not_matched_insert_all()
                .execute()
            )
            inserted = int(metrics.get("num_target_rows_inserted", 0))
        run.rows_inserted += inserted
        return inserted

    # -- run log ----------------------------------------------------------------
    def finish(
        self, run: IngestionRun, *, status: str = "success", error: str | None = None
    ) -> None:
        run.status, run.error = status, error
        run.finished_at = datetime.now(UTC)
        write_deltalake(
            self.runs_uri,
            pa.Table.from_pylist([asdict(run)], schema=RUNS_SCHEMA),
            mode="append",
            storage_options=self.storage_options,
        )
        log.info(
            "bronze.run_finished",
            **{
                k: v.isoformat() if isinstance(v, datetime) else v
                for k, v in asdict(run).items()
                if k != "error"
            },
            error=error,
        )

    def runs(self) -> pa.Table:
        table = self._open(self.runs_uri)
        return lake.read(table) if table else RUNS_SCHEMA.empty_table()

    def last_watermark(self, system: str, entity: str) -> str | None:
        """Highest watermark of a successful run for this entity, or ``None`` on first load."""
        runs = self.runs()
        if runs.num_rows == 0:
            return None
        mask = pc.and_(
            pc.and_(
                pc.equal(runs["source_system"], system), pc.equal(runs["source_entity"], entity)
            ),
            pc.and_(pc.equal(runs["status"], "success"), pc.is_valid(runs["watermark"])),
        )
        marks = runs.filter(mask)["watermark"]
        return pc.max(marks).as_py() if len(marks) else None

    def read(self, system: str, entity: str) -> pa.Table:
        table = self._open(self.table_uri(system, entity))
        return lake.read(table) if table else BRONZE_SCHEMA.empty_table()
