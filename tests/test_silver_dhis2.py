"""DHIS2 Bronze -> Silver: org unit hierarchy, MFR matching, Ethiopian periods."""

from datetime import date

SYS = "dhis2_ehmis"

ORG_UNITS = [  # children listed before parents on purpose
    {
        "id": "FAC1",
        "name": "Kality H/C",
        "level": 5,
        "path": "/ET/AA/AKZ/W06/FAC1",
        "parent": {"id": "W06"},
        "openingDate": "1994-01-01T00:00:00.000",
        "lastUpdated": "2024-01-01T00:00:00.000",
    },
    {
        "id": "FAC2",
        "name": "Bonga General Hospital",
        "level": 5,
        "path": "/ET/SNNP/KAF/BON/FAC2",
        "parent": {"id": "BON"},
    },
    {"id": "FAC3", "name": "Mystery Health Post", "level": 5, "path": "/ET/AA/AKZ/W06/FAC3"},
    {"id": "W06", "name": "Woreda 06", "level": 4, "path": "/ET/AA/AKZ/W06"},
    {"id": "AKZ", "name": "Akaki Kality", "level": 3, "path": "/ET/AA/AKZ"},
    {"id": "AA", "name": "Addis Ababa", "level": 2, "path": "/ET/AA"},
    {"id": "BON", "name": "Bonga Town", "level": 4, "path": "/ET/SNNP/KAF/BON"},
    {"id": "KAF", "name": "Kaffa", "level": 3, "path": "/ET/SNNP/KAF"},
    {"id": "SNNP", "name": "SNNPR", "level": 2, "path": "/ET/SNNP"},
    {"id": "ET", "name": "Ethiopia", "level": 1, "path": "/ET"},
]


def _dv(ou, period, value, **kw):
    return {
        "dataSet": "DS1",
        "dataElement": "MAL_CONF",
        "period": period,
        "orgUnit": ou,
        "categoryOptionCombo": "COC",
        "attributeOptionCombo": "AOC",
        "value": value,
        "storedBy": "abebe.k",
        "lastUpdated": "2024-10-15T08:00:00.000",
        "created": "2024-10-10T08:00:00.000",
        **kw,
    }


def _run(land, silver, values):
    land(SYS, "organisationUnits", ORG_UNITS, "id", updated="lastUpdated")
    land(SYS, "data_values", values, "orgUnit", updated="lastUpdated")
    ou_run = silver.run(f"{SYS}.org_units")
    dv_run = silver.run(f"{SYS}.data_values")
    return ou_run, dv_run


def test_org_units_hierarchy_region_and_mfr(land, silver):
    _run(land, silver, [])
    ous = {
        r["org_unit_id"]: r
        for r in silver.engine.read_output("silver", SYS, "org_units").to_pylist()
    }
    kality = ous["FAC1"]
    assert (kality["region"], kality["zone_name"], kality["woreda_name"]) == (
        "addis_ababa",
        "Akaki Kality",
        "Woreda 06",
    )
    assert kality["mfr_id"] == "MFR-SAMPLE-0002" and kality["opening_date"] == date(1994, 1, 1)
    # Legacy SNNPR + Kaffa zone -> South West Ethiopia (2021 split)
    bonga = ous["FAC2"]
    assert (bonga["region"], bonga["region_method"]) == ("south_west_ethiopia", "zone_remap")
    assert bonga["mfr_id"] == "MFR-SAMPLE-0007"
    assert ous["FAC3"]["mfr_id"] is None and "facility_matched" in ous["FAC3"]["_dq_warnings"]
    assert ous["SNNP"]["region_method"] == "needs_zone"  # region row itself has no zone
    assert not ous["W06"]["is_facility"] and ous["W06"]["facility_match_status"] is None


def test_data_values_periods_values_and_tokens(land, silver):
    values = [
        _dv("FAC1", "201701", "12"),  # Meskerem 2017 EC
        _dv("FAC2", "201613", "3"),  # Pagume 2016 EC
        _dv("FAC1", "2017Q1", "40", dataElement="MAL_Q"),
        _dv("FAC1", "201702", "-1", dataElement="MAL_NEG"),
        _dv("UNKNOWN", "201701", "5", dataElement="MAL_X"),
        _dv("FAC1", "2017BiW1", "5", dataElement="BAD_PERIOD"),
        _dv("FAC1", "201703", "yes", dataElement="TEXT_DE"),
    ]
    _, dv_run = _run(land, silver, values)
    assert dv_run.rows_quarantined == 1  # bad period
    dv = {
        (r["data_element"], r["period"]): r
        for r in silver.engine.read_output("silver", SYS, "data_values").to_pylist()
    }
    m = dv[("MAL_CONF", "201701")]
    assert (m["period_start"], m["period_end"]) == (date(2024, 9, 11), date(2024, 10, 10))
    assert (m["value_numeric"], m["mfr_id"], m["region"]) == (
        12.0,
        "MFR-SAMPLE-0002",
        "addis_ababa",
    )
    assert m["ethiopian_fiscal_year"] == 2017 and m["period_year"] == 2024
    assert m["stored_by_token"] and m["stored_by_token"] != "abebe.k"
    pagume = dv[("MAL_CONF", "201613")]
    assert pagume["period_start"] == date(2024, 9, 6) and pagume["region"] == "south_west_ethiopia"
    assert dv[("MAL_Q", "2017Q1")]["period_type"] == "quarterly"
    assert "value_non_negative" in dv[("MAL_NEG", "201702")]["_dq_warnings"]
    assert "org_unit_known" in dv[("MAL_X", "201701")]["_dq_warnings"]
    text = dv[("TEXT_DE", "201703")]
    assert text["value_numeric"] is None and text["value_text"] == "yes"


def test_data_value_update_replaces_previous_version(land, silver):
    _run(land, silver, [_dv("FAC1", "201701", "12")])
    land(
        SYS,
        "data_values",
        [_dv("FAC1", "201701", "15", lastUpdated="2024-10-20T08:00:00.000")],
        "orgUnit",
        updated="lastUpdated",
    )
    run = silver.run(f"{SYS}.data_values")
    assert run.rows_read == 1
    rows = silver.engine.read_output("silver", SYS, "data_values").to_pylist()
    assert [r["value_numeric"] for r in rows] == [15.0]
