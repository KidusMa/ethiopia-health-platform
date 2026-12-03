"""Partner data API: read-only access to Gold aggregates for partners.

    uvicorn ethhealth.api.app:app          (docker compose --profile api up -d)
    interactive docs at /docs, OpenAPI schema at /openapi.json

Rules:
* **Authentication**: header ``X-API-Key``. Keys are issued with ``ethhealth api-key create``;
  only their SHA-256 hash is stored, so a leaked database doesn't leak keys.
* **Aggregates only**: every endpoint maps to one fixed Gold table and a fixed column list.
  Patient-level tables (``fact_diagnosis``, ``dim_person``) are never exposed, and filters
  are whitelisted, so no request can reach other data.
* **Small-count suppression**: person counts from 1 to ``threshold - 1`` (default 1-4) are
  returned as ``null`` with ``<column>_suppressed: true``. Values computed from a suppressed
  count (e.g. an indicator's rate) are suppressed too. Zero is not suppressed.
* **Rate limit** per partner (default 120 requests/minute) and every request logged in
  ``api.request_log`` (partner, path, query, status, rows).
* Database access is through the ``api_service`` role: SELECT on Gold, INSERT on the log.

Serve it behind HTTPS (a reverse proxy such as nginx or Caddy) in production.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from psycopg import sql

from ethhealth.api.common import connect, hash_key, log_request, partner
from ethhealth.config import get_settings


@dataclass(frozen=True)
class Endpoint:
    table: str
    columns: list[str]
    filters: dict[str, str]  # query parameter -> column
    order: str
    date_column: str | None = None
    counts: list[str] = field(default_factory=list)  # person counts to suppress
    derived: list[str] = field(default_factory=list)  # suppressed when any count is
    description: str = ""


GEO = ["region", "zone", "woreda"]
ENDPOINTS: dict[str, Endpoint] = {
    "idsr/alerts": Endpoint(
        table="idsr_alerts",
        columns=[
            "idsr_disease",
            *GEO,
            "week_start",
            "iso_year",
            "iso_week",
            "cases",
            "diagnoses",
            "alert_rule",
            "threshold",
            "cases_over_threshold",
        ],
        filters={"disease": "idsr_disease", "region": "region", "woreda": "woreda"},
        order="week_start DESC, idsr_disease, region, woreda",
        date_column="week_start",
        counts=["cases", "diagnoses"],
        derived=["cases_over_threshold"],
        description="Woreda-weeks where a priority disease crossed its alert threshold.",
    ),
    "idsr/weekly": Endpoint(
        table="idsr_weekly",
        columns=[
            "idsr_disease",
            *GEO,
            "week_start",
            "iso_year",
            "iso_week",
            "cases",
            "diagnoses",
            "alert_rule",
            "threshold",
            "alert",
        ],
        filters={"disease": "idsr_disease", "region": "region", "woreda": "woreda"},
        order="week_start DESC, idsr_disease, region, woreda",
        date_column="week_start",
        counts=["cases", "diagnoses"],
        description="Weekly cases per priority disease and woreda (zero weeks included).",
    ),
    "outbreak/watchlist": Endpoint(
        table="outbreak_watchlist",
        columns=[
            "idsr_disease",
            *GEO,
            "week_start",
            "iso_year",
            "iso_week",
            "cases",
            "level",
            "phase3_alert",
            "methods_fired",
            "seasonal_history",
        ],
        filters={
            "disease": "idsr_disease",
            "region": "region",
            "woreda": "woreda",
            "level": "level",
        },
        order="week_start DESC, level, idsr_disease, region, woreda",
        date_column="week_start",
        counts=["cases"],
        description="Woreda-weeks flagged 'watch' or 'alert', with the methods that fired.",
    ),
    "forecasts": Endpoint(
        table="forecast_weekly",
        columns=[
            "idsr_disease",
            *GEO,
            "origin_week",
            "forecast_week",
            "horizon",
            "p10",
            "p50",
            "p90",
            "model_version",
            "backtest_mae",
            "baseline_mae",
        ],
        filters={"disease": "idsr_disease", "region": "region", "woreda": "woreda"},
        order="woreda, forecast_week",
        date_column="forecast_week",
        description="Cases forecast 1-4 weeks ahead per woreda, with an 80% range (p10-p90). "
        "Model estimates, not counts, so not suppressed.",
    ),
    "hmis/indicators": Endpoint(
        table="hmis_indicators",
        columns=[
            "indicator_id",
            "indicator_name",
            "level",
            "area_id",
            "region",
            "period",
            "period_type",
            "period_start",
            "period_end",
            "efy",
            "numerator",
            "denominator",
            "value",
            "unit",
        ],
        filters={
            "indicator": "indicator_id",
            "level": "level",
            "region": "region",
            "period": "period",
        },
        order="period_start DESC, indicator_id, level, area_id",
        date_column="period_start",
        counts=["numerator", "denominator"],
        derived=["value"],
        description="HMIS indicators per facility and region and period.",
    ),
    "hmis/completeness": Endpoint(
        table="reporting_completeness",
        columns=[
            "data_set",
            "period",
            "period_start",
            "period_end",
            "efy",
            "region",
            "expected_reports",
            "actual_reports",
            "completeness_pct",
        ],
        filters={"data_set": "data_set", "region": "region", "period": "period"},
        order="period_start DESC, data_set, region",
        date_column="period_start",
        description="Monthly reporting completeness (facility reports, not persons).",
    ),
}


def suppress(rows: list[dict[str, Any]], ep: Endpoint, threshold: int) -> list[dict[str, Any]]:
    for row in rows:
        hidden = False
        for col in ep.counts:
            v = row.get(col)
            small = v is not None and 0 < v < threshold
            row[f"{col}_suppressed"] = small
            if small:
                row[col] = None
                hidden = True
        for col in ep.derived:
            row[f"{col}_suppressed"] = hidden
            if hidden:
                row[col] = None
    return rows


app = FastAPI(
    title="Ethiopia Health Data Platform - Partner API",
    version="1.0",
    description=__doc__.split("Rules:")[0].strip()
    + "\n\nAggregates only. Person counts of 1-4 are suppressed.",
)


@app.get("/v1/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/endpoints", tags=["meta"])
def endpoints(_: Annotated[str, Depends(partner)]) -> dict[str, Any]:
    return {
        path: {
            "description": ep.description,
            "filters": sorted(ep.filters),
            "date_filter": ep.date_column,
            "suppressed_counts": ep.counts,
        }
        for path, ep in ENDPOINTS.items()
    }


def _query(
    ep: Endpoint,
    filters: dict[str, str],
    since: date | None,
    until: date | None,
    limit: int,
    offset: int,
) -> tuple[sql.Composed, list[Any]]:
    where, params = [], []
    for param, value in filters.items():
        where.append(sql.SQL("{} = %s").format(sql.Identifier(ep.filters[param])))
        params.append(value)
    if ep.date_column and since:
        where.append(sql.SQL("{} >= %s").format(sql.Identifier(ep.date_column)))
        params.append(since)
    if ep.date_column and until:
        where.append(sql.SQL("{} <= %s").format(sql.Identifier(ep.date_column)))
        params.append(until)
    q = sql.SQL("SELECT {} FROM {}").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in ep.columns), sql.Identifier("gold", ep.table)
    )
    if where:
        q += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(where)
    q += sql.SQL(" ORDER BY " + ep.order + " LIMIT %s OFFSET %s")  # order is a constant
    return q, [*params, limit, offset]


def _register(path: str, ep: Endpoint) -> None:
    def handler(
        request: Request,
        pid: Annotated[str, Depends(partner)],
        since: Annotated[
            date | None, Query(alias="from", description="on or after (YYYY-MM-DD)")
        ] = None,
        until: Annotated[
            date | None, Query(alias="to", description="on or before (YYYY-MM-DD)")
        ] = None,
        limit: Annotated[int, Query(ge=1)] = 1000,
        offset: Annotated[int, Query(ge=0)] = 0,
        format: Literal["json", "csv"] = "json",
    ):
        s = get_settings()
        limit = min(limit, s.api_max_rows)
        filters = {k: v for k, v in request.query_params.items() if k in ep.filters}
        unknown = (
            set(request.query_params)
            - set(ep.filters)
            - {"from", "to", "limit", "offset", "format"}
        )
        if unknown:
            log_request(pid, request, 400, None)
            raise HTTPException(
                400, f"unknown parameters {sorted(unknown)}; allowed filters: {sorted(ep.filters)}"
            )
        q, params = _query(ep, filters, since, until, limit, offset)
        try:
            with connect() as conn:
                rows = conn.execute(q, params).fetchall()
        except psycopg.errors.UndefinedTable:
            log_request(pid, request, 404, None)
            raise HTTPException(404, f"{ep.table} has not been published yet") from None
        rows = suppress([dict(r) for r in rows], ep, s.api_suppression_threshold)
        log_request(pid, request, 200, len(rows))
        if format == "csv":
            buf = io.StringIO()
            if rows:
                w = csv.DictWriter(buf, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
            return PlainTextResponse(buf.getvalue(), media_type="text/csv")
        return JSONResponse(
            {
                "data": jsonable(rows),
                "count": len(rows),
                "limit": limit,
                "offset": offset,
                "suppression": {"threshold": s.api_suppression_threshold, "columns": ep.counts},
            }
        )

    handler.__name__ = "get_" + path.replace("/", "_")
    app.get(f"/v1/{path}", tags=[path.split("/")[0]], description=ep.description)(handler)


def jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: (v.isoformat() if isinstance(v, date) else v) for k, v in r.items()} for r in rows]


for _path, _ep in ENDPOINTS.items():
    _register(_path, _ep)

from ethhealth.api.fhir import router as fhir_router  # noqa: E402  (needs the shared helpers)

app.include_router(fhir_router)

__all__ = ["ENDPOINTS", "app", "hash_key", "suppress"]
