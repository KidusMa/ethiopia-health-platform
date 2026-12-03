"""DAG integrity: the DAG folder imports cleanly and has the expected shape.

Skipped when Airflow is not installed (install it with `make install-airflow`).
"""

from pathlib import Path

import pytest

pytest.importorskip("airflow")
from airflow.dag_processing.dagbag import DagBag

DAGS = Path(__file__).resolve().parents[1] / "dags"


@pytest.fixture(scope="module")
def dagbag() -> DagBag:
    return DagBag(dag_folder=str(DAGS))


def test_no_import_errors(dagbag):
    assert dagbag.import_errors == {}


def test_expected_dags_and_tasks(dagbag):
    expected = {
        "bronze_dhis2_metadata": {
            "ingest_organisationUnits",
            "ingest_dataElements",
            "ingest_categoryOptionCombos",
        },
        "bronze_dhis2_data_values": {"ingest_data_values"},
        "bronze_emr": {"ingest_patient", "ingest_encounter", "ingest_diagnosis"},
        "silver_emr": {"silver_patient", "silver_encounter", "silver_diagnosis", "mpi"},
        "silver_dhis2": {"silver_organisationUnits", "silver_data_values"},
        "gold": {
            "gold_common",
            "gold_emr",
            "gold_dhis2",
            "gold_advanced",
            "gold_weather",
            "gold_quality",
        },
        "bronze_weather": {"ingest_weather_daily"},
        "silver_weather": {"silver_weather_daily"},
        "ml": {"forecast"},
    }
    assert set(dagbag.dag_ids) == set(expected)
    for dag_id, task_ids in expected.items():
        assert set(dagbag.dags[dag_id].task_ids) == task_ids


@pytest.mark.parametrize(
    "dag_id",
    [
        "bronze_dhis2_metadata",
        "bronze_dhis2_data_values",
        "bronze_emr",
        "silver_emr",
        "silver_dhis2",
    ],
)
def test_one_writer_per_table_and_no_catchup(dagbag, dag_id):
    dag = dagbag.dags[dag_id]
    assert dag.max_active_runs == 1
    assert dag.catchup is False
    assert str(dag.timezone.name) == "Africa/Addis_Ababa"
    for t in dag.tasks:
        assert t.retries >= 1 and t.execution_timeout is not None


def test_every_bronze_table_has_exactly_one_writer(dagbag):
    writers = [t.task_id for d in dagbag.dags.values() for t in d.tasks]
    assert len(writers) == len(set(writers))


def test_silver_is_triggered_by_bronze_assets(dagbag):
    emr_outlets = {o.uri for t in dagbag.dags["bronze_emr"].tasks for o in t.outlets}
    assert emr_outlets == {
        f"ethhealth://bronze/emr_facility_a/{e}" for e in ("patient", "encounter", "diagnosis")
    }
    condition = dagbag.dags["silver_emr"].timetable.asset_condition
    assert type(condition).__name__ == "AssetAny"  # any Bronze table update triggers Silver
    assert {a.uri for a in condition.objects} == emr_outlets


def test_silver_task_order(dagbag):
    emr = dagbag.dags["silver_emr"]
    assert emr.get_task("mpi").upstream_task_ids == {"silver_patient"}
    dhis2 = dagbag.dags["silver_dhis2"]
    assert dhis2.get_task("silver_data_values").upstream_task_ids == {"silver_organisationUnits"}


def test_gold_triggered_by_silver_and_ordered(dagbag):
    g = dagbag.dags["gold"]
    uris = {a.uri for a in g.timetable.asset_condition.objects}
    assert "ethhealth://silver/mpi/person_xref" in uris
    assert "ethhealth://silver/emr_facility_a/encounter" in uris
    assert not any("silver_restricted" in u or "patient_identity" in u for u in uris)
    assert g.get_task("gold_emr").upstream_task_ids == {"gold_common"}
    assert g.get_task("gold_quality").upstream_task_ids == {
        "gold_emr",
        "gold_dhis2",
        "gold_advanced",
        "gold_weather",
    }
    assert g.get_task("gold_advanced").upstream_task_ids == {"gold_emr"}
    assert g.get_task("gold_weather").upstream_task_ids == {"gold_common"}
    assert "ethhealth://silver/nasa_power/weather_daily" in uris


def test_ml_triggered_by_gold_idsr_weekly(dagbag):
    condition = dagbag.dags["ml"].timetable.asset_condition
    assert {a.uri for a in condition.objects} == {
        "ethhealth://gold/idsr_weekly",
        "ethhealth://gold/weather_woreda_week",
    }
    gold_outlets = {o.uri for o in dagbag.dags["gold"].get_task("gold_emr").outlets}
    assert "ethhealth://gold/idsr_weekly" in gold_outlets
