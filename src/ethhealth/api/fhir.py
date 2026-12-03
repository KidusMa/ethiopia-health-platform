"""FHIR R4 (4.0.1) endpoints for partners: indicators and surveillance counts as MeasureReports.

    GET /fhir/metadata                      CapabilityStatement (no key needed)
    GET /fhir/Measure                       every measure: HMIS indicators + IDSR weekly counts
    GET /fhir/Measure/{id}
    GET /fhir/MeasureReport?measure=..      summary reports, one per area and period
        &period=ge2026-10-01&period=le2026-12-31   (ge / le / gt / lt / eq prefixes)
        &subject=<area>                    region code, DHIS2 org unit, or region/zone/woreda
        &_count=100&_offset=0              paging; Bundle.link "next" when there is more

Measures:
* ``hmis-<indicator>`` from ``conf/indicators.yaml`` (gold.hmis_indicators): proportion
  measures with numerator/denominator populations and a measureScore, or cohort counts.
  Subjects are DHIS2 facilities or regions.
* ``idsr-<disease>-weekly-cases`` (gold.idsr_weekly): weekly case counts per woreda, as the
  ``initial-population`` count.

The same key, rate limit, request log and small-count rule apply as in the JSON API. A
suppressed count or score is left out and carries the standard ``data-absent-reason``
extension with code ``masked``, so FHIR clients know it is withheld, not missing.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from ethhealth.api.common import connect, log_request, partner
from ethhealth.config import get_settings

router = APIRouter(prefix="/fhir", tags=["fhir"])

FHIR_JSON = "application/fhir+json"
POP = "http://terminology.hl7.org/CodeSystem/measure-population"
SCORING = "http://terminology.hl7.org/CodeSystem/measure-scoring"
DAR = "http://hl7.org/fhir/StructureDefinition/data-absent-reason"
MASKED = {"extension": [{"url": DAR, "valueCode": "masked"}]}
MAX_COUNT = 1000


def _fhir(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, media_type=FHIR_JSON)


def outcome(status: int, code: str, text: str) -> JSONResponse:
    return _fhir(
        {
            "resourceType": "OperationOutcome",
            "issue": [{"severity": "error", "code": code, "diagnostics": text}],
        },
        status,
    )


def fhir_id(*parts: str) -> str:
    """FHIR ids allow [A-Za-z0-9-.] up to 64 characters."""
    raw = "-".join(re.sub(r"[^A-Za-z0-9.]+", "-", str(p)).strip("-").lower() for p in parts)
    if len(raw) <= 64:
        return raw
    return raw[:47] + "-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/fhir"


def _small(v: Any, threshold: int) -> bool:
    return v is not None and 0 < v < threshold


# -- measures ---------------------------------------------------------------------------------


def _measures(conn: psycopg.Connection) -> dict[str, dict[str, Any]]:
    """Measure id -> {kind, key, title, has_denominator, unit}."""
    out: dict[str, dict[str, Any]] = {}
    for _table, query, build in (
        (
            "hmis_indicators",
            "SELECT DISTINCT indicator_id, indicator_name, unit, count(denominator) > 0 AS has_den "
            "FROM gold.hmis_indicators GROUP BY indicator_id, indicator_name, unit",
            lambda r: (
                fhir_id("hmis", r["indicator_id"]),
                {
                    "kind": "hmis",
                    "key": r["indicator_id"],
                    "title": r["indicator_name"],
                    "has_denominator": r["has_den"],
                    "unit": r["unit"],
                },
            ),
        ),
        (
            "idsr_weekly",
            "SELECT DISTINCT idsr_disease FROM gold.idsr_weekly",
            lambda r: (
                fhir_id("idsr", r["idsr_disease"], "weekly-cases"),
                {
                    "kind": "idsr",
                    "key": r["idsr_disease"],
                    "title": f"Weekly {r['idsr_disease'].replace('_', ' ')} cases (IDSR)",
                    "has_denominator": False,
                    "unit": "cases",
                },
            ),
        ),
    ):
        try:
            for r in conn.execute(query).fetchall():
                mid, meta = build(r)
                out[mid] = meta
        except psycopg.errors.UndefinedTable:
            conn.rollback()  # that table isn't published yet: no measures from it
    return out


def measure_resource(mid: str, m: dict[str, Any], base: str) -> dict[str, Any]:
    proportion = m["has_denominator"]
    pops = ["numerator", "denominator"] if proportion else ["initial-population"]
    return {
        "resourceType": "Measure",
        "id": mid,
        "url": f"{base}/Measure/{mid}",
        "name": re.sub(r"[^A-Za-z0-9]", "", m["title"].title())[:64] or mid,
        "title": m["title"],
        "status": "active",
        "scoring": {
            "coding": [{"system": SCORING, "code": "proportion" if proportion else "cohort"}]
        },
        "group": [
            {
                "population": [
                    {
                        "code": {"coding": [{"system": POP, "code": p}]},
                        "criteria": {
                            "language": "text/plain",
                            "expression": f"{p} as defined in {m['kind']} source",
                        },
                    }
                    for p in pops
                ]
            }
        ],
    }


@router.get("/metadata")
def metadata(request: Request) -> JSONResponse:
    base = _base(request)
    search = [
        {"name": n, "type": t}
        for n, t in (("measure", "reference"), ("period", "date"), ("subject", "token"))
    ]
    return _fhir(
        {
            "resourceType": "CapabilityStatement",
            "status": "active",
            "date": datetime.now(UTC).date().isoformat(),
            "kind": "instance",
            "fhirVersion": "4.0.1",
            "format": ["json"],
            "implementation": {
                "description": "Ethiopia Health Data Platform - partner FHIR API",
                "url": base,
            },
            "rest": [
                {
                    "mode": "server",
                    "security": {"description": "Send the partner key in the X-API-Key header."},
                    "resource": [
                        {
                            "type": "Measure",
                            "interaction": [{"code": "read"}, {"code": "search-type"}],
                        },
                        {
                            "type": "MeasureReport",
                            "interaction": [{"code": "search-type"}],
                            "searchParam": search,
                        },
                    ],
                }
            ],
        }
    )


@router.get("/Measure")
def list_measures(request: Request, pid: Annotated[str, Depends(partner)]) -> JSONResponse:
    base = _base(request)
    with connect() as conn:
        measures = _measures(conn)
    log_request(pid, request, 200, len(measures))
    return _fhir(
        {
            "resourceType": "Bundle",
            "type": "searchset",
            "total": len(measures),
            "entry": [
                {"fullUrl": f"{base}/Measure/{mid}", "resource": measure_resource(mid, m, base)}
                for mid, m in sorted(measures.items())
            ],
        }
    )


@router.get("/Measure/{mid}")
def read_measure(mid: str, request: Request, pid: Annotated[str, Depends(partner)]) -> JSONResponse:
    with connect() as conn:
        measures = _measures(conn)
    if mid not in measures:
        log_request(pid, request, 404, None)
        return outcome(404, "not-found", f"Measure/{mid} not found")
    log_request(pid, request, 200, 1)
    return _fhir(measure_resource(mid, measures[mid], _base(request)))


# -- measure reports ----------------------------------------------------------------------------

_PREFIX = re.compile(r"^(ge|le|gt|lt|eq)?(\d{4}-\d{2}-\d{2})$")


def parse_period(values: list[str]) -> tuple[date | None, date | None]:
    """FHIR date search on the report period: ``ge``/``gt`` -> start, ``le``/``lt`` -> end."""
    start = end = None
    for v in values:
        m = _PREFIX.match(v)
        if not m:
            raise ValueError(f"unsupported period value {v!r}; use e.g. ge2026-10-01")
        prefix, d = m[1] or "eq", date.fromisoformat(m[2])
        if prefix in ("ge", "eq"):
            start = d
        if prefix == "gt":
            start = d + timedelta(days=1)
        if prefix in ("le", "eq"):
            end = d
        if prefix == "lt":
            end = d - timedelta(days=1)
    return start, end


def _population(code: str, value: Any, threshold: int) -> dict[str, Any]:
    pop: dict[str, Any] = {"code": {"coding": [{"system": POP, "code": code}]}}
    if _small(value, threshold):
        pop.update(MASKED)
    elif value is not None:
        pop["count"] = int(value)
    return pop


def report(
    mid: str, m: dict[str, Any], row: dict[str, Any], base: str, threshold: int, now: str
) -> dict[str, Any]:
    if m["kind"] == "hmis":
        subject_system = "dhis2-org-unit" if row["level"] == "facility" else "region"
        subject, start, end = row["area_id"], row["period_start"], row["period_end"]
        hidden = _small(row["numerator"], threshold) or _small(row["denominator"], threshold)
        pops = [_population("numerator", row["numerator"], threshold)]
        if m["has_denominator"]:
            pops.append(_population("denominator", row["denominator"], threshold))
        group: dict[str, Any] = {"population": pops}
        if hidden:
            group["measureScore"] = dict(MASKED)
        elif row["value"] is not None:
            group["measureScore"] = {
                "value": float(row["value"]),
                **({"unit": m["unit"]} if m["unit"] else {}),
            }
        period_label = row["period"]
    else:
        subject_system = "woreda"
        subject = f"{row['region']}/{row['zone']}/{row['woreda']}"
        start, end = row["week_start"], row["week_start"] + timedelta(days=6)
        group = {"population": [_population("initial-population", row["cases"], threshold)]}
        period_label = start.isoformat()
    return {
        "resourceType": "MeasureReport",
        "id": fhir_id(mid, subject, period_label),
        "status": "complete",
        "type": "summary",
        "measure": f"{base}/Measure/{mid}",
        "subject": {
            "type": "Location",
            "display": subject,
            "identifier": {"system": f"{base}/sid/{subject_system}", "value": subject},
        },
        "date": now,
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "group": [group],
    }


@router.get("/MeasureReport")
def search_reports(
    request: Request,
    pid: Annotated[str, Depends(partner)],
    measure: Annotated[str, Query(description="Measure id or canonical URL")],
    period: Annotated[list[str] | None, Query(description="e.g. ge2026-10-01")] = None,
    subject: Annotated[
        str | None, Query(description="area: region, org unit or woreda path")
    ] = None,
    count: Annotated[int, Query(alias="_count", ge=1)] = 100,
    offset: Annotated[int, Query(alias="_offset", ge=0)] = 0,
) -> JSONResponse:
    base, s = _base(request), get_settings()
    mid = measure.rstrip("/").rsplit("/", 1)[-1]
    count = min(count, MAX_COUNT)
    try:
        start, end = parse_period(period or [])
    except ValueError as exc:
        log_request(pid, request, 400, None)
        return outcome(400, "invalid", str(exc))
    with connect() as conn:
        measures = _measures(conn)
        if mid not in measures:
            log_request(pid, request, 404, None)
            return outcome(404, "not-found", f"Measure/{mid} not found; see /fhir/Measure")
        m = measures[mid]
        if m["kind"] == "hmis":
            where, params = ["indicator_id = %s"], [m["key"]]
            if start:
                where.append("period_start >= %s")
                params.append(start)
            if end:
                where.append("period_end <= %s")
                params.append(end)
            if subject:
                where.append("area_id = %s")
                params.append(subject)
            sql = (
                "SELECT * FROM gold.hmis_indicators WHERE "
                + " AND ".join(where)
                + " ORDER BY period_start DESC, level, area_id LIMIT %s OFFSET %s"
            )
        else:
            where, params = ["idsr_disease = %s"], [m["key"]]
            if start:
                where.append("week_start >= %s")
                params.append(start)
            if end:
                where.append("week_start + 6 <= %s")
                params.append(end)
            if subject:
                where.append("region || '/' || zone || '/' || woreda = %s")
                params.append(subject)
            sql = (
                "SELECT * FROM gold.idsr_weekly WHERE "
                + " AND ".join(where)
                + " ORDER BY week_start DESC, region, zone, woreda LIMIT %s OFFSET %s"
            )
        rows = conn.execute(sql, [*params, count + 1, offset]).fetchall()

    more = len(rows) > count
    rows = rows[:count]
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    entries = [report(mid, m, r, base, s.api_suppression_threshold, now) for r in rows]
    links = [{"relation": "self", "url": str(request.url)}]
    if more:
        nxt = request.url.include_query_params(_offset=offset + count, _count=count)
        links.append({"relation": "next", "url": str(nxt)})
    log_request(pid, request, 200, len(entries))
    return _fhir(
        {
            "resourceType": "Bundle",
            "type": "searchset",
            "link": links,
            "entry": [
                {
                    "fullUrl": f"{base}/MeasureReport/{e['id']}",
                    "resource": e,
                    "search": {"mode": "match"},
                }
                for e in entries
            ],
        }
    )
