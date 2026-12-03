import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from sqlalchemy import create_engine, text

from ethhealth.config import DataSetSpec, Dhis2SourceSpec, EmrSourceSpec, EmrTableSpec, Settings
from ethhealth.ingestion.bronze import BronzeWriter, IngestionRun
from ethhealth.ingestion.dhis2 import pipeline as dhis2
from ethhealth.ingestion.dhis2.client import Dhis2Client, Dhis2Error
from ethhealth.ingestion.emr import pipeline as emr

BASE = "https://dhis2.test"


@pytest.fixture
def writer(tmp_path) -> BronzeWriter:
    return BronzeWriter(Settings(lake_root=str(tmp_path / "lake")))


# -- Bronze writer ---------------------------------------------------------------


def test_writer_is_idempotent_and_keeps_versions(writer):
    recs = [{"id": "a", "v": 1}, {"id": "b", "v": 2}]
    run = IngestionRun("sys", "thing")
    assert writer.write(run, recs, key=lambda r: r["id"]) == 2
    assert writer.write(run, recs, key=lambda r: r["id"]) == 0  # exact re-delivery
    assert writer.write(run, [{"id": "a", "v": 99}], key=lambda r: r["id"]) == 1  # new version
    t = writer.read("sys", "thing")
    assert t.num_rows == 3
    assert sorted(t["_source_key"].to_pylist()) == ["a", "a", "b"]
    assert run.rows_received == 5 and run.rows_inserted == 3


def test_writer_key_order_does_not_change_identity(writer):
    run = IngestionRun("sys", "thing")
    writer.write(run, [{"a": 1, "b": 2}])
    assert writer.write(run, [{"b": 2, "a": 1}]) == 0


def test_payload_preserved_verbatim_including_amharic(writer):
    run = IngestionRun("sys", "patient")
    writer.write(run, [{"name": "አበበ ቢቂላ", "dob": "1985-13-03"}])
    payload = json.loads(writer.read("sys", "patient")["_payload"][0].as_py())
    assert payload == {"name": "አበበ ቢቂላ", "dob": "1985-13-03"}


def test_run_log_and_watermark(writer):
    assert writer.last_watermark("sys", "thing") is None
    for wm, status in [
        ("2024-01-01", "success"),
        ("2024-03-01", "failed"),
        ("2024-02-01", "success"),
    ]:
        run = IngestionRun("sys", "thing", watermark=wm)
        writer.finish(run, status=status)
    assert writer.last_watermark("sys", "thing") == "2024-02-01"  # failed runs ignored
    assert writer.last_watermark("sys", "other") is None


# -- DHIS2 -----------------------------------------------------------------------


@pytest.fixture
def spec() -> Dhis2SourceSpec:
    return Dhis2SourceSpec(
        system_id="dhis2_ehmis",
        root_org_unit="ROOT",
        partition_level=2,
        lookback_hours=48,
        initial_load_from="2024-01-01",
        data_sets=[DataSetSpec(uid="DS1", name="HMIS monthly")],
    )


def _dv(ou, value, period="201701"):
    return {
        "dataElement": "DE1",
        "period": period,
        "orgUnit": ou,
        "categoryOptionCombo": "COC",
        "attributeOptionCombo": "AOC",
        "value": value,
        "lastUpdated": "2024-10-01T10:00:00",
    }


@respx.mock
def test_dhis2_metadata_paging(writer, spec):
    route = respx.get(f"{BASE}/api/organisationUnits")
    route.side_effect = [
        httpx.Response(
            200,
            json={
                "pager": {"page": 1, "pageCount": 2},
                "organisationUnits": [{"id": "A", "name": "Addis Ababa"}],
            },
        ),
        httpx.Response(
            200,
            json={
                "pager": {"page": 2, "pageCount": 2},
                "organisationUnits": [{"id": "B", "name": "Oromia"}],
            },
        ),
    ]
    with Dhis2Client(BASE, pat="t") as client:
        run = dhis2.ingest_metadata(client, writer, spec, "organisationUnits")
    assert run.rows_inserted == 2 and route.call_count == 2
    assert route.calls[0].request.headers["Authorization"] == "ApiToken t"


@respx.mock
def test_dhis2_data_values_incremental_with_lookback(writer, spec):
    respx.get(f"{BASE}/api/organisationUnits").respond(
        json={"pager": {"pageCount": 1}, "organisationUnits": [{"id": "R1"}, {"id": "R2"}]}
    )
    dv_route = respx.get(f"{BASE}/api/dataValueSets")
    dv_route.side_effect = lambda req: httpx.Response(
        200, json={"dataValues": [_dv(req.url.params["orgUnit"], "10")]}
    )

    t1 = datetime(2024, 10, 5, 12, 0, tzinfo=UTC)
    with Dhis2Client(BASE) as client:
        first = dhis2.ingest_data_values(client, writer, spec, now=t1)
        assert first.window_start == "2024-01-01T00:00:00"  # initial load
        assert first.rows_inserted == 2  # one per region partition

        second = dhis2.ingest_data_values(client, writer, spec, now=t1)
    # Second window restarts lookback_hours before the last watermark...
    assert second.window_start == "2024-10-03T12:00:00"
    assert dv_route.calls[-1].request.url.params["lastUpdated"] == "2024-10-03T12:00:00"
    # ...and the overlap re-delivers identical rows, which are not duplicated.
    assert second.rows_received == 2 and second.rows_inserted == 0
    keys = writer.read("dhis2_ehmis", "data_values")["_source_key"].to_pylist()
    assert sorted(keys) == ["DE1|201701|R1|COC|AOC", "DE1|201701|R2|COC|AOC"]


@respx.mock
def test_dhis2_retries_transient_errors(writer, spec):
    route = respx.get(f"{BASE}/api/dataElements")
    route.side_effect = [
        httpx.Response(503),
        httpx.ConnectError("link down"),
        httpx.Response(200, json={"pager": {"pageCount": 1}, "dataElements": [{"id": "DE1"}]}),
    ]
    client = Dhis2Client(BASE)
    client._get.retry.wait = lambda *_: 0  # no sleeping in tests
    run = dhis2.ingest_metadata(client, writer, spec, "dataElements")
    assert route.call_count == 3 and run.rows_inserted == 1


@respx.mock
def test_dhis2_auth_failure_is_logged_as_failed_run(writer, spec):
    respx.get(f"{BASE}/api/categoryOptionCombos").respond(401)
    with Dhis2Client(BASE) as client, pytest.raises(Dhis2Error):
        dhis2.ingest_metadata(client, writer, spec, "categoryOptionCombos")
    runs = writer.runs().to_pylist()
    assert runs[0]["status"] == "failed" and "credentials" in runs[0]["error"]


# -- EMR -------------------------------------------------------------------------


@pytest.fixture
def emr_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'emr.db'}")
    with engine.begin() as c:
        c.execute(
            text(
                "CREATE TABLE patient (patient_id INTEGER PRIMARY KEY, first_name TEXT, "
                "date_of_birth TEXT, updated_at TEXT NOT NULL)"
            )
        )
        c.execute(
            text(
                "INSERT INTO patient VALUES "
                "(1, 'Tesfaye', '1980-05-14', '2024-10-01 08:00:00'),"
                "(2, 'Almaz', '1985-13-03', '2024-10-01 09:00:00'),"
                "(3, 'Tesfay', '14/05/1980', '2024-10-01 09:00:00')"
            )
        )
    return engine


@pytest.fixture
def emr_spec() -> EmrSourceSpec:
    return EmrSourceSpec(
        system_id="emr_test",
        chunk_size=2,
        tables=[
            EmrTableSpec(name="patient", primary_key="patient_id", watermark_column="updated_at")
        ],
    )


def test_emr_incremental(writer, emr_db, emr_spec):
    first = emr.ingest_table(emr_db, writer, emr_spec, emr_spec.tables[0])
    assert (first.rows_inserted, first.watermark) == (3, "2024-10-01 09:00:00")

    # Nothing changed: boundary rows are re-read (>=) but not re-inserted.
    again = emr.ingest_table(emr_db, writer, emr_spec, emr_spec.tables[0])
    assert again.rows_received == 2 and again.rows_inserted == 0

    with emr_db.begin() as c:
        c.execute(
            text(
                "UPDATE patient SET first_name='Tesfaye', updated_at='2024-10-02 07:00:00' "
                "WHERE patient_id=3"
            )
        )
        c.execute(
            text("INSERT INTO patient VALUES (4, 'Abebe', '2016-01-01', '2024-10-02 07:30:00')")
        )
    third = emr.ingest_table(emr_db, writer, emr_spec, emr_spec.tables[0])
    assert third.rows_inserted == 2 and third.watermark == "2024-10-02 07:30:00"

    bronze = writer.read("emr_test", "patient")
    assert bronze.num_rows == 5  # patient 3 kept in both versions
    assert bronze["_source_key"].to_pylist().count("3") == 2


def test_emr_unknown_column_fails_cleanly(writer, emr_db):
    bad = EmrSourceSpec(
        system_id="emr_test",
        tables=[
            EmrTableSpec(name="patient", primary_key="patient_id", watermark_column="modified")
        ],
    )
    with pytest.raises(KeyError):
        emr.ingest_table(emr_db, writer, bad, bad.tables[0])
    assert writer.runs().to_pylist()[0]["status"] == "failed"
