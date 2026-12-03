"""Publish Gold tables to a Postgres analytics database for dashboards and BI tools.

The lake stays the source of truth; Postgres is a fast read copy that Superset, Metabase,
Power BI, Excel or R can query with an ordinary connection.

* ``init_serving`` (``ethhealth init-serving``, idempotent): creates the ``analytics``
  database, a ``gold_writer`` role that owns schema ``gold``, and a read-only ``analyst``
  role. It runs with the Postgres admin account.
* ``Publisher.publish``: loads the table into ``gold.<name>__staging`` with COPY, then
  swaps it in within one transaction. Readers never see a half-loaded table.
"""

from __future__ import annotations

import re
from typing import Any

import psycopg
import pyarrow as pa
from psycopg import sql

from ethhealth.config import Settings
from ethhealth.logging import get_logger

log = get_logger(__name__)

SCHEMA = "gold"


def libpq_dsn(dsn: str) -> str:
    """Accept SQLAlchemy-style URLs (postgresql+psycopg://) as well as plain libpq ones."""
    return re.sub(r"^postgresql\+\w+://", "postgresql://", dsn)


def pg_type(t: pa.DataType) -> str:
    if pa.types.is_boolean(t):
        return "boolean"
    if pa.types.is_int8(t) or pa.types.is_int16(t):
        return "smallint"
    if pa.types.is_int32(t):
        return "integer"
    if pa.types.is_integer(t):
        return "bigint"
    if pa.types.is_floating(t):
        return "double precision"
    if pa.types.is_decimal(t):
        return "numeric"
    if pa.types.is_date(t):
        return "date"
    if pa.types.is_timestamp(t):
        return "timestamptz" if t.tz else "timestamp"
    if pa.types.is_list(t) or pa.types.is_large_list(t):
        return pg_type(t.value_type) + "[]"
    return "text"


class Publisher:
    def __init__(self, settings: Settings) -> None:
        if not settings.serving_dsn:
            raise RuntimeError("ETHHEALTH_SERVING_DSN is not set")
        self.conn = psycopg.connect(libpq_dsn(settings.serving_dsn.get_secret_value()))
        wanted = [settings.serving_analyst_role, settings.serving_api_role]
        rows = self.conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (wanted,)
        ).fetchall()
        self.conn.commit()
        self.reader_roles = [r[0] for r in rows]

    def close(self) -> None:
        self.conn.close()

    def publish(self, name: str, table: pa.Table) -> None:
        target = sql.Identifier(SCHEMA, name)
        staging = sql.Identifier(SCHEMA, f"{name}__staging")
        cols = sql.SQL(", ").join(
            sql.SQL("{} {}").format(sql.Identifier(f.name), sql.SQL(pg_type(f.type)))
            for f in table.schema
        )
        names = sql.SQL(", ").join(sql.Identifier(f.name) for f in table.schema)
        with self.conn.transaction(), self.conn.cursor() as cur:
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(staging))
            cur.execute(sql.SQL("CREATE TABLE {} ({})").format(staging, cols))
            with cur.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(staging, names)) as copy:
                for batch in table.to_batches(max_chunksize=10_000):
                    for row in batch.to_pylist():
                        copy.write_row([row[f.name] for f in table.schema])
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(target))
            cur.execute(
                sql.SQL("ALTER TABLE {} RENAME TO {}").format(staging, sql.Identifier(name))
            )
            for role in self.reader_roles:
                cur.execute(
                    sql.SQL("GRANT SELECT ON {} TO {}").format(target, sql.Identifier(role))
                )
            cur.execute(
                sql.SQL("COMMENT ON TABLE {} IS {}").format(
                    target, sql.Literal(f"Published from lakehouse gold/{name}")
                )
            )
        log.info("gold.published", table=f"{SCHEMA}.{name}", rows=table.num_rows)


def init_serving(settings: Settings) -> dict[str, Any]:
    """Create the analytics database, roles and schema. Safe to re-run; resyncs passwords."""
    if not settings.serving_admin_dsn:
        raise RuntimeError("ETHHEALTH_SERVING_ADMIN_DSN is not set")
    writer_pw = settings.serving_writer_password
    analyst_pw = settings.serving_analyst_password
    if not (writer_pw and analyst_pw):
        raise RuntimeError(
            "set ETHHEALTH_SERVING_WRITER_PASSWORD and ETHHEALTH_SERVING_ANALYST_PASSWORD"
        )
    db, writer, analyst = (
        settings.serving_database,
        settings.serving_writer_role,
        settings.serving_analyst_role,
    )
    admin = libpq_dsn(settings.serving_admin_dsn.get_secret_value())

    api_role, api_pw = settings.serving_api_role, settings.serving_api_password
    roles = [(writer, writer_pw), (analyst, analyst_pw)] + ([(api_role, api_pw)] if api_pw else [])
    with psycopg.connect(admin, autocommit=True) as conn:
        for role, pw in roles:
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            verb = "ALTER" if exists else "CREATE"
            conn.execute(
                sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(pw.get_secret_value())
                )
            )
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,)).fetchone():
            conn.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(db), sql.Identifier(writer)
                )
            )

    db_dsn = psycopg.conninfo.make_conninfo(admin, dbname=db)
    with psycopg.connect(db_dsn, autocommit=True) as conn:
        q = sql.SQL
        conn.execute(q("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
        conn.execute(q("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))
        conn.execute(
            q("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(db), sql.Identifier(analyst)
            )
        )
        conn.execute(
            q("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(
                sql.Identifier(SCHEMA), sql.Identifier(writer)
            )
        )
        conn.execute(
            q("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(SCHEMA), sql.Identifier(analyst)
            )
        )
        conn.execute(
            q("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(
                sql.Identifier(SCHEMA), sql.Identifier(analyst)
            )
        )
        conn.execute(
            q("ALTER ROLE {} SET default_transaction_read_only = on").format(
                sql.Identifier(analyst)
            )
        )
        # Partner API: partner keys (hashed) and the request log, owned by the writer.
        w = sql.Identifier(writer)
        conn.execute(q("CREATE SCHEMA IF NOT EXISTS api AUTHORIZATION {}").format(w))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS api.partners ("
            " partner_id text PRIMARY KEY, name text NOT NULL, key_hash text NOT NULL UNIQUE,"
            " active boolean NOT NULL DEFAULT true,"
            " created_at timestamptz NOT NULL DEFAULT now(), revoked_at timestamptz)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS api.request_log ("
            " id bigserial PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), partner_id text,"
            " path text NOT NULL, query text, status integer NOT NULL, rows integer)"
        )
        conn.execute(q("ALTER TABLE api.partners OWNER TO {}").format(w))
        conn.execute(q("ALTER TABLE api.request_log OWNER TO {}").format(w))
        if api_pw:
            r = sql.Identifier(api_role)
            conn.execute(q("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db), r))
            conn.execute(q("GRANT USAGE ON SCHEMA gold, api TO {}").format(r))
            conn.execute(q("GRANT SELECT ON ALL TABLES IN SCHEMA gold TO {}").format(r))
            conn.execute(q("GRANT SELECT ON api.partners TO {}").format(r))
            conn.execute(q("GRANT INSERT ON api.request_log TO {}").format(r))
            conn.execute(q("GRANT USAGE ON SEQUENCE api.request_log_id_seq TO {}").format(r))
    log.info("serving.ready", database=db, writer=writer, analyst=analyst)
    return {
        "database": db,
        "schema": SCHEMA,
        "writer_role": writer,
        "analyst_role": analyst,
        "api_role": api_role if api_pw else None,
    }
