"""EMR Bronze -> Silver end-to-end, including incremental runs and the MPI."""

from datetime import date

import pytest

SYS = "emr_facility_a"

PATIENTS = [
    dict(
        patient_id=1,
        mrn="MRN-0001",
        first_name="Tesfaye",
        father_name="Alemu",
        grandfather_name="Bekele",
        sex="M",
        date_of_birth="1980-05-14",
        kebele="Kebele 03",
        phone="+251911000001",
        updated_at="2024-10-01",
    ),
    dict(
        patient_id=2,
        mrn="MRN-0002",
        first_name="Almaz",
        father_name="Haile Mariam",
        grandfather_name="Desta",
        sex="F",
        date_of_birth="1985-13-03",
        kebele="Kebele 07",
        phone="0912000002",
        updated_at="2024-10-01",
    ),
    dict(
        patient_id=3,
        mrn="MRN-0003",
        first_name="Tesfay",
        father_name="Alemu",
        grandfather_name="Bekele",
        sex="M",
        date_of_birth="14/05/1980",
        kebele="Kebele 3",
        phone="911000001",
        updated_at="2024-10-01",
    ),
    dict(
        patient_id=4,
        mrn="MRN-0004",
        first_name="ተስፋዬ",
        father_name="አለሙ",
        grandfather_name="በቀለ",
        sex="ወንድ",
        date_of_birth=None,
        kebele=None,
        phone=None,
        updated_at="2024-10-01",
    ),
    dict(
        patient_id=5,
        mrn="MRN-0005",
        first_name="Abebe",
        father_name="Kebede",
        grandfather_name=None,
        sex="X",
        date_of_birth="1990-02-02",
        kebele=None,
        phone="12345",
        updated_at="2024-10-01",
    ),
]

ENCOUNTERS = [
    dict(
        encounter_id=1,
        patient_id=1,
        facility_name="Kality Health Center",
        encounter_date="2017-02-10",
        updated_at="2024-10-21",
    ),  # Ethiopian: Tikimt 10, 2017
    dict(
        encounter_id=2,
        patient_id=2,
        facility_name="Kality H/C",
        encounter_date="2024-10-20",
        updated_at="2024-10-21",
    ),
    dict(
        encounter_id=3,
        patient_id=3,
        facility_name="kaliti health centre",
        encounter_date="2024-10-20",
        updated_at="2024-10-21",
    ),
    dict(
        encounter_id=4,
        patient_id=5,
        facility_name="Unknown Clinic",
        encounter_date="2010-01-05",
        updated_at="2024-10-21",
    ),  # before go-live in both readings
    dict(
        encounter_id=5,
        patient_id=None,
        facility_name="Kality HC",
        encounter_date="2024-10-20",
        updated_at="2024-10-21",
    ),  # no patient
]

DIAGNOSES = [
    dict(diagnosis_id=1, encounter_id=1, code="B54", description="Malaria", updated_at="x"),
    dict(diagnosis_id=2, encounter_id=2, code="malaria", description=None, updated_at="x"),
    dict(diagnosis_id=3, encounter_id=3, code="ZZZ", description="headache", updated_at="x"),
]


@pytest.fixture
def loaded(land, silver):
    land(SYS, "patient", PATIENTS, "patient_id")
    land(SYS, "encounter", ENCOUNTERS, "encounter_id")
    land(SYS, "diagnosis", DIAGNOSES, "diagnosis_id")
    runs = {m: silver.run(f"{SYS}.{m}") for m in ("patient", "encounter", "diagnosis")}
    return silver, runs


def _rows(silver, zone, name):
    return {r[next(iter(r))]: r for r in silver.engine.read_output(zone, SYS, name).to_pylist()}


def test_analyst_patient_table_has_no_identifiers(loaded):
    silver, runs = loaded
    t = silver.engine.read_output("silver", SYS, "patient")
    forbidden = {
        "mrn",
        "given_name",
        "father_name",
        "grandfather_name",
        "phone_e164",
        "kebele",
        "birth_date",
        "source_patient_id",
    }
    assert forbidden.isdisjoint(t.column_names)
    assert t.num_rows == 5 and runs["patient"].rows_written == {"patient": 5, "patient_identity": 5}
    text = str(t.to_pylist())
    assert "Tesfaye" not in text and "MRN-0001" not in text and "911000001" not in text


def test_patient_standardisation_and_warnings(loaded):
    silver, _ = loaded
    ident = {
        r["source_patient_id"]: r
        for r in silver.engine.read_output("silver_restricted", SYS, "patient_identity").to_pylist()
    }
    assert ident["2"]["birth_date"] == date(1993, 9, 8)  # 3 Pagume 1985 EC
    assert ident["1"]["birth_date"] == ident["3"]["birth_date"] == date(1980, 5, 14)
    assert ident["1"]["phone_e164"] == ident["3"]["phone_e164"] == "+251911000001"
    assert ident["4"]["sex"] == "M" and ident["4"]["given_name_key"] == ident["1"]["given_name_key"]
    patients = _rows(silver, "silver", "patient")
    by_pid = {ident[k]["patient_key"]: k for k in ident}
    warns = {by_pid[k]: set(v["_dq_warnings"]) for k, v in patients.items()}
    assert warns["5"] == {
        "sex_in_set",
        "phone_valid",
        "dob_calendar_assumed",
        "grandfather_name_not_null",
    } - {"grandfather_name_not_null"}
    assert warns["2"] == set()
    assert "dob_calendar_assumed" in warns["1"]


def test_encounters_dates_facilities_and_quarantine(loaded):
    silver, runs = loaded
    enc = _rows(silver, "silver", "encounter")
    assert enc["1"]["encounter_date"] == date(2024, 10, 20)  # EC 2017-02-10, resolved by go-live
    assert enc["1"]["encounter_date_calendar"] == "ethiopian"
    assert enc["2"]["encounter_date_calendar"] == "gregorian"
    assert {e["mfr_id"] for e in enc.values()} == {"MFR-SAMPLE-0002"}  # three spellings, one MFR
    assert enc["1"]["ethiopian_fiscal_year"] == 2017
    assert set(enc) == {"1", "2", "3"} and runs["encounter"].rows_quarantined == 2

    q = silver.engine.read(silver.engine.quarantine_uri(silver.models[f"{SYS}.encounter"]))
    failed = {r["_source_key"]: r["failed_rules"] for r in q.to_pylist()}
    assert failed == {"4": ["encounter_date_resolved"], "5": ["patient_key_not_null"]}
    assert "restricted" in silver.engine.quarantine_uri(silver.models[f"{SYS}.encounter"])


def test_diagnosis_coding(loaded):
    silver, _ = loaded
    dx = _rows(silver, "silver", "diagnosis")
    assert (dx["1"]["icd10_code"], dx["1"]["idsr_disease"]) == ("B54", "malaria")
    assert (dx["2"]["coding_method"], dx["2"]["icd10_code"]) == ("local_term", "B54")
    assert dx["3"]["coding_method"] == "unmapped" and dx["3"]["_dq_warnings"] == ["diagnosis_coded"]


def test_dq_results_and_run_log(loaded):
    silver, _ = loaded
    dq = silver.engine.read(silver.engine.dq_uri).to_pylist()
    enc = {r["rule"]: r["failed"] for r in dq if r["model"] == f"{SYS}.encounter"}
    assert enc["encounter_date_resolved"] == 1 and enc["patient_key_not_null"] == 1
    runs = silver.engine.read(silver.engine.runs_uri).to_pylist()
    assert {r["status"] for r in runs} == {"success"} and len(runs) == 3


def test_incremental_updates_and_late_old_versions(loaded, land):
    silver, _ = loaded
    assert silver.run(f"{SYS}.patient").rows_read == 0  # nothing new

    changed = {**PATIENTS[4], "sex": "M", "updated_at": "2024-11-01"}
    land(SYS, "patient", [changed], "patient_id")
    run = silver.run(f"{SYS}.patient")
    assert run.rows_read == 1 and run.rows_written["patient"] == 1

    # An older version delivered again later is a new Bronze record (different payload from
    # the current one) but must not overwrite the newer Silver row... unless it is newer in
    # arrival order. Bronze arrival order is the version order, so re-delivering the *same*
    # old payload is skipped by Bronze itself:
    land(SYS, "patient", [PATIENTS[4]], "patient_id")
    assert silver.run(f"{SYS}.patient").rows_read == 0
    pats = silver.engine.read_output("silver", SYS, "patient").to_pylist()
    assert len(pats) == 5 and sum(p["sex"] == "M" for p in pats) == 4


def test_full_refresh_rebuilds(loaded):
    silver, _ = loaded
    run = silver.run(f"{SYS}.encounter", full_refresh=True)
    assert run.rows_read == 5 and run.rows_written == {"encounter": 3}
    assert silver.engine.read_output("silver", SYS, "encounter").num_rows == 3
    q = silver.engine.read(silver.engine.quarantine_uri(silver.models[f"{SYS}.encounter"]))
    assert q.num_rows == 2  # quarantine rebuilt too, not doubled


def test_mpi_links_and_review(loaded):
    silver, _ = loaded
    summary = silver.run_mpi()
    assert summary["links"] == 1 and summary["persons"] == 4
    ident = {
        r["source_patient_id"]: r["patient_key"]
        for r in silver.engine.read_output("silver_restricted", SYS, "patient_identity").to_pylist()
    }
    xref = {
        r["patient_key"]: r["person_id"]
        for r in silver.engine.read(f"{silver.engine.root}/silver/mpi/person_xref").to_pylist()
    }
    assert xref[ident["1"]] == xref[ident["3"]]  # Tesfaye / Tesfay: same person
    assert xref[ident["2"]] != xref[ident["1"]]
    review = silver.engine.read(f"{silver.engine.root}/silver/mpi/review_queue").to_pylist()
    reviewed = {frozenset((r["patient_key_a"], r["patient_key_b"])) for r in review}
    assert frozenset((ident["1"], ident["4"])) in reviewed  # Amharic record: names only -> review


def test_silver_refuses_to_run_without_pii_key(land, silver, monkeypatch):
    from ethhealth import config
    from ethhealth.silver.catalog import Silver
    from ethhealth.silver.pii import MissingKeyError

    land(SYS, "patient", PATIENTS[:1], "patient_id")
    monkeypatch.delenv("ETHHEALTH_PII_HMAC_KEY")
    config.get_settings.cache_clear()
    s = Silver(config.get_settings(), config.get_sources())
    with pytest.raises(MissingKeyError):
        s.run(f"{SYS}.patient")
    assert s.engine.read_output("silver", SYS, "patient") is None
