"""Reading Delta tables from the lake.

All reads go through delta-rs's own query engine (DataFusion via ``QueryBuilder``), not
``DeltaTable.to_pyarrow_dataset()``. The pyarrow dataset path exposes storage to pyarrow
through a Python filesystem shim. With pyarrow's background reader threads, that can deadlock
at interpreter exit (pyarrow's thread pool shutdown waits for a worker that needs the GIL),
leaving Airflow tasks and CLI commands hung *after* they finished. The query engine reads
storage natively, and it pushes column selection and filters down to the Parquet files.

Results are normalised to standard Arrow types: DataFusion returns ``string_view`` and
similar, which some pyarrow compute functions don't support.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import date, datetime

import pyarrow as pa
from deltalake import DeltaTable, QueryBuilder
from deltalake.exceptions import TableNotFoundError


def open_table(uri: str, storage_options: dict[str, str] | None = None) -> DeltaTable | None:
    try:
        return DeltaTable(uri, storage_options=storage_options)
    except TableNotFoundError:
        return None


def _plain(t: pa.DataType) -> pa.DataType:
    if pa.types.is_string_view(t) or pa.types.is_large_string(t):
        return pa.string()
    if pa.types.is_binary_view(t) or pa.types.is_large_binary(t):
        return pa.binary()
    if pa.types.is_list_view(t) or pa.types.is_large_list(t) or pa.types.is_list(t):
        return pa.list_(_plain(t.value_type))
    if pa.types.is_map(t):
        return pa.map_(_plain(t.key_type), _plain(t.item_type))
    if pa.types.is_struct(t):
        return pa.struct([pa.field(f.name, _plain(f.type), f.nullable) for f in t])
    if pa.types.is_dictionary(t):
        return _plain(t.value_type)
    return t


def plain_schema(schema: pa.Schema) -> pa.Schema:
    return pa.schema([pa.field(f.name, _plain(f.type), f.nullable) for f in schema])


def literal(value: object) -> str:
    """SQL literal for a filter value (dates, timestamps, strings, numbers)."""
    if isinstance(value, datetime):
        return f"TIMESTAMP '{value.isoformat()}'"
    if isinstance(value, date):
        return f"DATE '{value.isoformat()}'"
    if isinstance(value, (int, float)):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _select(columns: Sequence[str] | None, where: str | None) -> str:
    cols = ", ".join(f'"{c}"' for c in columns) if columns else "*"
    return f"SELECT {cols} FROM t" + (f" WHERE {where}" if where else "")


def _reader(
    table: DeltaTable, columns: Sequence[str] | None, where: str | None
) -> pa.RecordBatchReader:
    result = QueryBuilder().register("t", table).execute(_select(columns, where))
    return (
        result
        if isinstance(result, pa.RecordBatchReader)
        else pa.RecordBatchReader.from_stream(result)
    )


def iter_batches(
    table: DeltaTable, columns: Sequence[str] | None = None, where: str | None = None
) -> Iterator[pa.RecordBatch]:
    reader = _reader(table, columns, where)
    target = plain_schema(reader.schema)
    for batch in reader:
        if batch.num_rows:
            yield batch.cast(target) if batch.schema != target else batch


def read(
    table: DeltaTable | None, columns: Sequence[str] | None = None, where: str | None = None
) -> pa.Table | None:
    if table is None:
        return None
    reader = _reader(table, columns, where)
    target = plain_schema(reader.schema)
    batches = [b.cast(target) if b.schema != target else b for b in reader if b.num_rows]
    return pa.Table.from_batches(batches, schema=target)


def read_uri(
    uri: str,
    storage_options: dict[str, str] | None = None,
    columns: Sequence[str] | None = None,
    where: str | None = None,
) -> pa.Table | None:
    return read(open_table(uri, storage_options), columns, where)


class BlobStore:
    """Plain files (model artefacts) beside the Delta tables, on S3 or a local folder."""

    def __init__(self, settings) -> None:
        self.settings = settings
        self.root = settings.lake_root.rstrip("/")
        self.s3 = settings.is_object_store

    def _client(self):
        import boto3
        from botocore.config import Config

        s = self.settings
        return boto3.client(
            "s3",
            endpoint_url=s.s3_endpoint,
            region_name=s.s3_region,
            aws_access_key_id=s.s3_access_key.get_secret_value() if s.s3_access_key else None,
            aws_secret_access_key=s.s3_secret_key.get_secret_value() if s.s3_secret_key else None,
            config=Config(s3={"addressing_style": "path"}),
        )

    def _split(self, path: str) -> tuple[str, str]:
        rest = self.root.split("://", 1)[1]
        bucket, _, prefix = rest.partition("/")
        return bucket, "/".join(p for p in (prefix, path) if p)

    def put(self, path: str, data: bytes) -> str:
        if self.s3:
            bucket, key = self._split(path)
            self._client().put_object(Bucket=bucket, Key=key, Body=data)
        else:
            from pathlib import Path

            target = Path(self.root) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return f"{self.root}/{path}"

    def get(self, path: str) -> bytes:
        if self.s3:
            bucket, key = self._split(path)
            return self._client().get_object(Bucket=bucket, Key=key)["Body"].read()
        from pathlib import Path

        return (Path(self.root) / path).read_bytes()
