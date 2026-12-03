"""Gold end-to-end: Bronze -> Silver -> Gold, plus publishing to a real Postgres if available.

Set ETHHEALTH_TEST_PG_ADMIN_DSN (e.g. postgresql://admin:pw@127.0.0.1:5432/postgres) to run
the serving tests; they are skipped otherwise.
"""

import os
from datetime import date, timedelta

import pytest

from ethhealth import config

EMR, DHIS2 = "emr_facility_a", "dhis2_ehmis"
MONDAY = date(2024, 8, 5)


def _emr_rows():
    patients, encounters, diagnoses = [], [], []
    eid = 0
    for week in range(10):
        for i in range(2 if week < 9 else 12):  # malaria: 2/week, then a spike to 12
            pid = len(patients) + 1
            patients.append(
                dict(
                    patient_id=pid,
                    first_name=f"Name{pid}",
                    father_name=f"F{pid}",
                    sex="F" if pid % 2 else "M",
                    date_of_birth="1990-13-02" if pid == 1 else f"{1950 + pid}-13-02",
                )
            )
            eid += 1
            encounters.append(
                dict(
                    encounter_id=eid,
                    patient_id=pid,
                    facility_name="Kality H/C",
                    encounter_date=(MONDAY + timedelta(weeks=week, days=i % 5)).isoformat(),
                )
            )
            diagnoses.append(dict(diagnosis_id=eid, encounter_id=eid, code="B54"))
    # the same person seen twice in the spike week counts as one case
    eid += 1
    encounters.append(
        dict(
            encounter_id=eid,
            patient_id=len(patients),
            facility_name="Kality H/C",
            encounter_date=(MONDAY + timedelta(weeks=9, days=4)).isoformat(),
        )
    )
    diagnoses.append(dict(diagnosis_id=eid, encounter_id=eid, code="malaria"))
    # one cholera case elsewhere: any case alerts
    eid += 1
    encounters.append(
        dict(
            encounter_id=eid,
            patient_id=1,
            facility_name="Bole H/C",
            encounter_date=(MONDAY + timedelta(weeks=9)).isoformat(),
        )
    )
    diagnoses.append(dict(diagnosis_id=eid, encounter_id=eid, code="A00.1"))
    return patients, encounters, diagnoses


ORG_UNITS = [
    {"id": "ET", "name": "Ethiopia", "level": 1, "path": "/ET"},
    {"id": "AA", "name": "Addis Ababa", "level": 2, "path": "/ET/AA"},
    {"id": "AKZ", "name": "Akaki Kality", "level": 3, "path": "/ET/AA/AKZ"},
    {"id": "W06", "name": "Woreda 06", "level": 4, "path": "/ET/AA/AKZ/W06"},
    {"id": "FAC1", "name": "Kality H/C", "level": 5, "path": "/ET/AA/AKZ/W06/FAC1"},
    {"id": "FAC2", "name": "Bole Health Center", "level": 5, "path": "/ET/AA/BL/W03/FAC2"},
    {
        "id": "FAC3",
        "name": "Closed HP",
        "level": 5,
        "path": "/ET/AA/BL/W03/FAC3",
        "openingDate": "2000-01-01",
        "closedDate": "2020-01-01",
    },
]


def _dv(ou, period, de, value, coc="C"):
    return {
        "dataSet": "DS1",
        "dataElement": de,
        "period": period,
        "orgUnit": ou,
        "categoryOptionCombo": coc,
        "attributeOptionCombo": "A",
        "value": str(value),
    }


DATA_VALUES = [
    _dv("FAC1", "201701", "MAL_POS", 30),
    _dv("FAC1", "201701", "MAL_TESTED", 100),
    _dv("FAC2", "201701", "MAL_POS", 10),
    _dv("FAC2", "201701", "MAL_TESTED", 50),
    _dv("FAC1", "201702", "MAL_POS", 45),
    _dv("FAC1", "201702", "MAL_TESTED", 90),
    _dv("FAC1", "201702", "PENTA1", 20),
    _dv("FAC1", "201702", "PENTA3", 15),
    _dv("FAC1", "201702", "MAL_TESTED", 0, coc="OTHER"),
]

INDICATORS = """
indicators:
  - id: malaria_positivity_rate
    name: Malaria positivity rate
    numerator: [MAL_POS]
    denominator: [MAL_TESTED]
    multiplier: 100
    unit: "%"
  - id: penta_dropout
    name: Penta1-3 dropout
    numerator: [PENTA1, {data_element: PENTA3, sign: -1}]
    denominator: [PENTA1]
    multiplier: 100
  - id: tested_count
    name: Malaria tests
    numerator: [{data_element: MAL_TESTED, category_option_combo: C}]
"""


@pytest.fixture
def gold(land, silver, tmp_path, monkeypatch):
    ind = tmp_path / "indicators.yaml"
    ind.write_text(INDICATORS)
    monkeypatch.setenv("ETHHEALTH_INDICATORS_FILE", str(ind))
    config.get_settings.cache_clear()
    patients, encounters, diagnoses = _emr_rows()
    land(EMR, "patient", patients, "patient_id")
    land(EMR, "encounter", encounters, "encounter_id")
    land(EMR, "diagnosis", diagnoses, "diagnosis_id")
    land(DHIS2, "organisationUnits", ORG_UNITS, "id")
    land(DHIS2, "data_values", DATA_VALUES, "orgUnit")
    for m in silver.models:
        silver.run(m)
    silver.run_mpi()
    from ethhealth.gold.catalog import Gold

    g = Gold(config.get_settings(), config.get_sources())
    runs = {r.model: r for r in g.run(publish=False)}
    return g, runs


def _rows(g, name):
    return g.engine.read(f"gold/{name}").to_pylist()


def test_all_models_build(gold):
    _, runs = gold
    # Weather needs the NASA POWER ingestion, which this test doesn't run: skipped, not failed.
    assert runs["weather_woreda_week"].status == "skipped"
    others = {n: r for n, r in runs.items() if n != "weather_woreda_week"}
    assert {r.status for r in others.values()} == {"success"}, {
        n: r.detail for n, r in others.items() if r.status != "success"
    }


def test_dim_date_has_both_calendars(gold):
    g, _ = gold
    d = {r["date"]: r for r in _rows(g, "dim_date")}
    ny = d[date(2024, 9, 11)]  # Ethiopian New Year 2017
    assert (ny["ec_year"], ny["ec_month"], ny["ec_day"], ny["ec_month_name"]) == (
        2017,
        1,
        1,
        "Meskerem",
    )
    assert ny["efy"] == 2017 and ny["efy_quarter"] == 1 and ny["week_start"] == date(2024, 9, 9)
    hamle1 = d[date(2024, 7, 8)]
    assert (hamle1["ec_month_name"], hamle1["efy"]) == ("Hamle", 2017)
    assert d[date(2024, 9, 10)]["ec_month_name"] == "Pagume"


def test_fact_diagnosis_age_band_and_facility(gold):
    g, _ = gold
    facts = _rows(g, "fact_diagnosis")
    first = next(f for f in facts if f["diagnosis_id"] == "1")
    # DOB 2 Pagume 1990 EC = 7 Sep 1998: aged 25 on 5 Aug 2024
    assert (first["age_years"], first["age_band"]) == (25, "15-29")
    assert (first["mfr_id"], first["woreda"], first["region"]) == (
        "MFR-SAMPLE-0002",
        "Woreda 06",
        "addis_ababa",
    )
    assert first["person_id"].startswith("P") and first["idsr_disease"] == "malaria"


def test_idsr_alerts(gold):
    g, _ = gold
    alerts = {(a["idsr_disease"], a["woreda"]): a for a in _rows(g, "idsr_alerts")}
    assert set(alerts) == {("malaria", "Woreda 06"), ("cholera", "Woreda 03")}
    mal = alerts[("malaria", "Woreda 06")]
    assert mal["cases"] == 12  # 13 diagnoses, but one person seen twice
    assert (
        mal["threshold"] == 5 and mal["baseline_mean"] == 2.0 and mal["alert_rule"] == "threshold"
    )
    assert alerts[("cholera", "Woreda 03")]["alert_rule"] == "any_case"
    weekly = [w for w in _rows(g, "idsr_weekly") if w["idsr_disease"] == "malaria"]
    assert sum(w["alert"] for w in weekly) == 1 and len(weekly) == 18  # 8 lead-in + 10 weeks


def test_hmis_indicators(gold):
    g, _ = gold
    ind = {
        (r["indicator_id"], r["level"], r["area_id"], r["period"]): r
        for r in _rows(g, "hmis_indicators")
    }
    assert ind[("malaria_positivity_rate", "facility", "FAC1", "201701")]["value"] == 30.0
    assert ind[("malaria_positivity_rate", "region", "addis_ababa", "201701")]["value"] == 26.67
    assert ind[("penta_dropout", "facility", "FAC1", "201702")]["value"] == 25.0
    assert ind[("tested_count", "facility", "FAC1", "201702")]["value"] == 90.0  # one coc only
    feb = ind[("malaria_positivity_rate", "facility", "FAC1", "201702")]
    assert feb["denominator"] == 90.0 and feb["period_start"] == date(2024, 10, 11)


def test_reporting_completeness(gold):
    g, _ = gold
    comp = {r["period"]: r for r in _rows(g, "reporting_completeness")}
    # FAC3 closed in 2020, so it is not expected; FAC1 + FAC2 are.
    assert (comp["201701"]["expected_reports"], comp["201701"]["actual_reports"]) == (2, 2)
    assert comp["201702"]["completeness_pct"] == 50.0


def test_dim_person_and_dq(gold):
    g, _ = gold
    people = _rows(g, "dim_person")
    assert len(people) == 30
    assert max(p["encounters"] for p in people) == 2
    assert not {"given_name", "father_name", "phone_e164", "mrn"} & set(people[0])
    score = _rows(g, "dq_scorecard")
    assert {r["model"] for r in score} >= {f"{EMR}.patient", f"{DHIS2}.data_values"}
    assert all(0 <= r["pass_rate_pct"] <= 100 for r in score if r["pass_rate_pct"] is not None)


def test_missing_inputs_skip_not_fail(lake):
    from ethhealth.gold.catalog import Gold

    runs = {
        r.model: r for r in Gold(config.get_settings(), config.get_sources()).run(publish=False)
    }
    assert runs["dim_date"].status == "success"
    assert (
        runs["fact_diagnosis"].status == "skipped"
        and "does not exist" in runs["fact_diagnosis"].detail
    )
    assert runs["hmis_values"].status == "skipped"


# -- serving (real Postgres) --------------------------------------------------------------------

PG = os.environ.get("ETHHEALTH_TEST_PG_ADMIN_DSN")


@pytest.mark.skipif(not PG, reason="set ETHHEALTH_TEST_PG_ADMIN_DSN to test publishing")
def test_publish_to_postgres(gold, monkeypatch):
    import uuid

    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    from ethhealth.gold.catalog import Gold
    from ethhealth.gold.serving import init_serving

    db = f"analytics_test_{uuid.uuid4().hex[:8]}"
    host = conninfo_to_dict(PG)
    writer_dsn = make_conninfo(PG, user="gold_writer", password="w-test-pw", dbname=db)
    analyst_dsn = make_conninfo(PG, user="analyst", password="a-test-pw", dbname=db)
    for k, v in {
        "ETHHEALTH_SERVING_ADMIN_DSN": PG,
        "ETHHEALTH_SERVING_DSN": writer_dsn,
        "ETHHEALTH_SERVING_DATABASE": db,
        "ETHHEALTH_SERVING_WRITER_PASSWORD": "w-test-pw",
        "ETHHEALTH_SERVING_ANALYST_PASSWORD": "a-test-pw",
    }.items():
        monkeypatch.setenv(k, v)
    config.get_settings.cache_clear()
    try:
        init_serving(config.get_settings())
        init_serving(config.get_settings())  # idempotent
        runs = Gold(config.get_settings(), config.get_sources()).run()
        assert all(r.published for r in runs if r.status == "success")
        Gold(config.get_settings(), config.get_sources()).run(["dim_facility"])  # re-publish swap
        with psycopg.connect(analyst_dsn) as c:
            n = c.execute("SELECT count(*) FROM gold.idsr_alerts").fetchone()[0]
            assert n == 2
            row = c.execute(
                "SELECT efy, ec_month_name FROM gold.dim_date WHERE date = '2024-09-11'"
            ).fetchone()
            assert row == (2017, "Meskerem")
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                c.execute("DELETE FROM gold.dim_date")
    finally:
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)')
        assert host  # silence unused
