"""Orchestrator-independent task functions, run end-to-end against a real database."""

import pytest
from sqlalchemy import create_engine, text

from ethhealth import config
from ethhealth.orchestration import tasks


@pytest.fixture
def platform(tmp_path, monkeypatch):
    db = tmp_path / "emr.db"
    engine = create_engine(f"sqlite:///{db}")
    with engine.begin() as c:
        for ddl in (
            "CREATE TABLE patient (patient_id INTEGER PRIMARY KEY, first_name TEXT, "
            "date_of_birth TEXT, updated_at TEXT)",
            "CREATE TABLE encounter (encounter_id INTEGER PRIMARY KEY, patient_id INTEGER, "
            "facility_name TEXT, encounter_date TEXT, updated_at TEXT)",
            "CREATE TABLE diagnosis (diagnosis_id INTEGER PRIMARY KEY, encounter_id INTEGER, "
            "code TEXT, updated_at TEXT)",
        ):
            c.execute(text(ddl))
        c.execute(text("INSERT INTO patient VALUES (1,'Almaz','1985-13-03','2024-10-01 09:00')"))
        c.execute(text("INSERT INTO encounter VALUES (1,1,'Kality H/C','2017-02-10','2024-10-01')"))
        c.execute(text("INSERT INTO diagnosis VALUES (1,1,'B54','2024-10-01 09:05')"))
    engine.dispose()

    monkeypatch.setenv("ETHHEALTH_LAKE_ROOT", str(tmp_path / "lake"))
    monkeypatch.setenv("ETHHEALTH_EMR_DSN", f"sqlite:///{db}")
    config.get_settings.cache_clear()
    config.get_sources.cache_clear()
    yield tmp_path
    config.get_settings.cache_clear()
    config.get_sources.cache_clear()


def test_run_emr_table_returns_summary(platform):
    first = tasks.run_emr_table("patient")
    assert first["status"] == "success" and first["rows_inserted"] == 1
    assert first["watermark"] == "2024-10-01 09:00"
    again = tasks.run_emr_table("patient")
    assert again["rows_inserted"] == 0
    assert set(first) == {
        "source_system",
        "source_entity",
        "batch_id",
        "status",
        "rows_received",
        "rows_inserted",
        "window_start",
        "watermark",
    }


def test_unknown_table_is_rejected(platform):
    with pytest.raises(KeyError):
        tasks.run_emr_table("billing")


def test_dhis2_placeholders_are_reported_not_attempted(lake, monkeypatch):
    monkeypatch.setenv("ETHHEALTH_DHIS2_BASE_URL", "https://dhis2.example.moh.gov.et")
    config.get_settings.cache_clear()
    with pytest.raises(tasks.NotConfigured) as err:
        tasks.run_dhis2_data_values()
    msg = str(err.value)
    assert "root_org_unit is still a placeholder" in msg
    assert "REPLACE_HMIS_MONTHLY" in msg and "ETHHEALTH_DHIS2_BASE_URL" in msg
    assert "credentials" in msg


def test_dhis2_configured_passes_check(lake, monkeypatch, tmp_path):
    src = tmp_path / "sources.yaml"
    src.write_text(
        "dhis2:\n  system_id: dhis2_ehmis\n  root_org_unit: ETHIOPIAUID\n"
        "  data_sets: [{uid: abcDEF12345, name: HMIS}]\n"
    )
    monkeypatch.setenv("ETHHEALTH_SOURCES_FILE", str(src))
    monkeypatch.setenv("ETHHEALTH_DHIS2_BASE_URL", "https://dhis.moh.gov.et")
    monkeypatch.setenv("ETHHEALTH_DHIS2_PAT", "d2pat_x")
    config.get_settings.cache_clear()
    config.get_sources.cache_clear()
    tasks.check_dhis2_configured()  # no exception
