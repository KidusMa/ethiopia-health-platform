"""Partner API against a real Postgres. Needs ETHHEALTH_TEST_PG_ADMIN_DSN (skipped otherwise)."""

import os
import uuid
from datetime import date, timedelta

import pyarrow as pa
import pytest

from ethhealth import config
from ethhealth.api.app import ENDPOINTS, suppress

pytest.importorskip("fastapi")
PG = os.environ.get("ETHHEALTH_TEST_PG_ADMIN_DSN")


# -- suppression (no database) ---------------------------------------------------------------


def test_suppression_hides_small_counts_and_what_derives_from_them():
    ep = ENDPOINTS["hmis/indicators"]
    rows = suppress(
        [
            {"numerator": 3, "denominator": 40, "value": 7.5},
            {"numerator": 0, "denominator": 12, "value": 0.0},
            {"numerator": 30, "denominator": 100, "value": 30.0},
        ],
        ep,
        5,
    )
    assert rows[0] == {
        "numerator": None,
        "denominator": 40,
        "value": None,
        "numerator_suppressed": True,
        "denominator_suppressed": False,
        "value_suppressed": True,
    }
    assert rows[1]["numerator"] == 0 and not rows[1]["value_suppressed"]  # zero is not hidden
    assert rows[2]["value"] == 30.0


def test_no_patient_level_tables_exposed():
    tables = {ep.table for ep in ENDPOINTS.values()}
    assert not tables & {"fact_diagnosis", "dim_person", "hmis_values"}


# -- API with a real database ----------------------------------------------------------------


@pytest.fixture
def api(monkeypatch, capsys):
    if not PG:
        pytest.skip("set ETHHEALTH_TEST_PG_ADMIN_DSN to test the API")
    import psycopg
    from fastapi.testclient import TestClient
    from psycopg.conninfo import make_conninfo

    from ethhealth.cli import main
    from ethhealth.gold.serving import Publisher, init_serving

    db = f"api_test_{uuid.uuid4().hex[:8]}"
    env = {
        "ETHHEALTH_SERVING_ADMIN_DSN": PG,
        "ETHHEALTH_SERVING_DATABASE": db,
        "ETHHEALTH_SERVING_WRITER_PASSWORD": "w-pw-1",
        "ETHHEALTH_SERVING_ANALYST_PASSWORD": "a-pw-1",
        "ETHHEALTH_SERVING_API_PASSWORD": "api-pw-1",
        "ETHHEALTH_SERVING_DSN": make_conninfo(
            PG, user="gold_writer", password="w-pw-1", dbname=db
        ),
        "ETHHEALTH_SERVING_API_DSN": make_conninfo(
            PG, user="api_service", password="api-pw-1", dbname=db
        ),
        "ETHHEALTH_API_RATE_LIMIT_PER_MINUTE": "1000",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    config.get_settings.cache_clear()
    try:
        assert init_serving(config.get_settings())["api_role"] == "api_service"
        pub = Publisher(config.get_settings())
        pub.publish(
            "idsr_alerts",
            pa.Table.from_pylist(
                [
                    {
                        "idsr_disease": "malaria",
                        "region": "oromia",
                        "zone": "Jimma",
                        "woreda": "Seka",
                        "week_start": date(2026, 11, 9),
                        "iso_year": 2026,
                        "iso_week": 46,
                        "cases": 12,
                        "diagnoses": 14,
                        "alert_rule": "threshold",
                        "threshold": 5,
                        "cases_over_threshold": 7,
                    },
                    {
                        "idsr_disease": "cholera",
                        "region": "afar",
                        "zone": "Z1",
                        "woreda": "Asaita",
                        "week_start": date(2026, 11, 9),
                        "iso_year": 2026,
                        "iso_week": 46,
                        "cases": 2,
                        "diagnoses": 2,
                        "alert_rule": "any_case",
                        "threshold": 1,
                        "cases_over_threshold": 1,
                    },
                ]
            ),
        )
        pub.publish("dim_person", pa.Table.from_pylist([{"person_id": "P1", "sex": "F"}]))
        pub.publish(
            "idsr_weekly",
            pa.Table.from_pylist(
                [
                    {
                        "idsr_disease": "malaria",
                        "region": "oromia",
                        "zone": "Jimma",
                        "woreda": "Seka",
                        "week_start": date(2026, 11, 9) - timedelta(weeks=i),
                        "iso_year": 2026,
                        "iso_week": 46 - i,
                        "cases": c,
                        "diagnoses": c,
                        "alert_rule": "threshold",
                        "threshold": 5,
                        "alert": c >= 5,
                    }
                    for i, c in enumerate([12, 3, 0, 7])
                ]
            ),
        )
        pub.publish(
            "hmis_indicators",
            pa.Table.from_pylist(
                [
                    {
                        "indicator_id": "malaria_positivity_rate",
                        "indicator_name": "Malaria positivity rate",
                        "level": "region",
                        "area_id": "oromia",
                        "mfr_id": None,
                        "region": "oromia",
                        "period": "201701",
                        "period_type": "monthly",
                        "period_start": date(2024, 9, 11),
                        "period_end": date(2024, 10, 10),
                        "efy": 2017,
                        "numerator": 30.0,
                        "denominator": 100.0,
                        "value": 30.0,
                        "unit": "%",
                    },
                    {
                        "indicator_id": "malaria_positivity_rate",
                        "indicator_name": "Malaria positivity rate",
                        "level": "facility",
                        "area_id": "FAC9",
                        "mfr_id": None,
                        "region": "oromia",
                        "period": "201701",
                        "period_type": "monthly",
                        "period_start": date(2024, 9, 11),
                        "period_end": date(2024, 10, 10),
                        "efy": 2017,
                        "numerator": 3.0,
                        "denominator": 20.0,
                        "value": 15.0,
                        "unit": "%",
                    },
                ]
            ),
        )
        pub.close()
        main(["api-key", "create", "ephi", "--name", "EPHI"])
        key = capsys.readouterr().out.strip().splitlines()[-1]
        from ethhealth.api.app import app

        yield TestClient(app), key, db
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        config.get_settings.cache_clear()


def test_auth_required(api):
    client, key, _ = api
    assert client.get("/v1/health").status_code == 200
    assert client.get("/v1/idsr/alerts").status_code == 401
    assert client.get("/v1/idsr/alerts", headers={"X-API-Key": "eth_wrong"}).status_code == 401
    assert client.get("/v1/idsr/alerts", headers={"X-API-Key": key}).status_code == 200


def test_alerts_with_suppression_and_filters(api):
    client, key, _ = api
    h = {"X-API-Key": key}
    body = client.get("/v1/idsr/alerts", headers=h).json()
    rows = {r["idsr_disease"]: r for r in body["data"]}
    assert rows["malaria"]["cases"] == 12 and not rows["malaria"]["cases_suppressed"]
    cholera = rows["cholera"]
    assert cholera["cases"] is None and cholera["cases_suppressed"]
    assert cholera["cases_over_threshold"] is None  # derived from a suppressed count
    assert body["suppression"]["threshold"] == 5
    only = client.get("/v1/idsr/alerts", headers=h, params={"region": "oromia"}).json()
    assert [r["woreda"] for r in only["data"]] == ["Seka"]
    none = client.get("/v1/idsr/alerts", headers=h, params={"from": "2026-12-01"}).json()
    assert none["count"] == 0


def test_rejects_unknown_parameters_and_unpublished_tables(api):
    client, key, _ = api
    h = {"X-API-Key": key}
    r = client.get("/v1/idsr/alerts", headers=h, params={"person_id": "P1"})
    assert r.status_code == 400 and "allowed filters" in r.json()["detail"]
    assert client.get("/v1/forecasts", headers=h).status_code == 404


def test_csv_and_request_log(api):
    import psycopg
    from psycopg.conninfo import make_conninfo

    client, key, db = api
    r = client.get("/v1/idsr/alerts", headers={"X-API-Key": key}, params={"format": "csv"})
    assert r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines()[0].startswith("idsr_disease,region,zone,woreda")
    with psycopg.connect(make_conninfo(PG, dbname=db)) as c:
        logged = c.execute(
            "SELECT partner_id, status, rows FROM api.request_log "
            "WHERE path = '/v1/idsr/alerts' ORDER BY id"
        ).fetchall()
    assert ("ephi", 200, 2) in logged


def test_api_role_cannot_write_or_read_keys_it_should_not(api):
    import psycopg
    from psycopg.conninfo import make_conninfo

    _, _, db = api
    dsn = make_conninfo(PG, user="api_service", password="api-pw-1", dbname=db)
    with psycopg.connect(dsn) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("DELETE FROM gold.idsr_alerts")
        c.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE api.partners SET active = true")


def test_revoked_key_rejected(api):
    from ethhealth.cli import main

    client, key, _ = api
    main(["api-key", "revoke", "ephi"])
    assert client.get("/v1/idsr/alerts", headers={"X-API-Key": key}).status_code == 401


# -- FHIR ------------------------------------------------------------------------------------


def _validate(resource):
    """Check against the FHIR schema (R4B models; MeasureReport/Measure match R4 here)."""
    pytest.importorskip("fhir.resources")
    from fhir.resources.R4B.bundle import Bundle
    from fhir.resources.R4B.capabilitystatement import CapabilityStatement
    from fhir.resources.R4B.measure import Measure

    models = {"Bundle": Bundle, "Measure": Measure, "CapabilityStatement": CapabilityStatement}
    payload = {
        k: v
        for k, v in resource.items()
        if k != "fhirVersion" or resource["resourceType"] != "CapabilityStatement"
    }  # R4B expects 4.3.0
    if resource["resourceType"] == "CapabilityStatement":
        payload["fhirVersion"] = "4.3.0"
    return models[resource["resourceType"]].model_validate(payload)


def test_fhir_metadata_is_public_and_valid(api):
    client, _, _ = api
    r = client.get("/fhir/metadata")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/fhir+json")
    body = r.json()
    assert body["fhirVersion"] == "4.0.1"
    _validate(body)


def test_fhir_measures(api):
    client, key, _ = api
    h = {"X-API-Key": key}
    assert client.get("/fhir/Measure").status_code == 401
    bundle = client.get("/fhir/Measure", headers=h).json()
    _validate(bundle)
    ids = {e["resource"]["id"] for e in bundle["entry"]}
    assert ids == {"hmis-malaria-positivity-rate", "idsr-malaria-weekly-cases"}
    m = client.get("/fhir/Measure/hmis-malaria-positivity-rate", headers=h).json()
    assert m["scoring"]["coding"][0]["code"] == "proportion"
    _validate(m)
    missing = client.get("/fhir/Measure/nope", headers=h)
    assert missing.status_code == 404 and missing.json()["resourceType"] == "OperationOutcome"


def test_fhir_hmis_reports_with_masking(api):
    client, key, _ = api
    bundle = client.get(
        "/fhir/MeasureReport",
        headers={"X-API-Key": key},
        params={"measure": "hmis-malaria-positivity-rate"},
    ).json()
    _validate(bundle)
    reports = {
        e["resource"]["subject"]["identifier"]["value"]: e["resource"] for e in bundle["entry"]
    }
    region = reports["oromia"]["group"][0]
    assert [p["count"] for p in region["population"]] == [30, 100]
    assert region["measureScore"]["value"] == 30.0
    fac = reports["FAC9"]["group"][0]  # numerator 3 -> masked, and so is the rate
    assert "count" not in fac["population"][0]
    assert fac["population"][0]["extension"][0]["valueCode"] == "masked"
    assert fac["population"][1]["count"] == 20
    assert "value" not in fac["measureScore"] and fac["measureScore"]["extension"]
    assert reports["oromia"]["period"] == {"start": "2024-09-11", "end": "2024-10-10"}


def test_fhir_idsr_reports_period_paging_subject(api):
    client, key, _ = api
    h = {"X-API-Key": key}
    q = {"measure": "idsr-malaria-weekly-cases", "_count": 2}
    first = client.get("/fhir/MeasureReport", headers=h, params=q).json()
    _validate(first)
    counts = [e["resource"]["group"][0]["population"][0].get("count") for e in first["entry"]]
    assert counts == [12, None]  # 3 cases -> masked
    nxt = next(link["url"] for link in first["link"] if link["relation"] == "next")
    second = client.get(nxt, headers=h).json()
    assert [e["resource"]["group"][0]["population"][0]["count"] for e in second["entry"]] == [0, 7]
    assert not any(link["relation"] == "next" for link in second["link"])
    ranged = client.get(
        "/fhir/MeasureReport",
        headers=h,
        params={
            "measure": "idsr-malaria-weekly-cases",
            "period": ["ge2026-11-02", "le2026-11-15"],
            "subject": "oromia/Jimma/Seka",
        },
    ).json()
    assert [e["resource"]["period"]["start"] for e in ranged["entry"]] == [
        "2026-11-09",
        "2026-11-02",
    ]
    bad = client.get(
        "/fhir/MeasureReport",
        headers=h,
        params={"measure": "idsr-malaria-weekly-cases", "period": "soon"},
    )
    assert bad.status_code == 400 and bad.json()["resourceType"] == "OperationOutcome"
