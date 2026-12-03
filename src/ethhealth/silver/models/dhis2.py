"""Silver models for DHIS2 (eHMIS): organisation units and aggregate data values.

* ``org_units`` -- hierarchy flattened to region/zone/woreda names, region normalised to
  current boundaries (including the SNNPR split), and facility-level units matched to the MFR.
* ``data_values`` -- typed values with the Ethiopian-calendar period converted to Gregorian
  start/end dates and fiscal year, joined to the facility's MFR ID and region. The DHIS2
  username (``storedBy``) is tokenised.

DHIS2 API timestamps (lastUpdated, openingDate) are ISO Gregorian even on an
Ethiopian-calendar instance; only period IDs use the instance calendar.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pyarrow as pa

from ethhealth.common.ethiopian_calendar import ethiopian_fiscal_year, parse_dhis2_period
from ethhealth.common.regions import resolve_region
from ethhealth.config import Dhis2SourceSpec
from ethhealth.silver.engine import Output, SilverModel
from ethhealth.silver.quality import not_null, rule


def _date(v: Any) -> date | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _ts(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


# -- organisation units -----------------------------------------------------------------------

ORG_UNIT_SCHEMA = pa.schema(
    [
        ("org_unit_id", pa.string()),
        ("name", pa.string()),
        ("code", pa.string()),
        ("level", pa.int16()),
        ("parent_id", pa.string()),
        ("path", pa.string()),
        ("region", pa.string()),
        ("region_method", pa.string()),
        ("region_name_raw", pa.string()),
        ("zone_name", pa.string()),
        ("woreda_name", pa.string()),
        ("opening_date", pa.date32()),
        ("closed_date", pa.date32()),
        ("is_facility", pa.bool_()),
        ("mfr_id", pa.string()),
        ("facility_match_status", pa.string()),
        ("facility_match_method", pa.string()),
        ("facility_match_score", pa.float32()),
    ]
)


def org_units_model(spec: Dhis2SourceSpec) -> SilverModel:
    system = spec.system_id

    def prepare(payloads: list[dict[str, Any]], ctx) -> None:
        ctx.load_dhis2_org_units()
        for p in payloads:
            if p.get("id"):
                ctx.dhis2_org_units[p["id"]] = (p.get("name"), int(p.get("level") or 0))

    def transform(p: dict[str, Any], meta: dict[str, Any], ctx) -> dict[str, Any]:
        level = int(p["level"]) if p.get("level") is not None else None
        ancestors = [a for a in (p.get("path") or "").strip("/").split("/") if a]
        names_by_level = {}
        for uid in ancestors:
            name, lvl = ctx.dhis2_org_units.get(uid, (None, None))
            if lvl:
                names_by_level[lvl] = name
        region_raw, zone, woreda = (names_by_level.get(i) for i in (2, 3, 4))
        region = resolve_region(region_raw, zone) if region_raw else None
        is_facility = level is not None and level >= spec.facility_level
        match = (
            ctx.registry.match(
                p.get("name"),
                source_system=system,
                source_code=p.get("id"),
                region=region_raw,
                zone=zone,
                woreda=woreda,
            )
            if is_facility
            else None
        )
        return {
            "org_unit_id": p.get("id"),
            "name": p.get("name"),
            "code": p.get("code"),
            "level": level,
            "parent_id": (p.get("parent") or {}).get("id"),
            "path": p.get("path"),
            "region": region.region if region else None,
            "region_method": region.method if region else None,
            "region_name_raw": region_raw,
            "zone_name": zone,
            "woreda_name": woreda,
            "opening_date": _date(p.get("openingDate")),
            "closed_date": _date(p.get("closedDate")),
            "is_facility": is_facility,
            "mfr_id": match.mfr_id if match and match.ok else None,
            "facility_match_status": match.status if match else None,
            "facility_match_method": match.method if match else None,
            "facility_match_score": match.score if match else None,
        }

    rules = [
        not_null("name"),
        rule(
            "region_resolved",
            lambda r: (
                (r["level"] or 0) < 2
                or (r["region"] is not None and r["region_method"] != "needs_zone")
            ),
            description="region unknown, or legacy SNNPR without a mappable zone",
        ),
        rule(
            "facility_matched",
            lambda r: not r["is_facility"] or r["facility_match_status"] == "matched",
            description="facility org unit not matched to the MFR",
        ),
    ]

    return SilverModel(
        name=f"{system}.org_units",
        system=system,
        entity="organisationUnits",
        transform=transform,
        prepare=prepare,
        rules=rules,
        outputs=[
            Output(
                "org_units",
                ORG_UNIT_SCHEMA,
                ["org_unit_id"],
                lambda r: {f.name: r[f.name] for f in ORG_UNIT_SCHEMA},
            ),
        ],
        description="Org unit hierarchy with current regions and MFR facility IDs",
    )


# -- data values ------------------------------------------------------------------------------

DATA_VALUE_SCHEMA = pa.schema(
    [
        ("data_set", pa.string()),
        ("data_element", pa.string()),
        ("period", pa.string()),
        ("period_type", pa.string()),
        ("period_start", pa.date32()),
        ("period_end", pa.date32()),
        ("period_year", pa.int32()),
        ("ethiopian_fiscal_year", pa.int32()),
        ("org_unit", pa.string()),
        ("mfr_id", pa.string()),
        ("region", pa.string()),
        ("category_option_combo", pa.string()),
        ("attribute_option_combo", pa.string()),
        ("value_text", pa.string()),
        ("value_numeric", pa.float64()),
        ("is_deleted", pa.bool_()),
        ("followup", pa.bool_()),
        ("stored_by_token", pa.string()),
        ("created", pa.timestamp("ms")),
        ("last_updated", pa.timestamp("ms")),
    ]
)

DV_KEY = ["data_element", "period", "org_unit", "category_option_combo", "attribute_option_combo"]


def _number(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def data_values_model(spec: Dhis2SourceSpec) -> SilverModel:
    system = spec.system_id
    calendar = "gregorian" if spec.calendar == "gregorian" else "ethiopian"

    def transform(p: dict[str, Any], meta: dict[str, Any], ctx) -> dict[str, Any]:
        try:
            period = parse_dhis2_period(str(p.get("period", "")), calendar)
        except ValueError:
            period = None
        ou = ctx.dhis2_org_unit_index.get(p.get("orgUnit"), {})
        return {
            "data_set": p.get("dataSet"),
            "data_element": p.get("dataElement"),
            "period": p.get("period"),
            "period_type": period.period_type if period else None,
            "period_start": period.start if period else None,
            "period_end": period.end if period else None,
            "period_year": period.start.year if period else None,
            "ethiopian_fiscal_year": ethiopian_fiscal_year(period.start) if period else None,
            "org_unit": p.get("orgUnit"),
            "org_unit_known": bool(ou),
            "mfr_id": ou.get("mfr_id"),
            "region": ou.get("region"),
            "category_option_combo": p.get("categoryOptionCombo"),
            "attribute_option_combo": p.get("attributeOptionCombo"),
            "value_text": None if p.get("value") is None else str(p.get("value")),
            "value_numeric": _number(p.get("value")),
            "is_deleted": bool(p.get("deleted", False)),
            "followup": bool(p.get("followup", False)),
            "stored_by_token": ctx.pii.token("dhis2_user", p.get("storedBy")),
            "created": _ts(p.get("created")),
            "last_updated": _ts(p.get("lastUpdated")),
        }

    rules = [
        rule(
            "period_parsed",
            lambda r: r["period_start"] is not None,
            "error",
            "period ID could not be parsed",
        ),
        rule(
            "org_unit_known",
            lambda r: r["org_unit_known"],
            description="org unit not in Silver org_units (run the metadata sync)",
        ),
        rule(
            "value_non_negative",
            lambda r: r["value_numeric"] is None or r["value_numeric"] >= 0,
            description="negative value for a count",
        ),
    ]

    return SilverModel(
        name=f"{system}.data_values",
        system=system,
        entity="data_values",
        transform=transform,
        rules=rules,
        outputs=[
            Output(
                "data_values",
                DATA_VALUE_SCHEMA,
                DV_KEY,
                lambda r: {f.name: r[f.name] for f in DATA_VALUE_SCHEMA},
                partition_by=["period_year"],
            ),
        ],
        description="Aggregate values with Gregorian period dates, MFR ID and region",
    )


def models(spec: Dhis2SourceSpec) -> list[SilverModel]:
    return [org_units_model(spec), data_values_model(spec)]
