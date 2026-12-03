"""Gold engine: SQL models over Silver, materialised as Delta tables.

Each :class:`GoldModel` is either a SQL file in ``gold/sql/`` (most models) or a Python
function (calendar and facility dimensions). Its ``inputs`` map view names used in the SQL to
tables: Silver tables, earlier Gold tables or reference data. The engine reads each input
with delta-rs (only the columns it needs), registers it in an in-memory DuckDB, runs the
model and overwrites ``<lake>/gold/<name>``.

Gold tables are rebuilt in full on every run. They are aggregates and dimensions, small
compared with Silver, and a full rebuild means a fix to SQL or reference data needs no
backfill logic. If a required input doesn't exist yet (e.g. no DHIS2 data has landed),
the model is skipped, not failed.

Runs are logged to ``gold/_ops/gold_runs``.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import resources
from typing import Any, Literal

import duckdb
import pyarrow as pa
from deltalake import write_deltalake

from ethhealth.common import lake
from ethhealth.config import Settings
from ethhealth.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class TableRef:
    """Where an input comes from.

    ``path`` is relative to the lake root (``silver/emr/encounter``, ``gold/dim_date``). A
    ``loader`` builds the table in Python instead (reference data). ``optional`` inputs that
    don't exist are replaced by an empty table with ``empty_schema``.
    """

    path: str | None = None
    loader: Callable[[], pa.Table] | None = None
    optional: bool = False
    empty_schema: pa.Schema | None = None


@dataclass(frozen=True)
class GoldModel:
    name: str
    inputs: dict[str, TableRef]
    sql: str | None = None  # file name in ethhealth/gold/sql
    build: Callable[[dict[str, pa.Table]], pa.Table] | None = None
    group: str = "common"
    description: str = ""
    publish: bool = True  # copy to the serving database


@dataclass
class GoldRun:
    model: str
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: Literal["success", "skipped", "failed"] = "success"
    rows: int = 0
    seconds: float = 0.0
    detail: str | None = None
    published: bool = False


RUNS_SCHEMA = pa.schema(
    [
        ("run_id", pa.string()),
        ("model", pa.string()),
        ("status", pa.string()),
        ("rows", pa.int64()),
        ("seconds", pa.float64()),
        ("published", pa.bool_()),
        ("detail", pa.string()),
        ("finished_at", pa.timestamp("us", tz="UTC")),
    ]
)


class MissingInput(Exception):
    pass


def load_sql(name: str) -> str:
    return resources.files("ethhealth.gold").joinpath("sql", name).read_text(encoding="utf-8")


class GoldEngine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.lake_root.rstrip("/")
        self.storage_options = settings.storage_options()

    def uri(self, path: str) -> str:
        return f"{self.root}/{path}"

    def read(self, path: str) -> pa.Table | None:
        return lake.read_uri(self.uri(path), self.storage_options)

    def write(self, path: str, table: pa.Table, mode: str = "overwrite") -> None:
        write_deltalake(
            self.uri(path),
            table,
            mode=mode,
            schema_mode="overwrite" if mode == "overwrite" else None,
            storage_options=self.storage_options,
        )

    def _inputs(self, model: GoldModel) -> dict[str, pa.Table]:
        tables: dict[str, pa.Table] = {}
        for view, ref in model.inputs.items():
            table = ref.loader() if ref.loader else self.read(ref.path or "")
            if table is None:
                if not ref.optional:
                    raise MissingInput(f"{view} ({ref.path}) does not exist yet")
                table = (ref.empty_schema or pa.schema([])).empty_table()
            tables[view] = table
        return tables

    def build(self, model: GoldModel) -> pa.Table:
        tables = self._inputs(model)
        if model.build is not None:
            return model.build(tables)
        con = duckdb.connect()
        try:
            con.execute("SET TimeZone = 'UTC'")
            for view, table in tables.items():
                con.register(view, table)
            return con.sql(load_sql(model.sql or f"{model.name}.sql")).to_arrow_table()
        finally:
            con.close()

    def run(self, model: GoldModel, publisher: Any | None = None) -> GoldRun:
        run = GoldRun(model.name)
        start = time.monotonic()
        try:
            table = self.build(model)
            self.write(f"gold/{model.name}", table)
            run.rows = table.num_rows
            if publisher is not None and model.publish:
                publisher.publish(model.name, table)
                run.published = True
        except MissingInput as exc:
            run.status, run.detail = "skipped", str(exc)
        except Exception as exc:
            run.status, run.detail = "failed", repr(exc)[:1000]
            raise
        finally:
            run.seconds = round(time.monotonic() - start, 3)
            self._log(run)
        return run

    def _log(self, run: GoldRun) -> None:
        row = {
            "run_id": run.run_id,
            "model": run.model,
            "status": run.status,
            "rows": run.rows,
            "seconds": run.seconds,
            "published": run.published,
            "detail": run.detail,
            "finished_at": datetime.now(UTC),
        }
        self.write("gold/_ops/gold_runs", pa.Table.from_pylist([row], schema=RUNS_SCHEMA), "append")
        log.info(
            "gold.run_finished",
            model=run.model,
            status=run.status,
            rows=run.rows,
            seconds=run.seconds,
            published=run.published,
            detail=run.detail,
        )
