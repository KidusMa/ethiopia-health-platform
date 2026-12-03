"""Silver engine: Bronze -> clean, typed, deduplicated, quality-checked tables.

A :class:`SilverModel` declares, for one Bronze entity:
  * ``transform(payload, meta, ctx) -> record`` -- parse and standardise one raw record
    (``meta`` holds the Bronze envelope: ``_ingested_at``, ``_source_updated_at``, ...)
  * ``rules`` -- data-quality rules on the record (key columns are always ``not_null``)
  * ``outputs`` -- one or more Silver tables, each with a key and a ``select(record)``
    that picks its columns. One Bronze record can feed a pseudonymised analyst table and
    a restricted identity table.

On each run the engine:
  1. reads only Bronze rows ingested after the model's last watermark, batch by batch;
  2. transforms them and evaluates the rules -- failures go to quarantine with the raw payload;
  3. keeps the newest version per key, then MERGEs into each output: newer versions
     update, new keys insert, and an older version arriving late never overwrites a newer one;
  4. logs the run (``silver/_ops/silver_runs``) and the per-rule counts
     (``silver/_ops/dq_results``).

Zones (map them to separate bucket policies):
  ``silver/``            pseudonymised, for analysts and Gold
  ``silver_restricted/`` identifiable data (MPI identity, quarantine with raw payloads);
                         platform service accounts and data stewards only
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import pyarrow as pa
import pyarrow.compute as pc
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import TableNotFoundError

from ethhealth.common import lake
from ethhealth.config import Settings
from ethhealth.logging import get_logger
from ethhealth.silver.quality import Rule, RuleSet, not_null

log = get_logger(__name__)

Zone = Literal["silver", "silver_restricted"]


class SilverConfigError(RuntimeError):
    """Raised by a transform for a problem with configuration rather than with the record
    (e.g. no pseudonymisation key). Fails the whole run; the record is not quarantined."""


LINEAGE_FIELDS = [
    pa.field("_source_record_id", pa.string()),
    pa.field("_source_batch_id", pa.string()),
    pa.field("_source_ingested_at", pa.timestamp("us", tz="UTC")),
    pa.field("_source_updated_at", pa.string()),
    pa.field("_silver_run_id", pa.string()),
    pa.field("_silver_processed_at", pa.timestamp("us", tz="UTC")),
    pa.field("_dq_warnings", pa.list_(pa.string())),
]

QUARANTINE_SCHEMA = pa.schema(
    [
        ("model", pa.string()),
        ("silver_run_id", pa.string()),
        ("quarantined_at", pa.timestamp("us", tz="UTC")),
        ("failed_rules", pa.list_(pa.string())),
        ("error_detail", pa.string()),
        ("_source_record_id", pa.string()),
        ("_source_key", pa.string()),
        ("_source_batch_id", pa.string()),
        ("_source_ingested_at", pa.timestamp("us", tz="UTC")),
        ("_payload", pa.string()),
    ]
)

RUNS_SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("model", pa.string()),
        ("status", pa.string()),
        ("full_refresh", pa.bool_()),
        ("started_at", pa.timestamp("us", tz="UTC")),
        ("finished_at", pa.timestamp("us", tz="UTC")),
        ("watermark", pa.string()),
        ("rows_read", pa.int64()),
        ("rows_quarantined", pa.int64()),
        ("rows_written", pa.string()),  # JSON {output: n}
        ("error", pa.string()),
    ]
)

DQ_SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("model", pa.string()),
        ("evaluated_at", pa.timestamp("us", tz="UTC")),
        ("rule", pa.string()),
        ("severity", pa.string()),
        ("description", pa.string()),
        ("checked", pa.int64()),
        ("failed", pa.int64()),
    ]
)


@dataclass(frozen=True)
class Output:
    name: str
    schema: pa.Schema  # business columns; lineage columns are added by the engine
    key: list[str]
    select: Callable[[Mapping[str, Any]], dict[str, Any] | None]
    zone: Zone = "silver"
    partition_by: list[str] = field(default_factory=list)

    @property
    def full_schema(self) -> pa.Schema:
        return pa.schema([*self.schema, *LINEAGE_FIELDS])


@dataclass(frozen=True)
class SilverModel:
    name: str  # e.g. "emr.patient"
    system: str  # Bronze source system
    entity: str  # Bronze entity
    transform: Callable[[dict[str, Any], dict[str, Any], Any], dict[str, Any]]  # payload, meta, ctx
    outputs: list[Output]
    rules: list[Rule] = field(default_factory=list)
    prepare: Callable[[list[dict[str, Any]], Any], None] | None = None
    description: str = ""


@dataclass
class SilverRun:
    model: str
    full_refresh: bool = False
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    status: str = "running"
    watermark: str | None = None
    rows_read: int = 0
    rows_quarantined: int = 0
    rows_written: dict[str, int] = field(default_factory=dict)
    error: str | None = None


class SilverEngine:
    def __init__(self, settings: Settings, *, flush_rows: int = 50_000) -> None:
        self.settings = settings
        self.root = settings.lake_root.rstrip("/")
        self.storage_options = settings.storage_options()
        self.flush_rows = flush_rows

    # -- paths --------------------------------------------------------------------
    def bronze_uri(self, system: str, entity: str) -> str:
        return f"{self.root}/bronze/{system}/{entity}"

    def output_uri(self, model: SilverModel, output: Output) -> str:
        return f"{self.root}/{output.zone}/{model.system}/{output.name}"

    def quarantine_uri(self, model: SilverModel) -> str:
        return f"{self.root}/silver_restricted/_quarantine/{model.system}/{model.entity}"

    @property
    def runs_uri(self) -> str:
        return f"{self.root}/silver/_ops/silver_runs"

    @property
    def dq_uri(self) -> str:
        return f"{self.root}/silver/_ops/dq_results"

    def table(self, uri: str) -> DeltaTable | None:
        try:
            return DeltaTable(uri, storage_options=self.storage_options)
        except TableNotFoundError:
            return None

    def read(self, uri: str, columns: list[str] | None = None) -> pa.Table | None:
        t = self.table(uri)
        return lake.read(t, columns)

    def read_output(self, zone: Zone, system: str, name: str) -> pa.Table | None:
        return self.read(f"{self.root}/{zone}/{system}/{name}")

    # -- watermark ------------------------------------------------------------------
    def last_watermark(self, model: str) -> datetime | None:
        runs = self.read(self.runs_uri)
        if runs is None or runs.num_rows == 0:
            return None
        mask = pc.and_(pc.equal(runs["model"], model), pc.equal(runs["status"], "success"))
        marks = [m for m in runs.filter(mask)["watermark"].to_pylist() if m]
        return datetime.fromisoformat(max(marks)) if marks else None

    # -- run ------------------------------------------------------------------------
    def run(self, model: SilverModel, ctx: Any, *, full_refresh: bool = False) -> SilverRun:
        run = SilverRun(model.name, full_refresh=full_refresh)
        rules = RuleSet(self._rules(model))
        try:
            self._process(model, ctx, run, rules)
        except Exception as exc:
            self._finish(run, rules, status="failed", error=repr(exc))
            raise
        self._finish(run, rules)
        return run

    def _rules(self, model: SilverModel) -> list[Rule]:
        rules = list(model.rules)
        names = {r.name for r in rules}
        for out in model.outputs:
            for k in out.key:
                r = not_null(k)
                if r.name not in names:
                    rules.insert(0, r)
                    names.add(r.name)
        return rules

    def _bronze_batches(self, model: SilverModel, since: datetime | None):
        table = self.table(self.bronze_uri(model.system, model.entity))
        if table is None:
            return
        where = None
        if since is not None:  # partition pruning on _ingest_date, then the exact watermark
            where = (
                f'"_ingest_date" >= {lake.literal(since.date())} '
                f'AND "_ingested_at" > {lake.literal(since)}'
            )
        cols = [
            "_record_id",
            "_source_key",
            "_source_updated_at",
            "_batch_id",
            "_ingested_at",
            "_payload",
        ]
        pending: list[dict] = []
        for batch in lake.iter_batches(table, cols, where):
            pending.extend(batch.to_pylist())
            if len(pending) >= 10_000:
                yield pending
                pending = []
        if pending:
            yield pending

    def _process(self, model: SilverModel, ctx: Any, run: SilverRun, rules: RuleSet) -> None:
        since = None if run.full_refresh else self.last_watermark(model.name)
        high = since
        pending: dict[str, dict[tuple, dict[str, Any]]] = {o.name: {} for o in model.outputs}
        quarantine: list[dict[str, Any]] = []
        first_flush = {o.name: run.full_refresh for o in model.outputs}
        first_quarantine = [run.full_refresh]
        processed_at = datetime.now(UTC)

        def flush() -> None:
            for out in model.outputs:
                rows = list(pending[out.name].values())
                if rows or first_flush[out.name]:
                    n = self._merge(model, out, rows, overwrite=first_flush[out.name])
                    run.rows_written[out.name] = run.rows_written.get(out.name, 0) + n
                    first_flush[out.name] = False
                pending[out.name].clear()
            if quarantine or first_quarantine[0]:
                self._write(
                    self.quarantine_uri(model),
                    pa.Table.from_pylist(quarantine, schema=QUARANTINE_SCHEMA),
                    "overwrite" if first_quarantine[0] else "append",
                )
                first_quarantine[0] = False
                quarantine.clear()

        for rows in self._bronze_batches(model, since):
            payloads = [json.loads(r["_payload"]) for r in rows]
            if model.prepare:
                model.prepare(payloads, ctx)
            for meta, payload in zip(rows, payloads, strict=True):
                run.rows_read += 1
                ing = meta["_ingested_at"]
                high = ing if high is None or ing > high else high
                q = {
                    "model": model.name,
                    "silver_run_id": run.run_id,
                    "quarantined_at": processed_at,
                    "_source_record_id": meta["_record_id"],
                    "_source_key": meta["_source_key"],
                    "_source_batch_id": meta["_batch_id"],
                    "_source_ingested_at": ing,
                    "_payload": meta["_payload"],
                }
                try:
                    record = model.transform(payload, meta, ctx)
                except SilverConfigError:
                    raise
                except Exception as exc:
                    quarantine.append(
                        {**q, "failed_rules": ["transform_error"], "error_detail": repr(exc)[:500]}
                    )
                    run.rows_quarantined += 1
                    continue
                ev = rules.evaluate(record)
                if not ev.passed:
                    quarantine.append({**q, "failed_rules": ev.errors, "error_detail": None})
                    run.rows_quarantined += 1
                    continue
                lineage = {
                    "_source_record_id": meta["_record_id"],
                    "_source_batch_id": meta["_batch_id"],
                    "_source_ingested_at": ing,
                    "_source_updated_at": meta["_source_updated_at"],
                    "_silver_run_id": run.run_id,
                    "_silver_processed_at": processed_at,
                    "_dq_warnings": ev.warnings,
                }
                for out in model.outputs:
                    row = out.select(record)
                    if row is None:
                        continue
                    row.update(lineage)
                    key = tuple(row[k] for k in out.key)
                    current = pending[out.name].get(key)
                    if current is None or _version(row) >= _version(current):
                        pending[out.name][key] = row
            if max((len(p) for p in pending.values()), default=0) >= self.flush_rows:
                flush()
        flush()
        run.watermark = high.isoformat() if high else None

    def _merge(
        self, model: SilverModel, out: Output, rows: list[dict[str, Any]], *, overwrite: bool
    ) -> int:
        uri = self.output_uri(model, out)
        data = pa.Table.from_pylist(rows, schema=out.full_schema)
        table = None if overwrite else self.table(uri)
        if table is None:
            self._write(uri, data, "overwrite", partition_by=out.partition_by or None)
            return data.num_rows
        if not rows:
            return 0
        predicate = " AND ".join(f"t.{k} = s.{k}" for k in out.key)
        metrics = (
            table.merge(source=data, predicate=predicate, source_alias="s", target_alias="t")
            .when_matched_update_all(predicate="s._source_ingested_at >= t._source_ingested_at")
            .when_not_matched_insert_all()
            .execute()
        )
        return int(metrics.get("num_target_rows_inserted", 0)) + int(
            metrics.get("num_target_rows_updated", 0)
        )

    def _write(self, uri: str, data: pa.Table, mode: str, partition_by: list[str] | None = None):
        write_deltalake(
            uri,
            data,
            mode=mode,
            partition_by=partition_by,
            schema_mode="overwrite" if mode == "overwrite" else None,
            storage_options=self.storage_options,
        )

    def _finish(
        self, run: SilverRun, rules: RuleSet, *, status: str = "success", error: str | None = None
    ) -> None:
        run.status, run.error, run.finished_at = status, error, datetime.now(UTC)
        row = {
            "run_id": run.run_id,
            "model": run.model,
            "status": status,
            "full_refresh": run.full_refresh,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "watermark": run.watermark,
            "rows_read": run.rows_read,
            "rows_quarantined": run.rows_quarantined,
            "rows_written": json.dumps(run.rows_written),
            "error": error,
        }
        self._write(self.runs_uri, pa.Table.from_pylist([row], schema=RUNS_SCHEMA), "append")
        dq = [
            {"run_id": run.run_id, "model": run.model, "evaluated_at": run.finished_at, **r}
            for r in rules.results()
        ]
        if dq:
            self._write(self.dq_uri, pa.Table.from_pylist(dq, schema=DQ_SCHEMA), "append")
        log.info(
            "silver.run_finished",
            model=run.model,
            status=status,
            rows_read=run.rows_read,
            rows_quarantined=run.rows_quarantined,
            rows_written=run.rows_written,
            watermark=run.watermark,
            error=error,
        )


def _version(row: Mapping[str, Any]) -> tuple:
    return (row["_source_ingested_at"], row["_source_updated_at"] or "")
