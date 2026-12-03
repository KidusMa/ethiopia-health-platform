"""Silver models for an EMR source: patient, encounter, diagnosis.

Personal data handling:
  * ``silver/<emr>/patient`` (analyst zone) has a ``patient_key`` token, sex, birth year
    and month, and data-quality flags. No names, phone, MRN, full birth date or kebele.
  * ``silver_restricted/<emr>/patient_identity`` keeps normalised identifiers for the Master
    Patient Index and authorised re-identification (e.g. contact tracing).
  * Encounters and diagnoses link to patients only through ``patient_key``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pyarrow as pa

from ethhealth.common.ethiopian_calendar import ethiopian_fiscal_year, resolve_date
from ethhealth.common.text import compact_key, normalize
from ethhealth.config import EmrSourceSpec
from ethhealth.silver.engine import Output, SilverModel
from ethhealth.silver.pii import normalize_kebele, normalize_phone, normalize_sex
from ethhealth.silver.quality import in_set, not_null, rule


def _reference_date(meta: dict[str, Any]) -> date:
    ingested: datetime = meta["_ingested_at"]
    return ingested.date()


def _str(v: Any) -> str | None:
    return None if v is None or (isinstance(v, str) and not v.strip()) else str(v).strip()


def _dob_ok(r) -> bool:
    return r["dob_raw"] is None or r["birth_date"] is not None


# -- patient ----------------------------------------------------------------------------------

PATIENT_SCHEMA = pa.schema(
    [
        ("patient_key", pa.string()),
        ("mrn_token", pa.string()),
        ("sex", pa.string()),
        ("birth_year", pa.int32()),
        ("birth_month", pa.int8()),
        ("dob_calendar", pa.string()),
        ("dob_confidence", pa.string()),
        ("has_phone", pa.bool_()),
    ]
)

IDENTITY_SCHEMA = pa.schema(
    [
        ("patient_key", pa.string()),
        ("source_system", pa.string()),
        ("source_patient_id", pa.string()),
        ("mrn", pa.string()),
        ("given_name", pa.string()),
        ("father_name", pa.string()),
        ("grandfather_name", pa.string()),
        ("given_name_key", pa.string()),
        ("father_name_key", pa.string()),
        ("grandfather_name_key", pa.string()),
        ("sex", pa.string()),
        ("birth_date", pa.date32()),
        ("phone_e164", pa.string()),
        ("kebele", pa.string()),
    ]
)


def patient_model(spec: EmrSourceSpec) -> SilverModel:
    system = spec.system_id
    dob_spec = spec.date_field("date_of_birth")

    def transform(p: dict[str, Any], meta: dict[str, Any], ctx) -> dict[str, Any]:
        ref = _reference_date(meta)
        pid = _str(p.get("patient_id"))
        dob_raw = _str(p.get("date_of_birth"))
        dob = (
            resolve_date(dob_raw, dob_spec.calendar, reference=ref, prefer=dob_spec.prefer)
            if dob_raw
            else None
        )
        phone_raw = _str(p.get("phone"))
        birth = dob.gregorian if dob else None
        return {
            "patient_key": ctx.pii.token("patient", system, pid) if pid else None,
            "mrn_token": ctx.pii.token("mrn", system, _str(p.get("mrn"))),
            "source_system": system,
            "source_patient_id": pid,
            "mrn": _str(p.get("mrn")),
            "given_name": normalize(p.get("first_name")),
            "father_name": normalize(p.get("father_name")),
            "grandfather_name": normalize(p.get("grandfather_name")),
            "given_name_key": compact_key(p.get("first_name")),
            "father_name_key": compact_key(p.get("father_name")),
            "grandfather_name_key": compact_key(p.get("grandfather_name")),
            "sex": normalize_sex(p.get("sex")),
            "sex_raw": _str(p.get("sex")),
            "dob_raw": dob_raw,
            "birth_date": birth,
            "birth_year": birth.year if birth else None,
            "birth_month": birth.month if birth else None,
            "dob_calendar": dob.calendar if dob else None,
            "dob_confidence": dob.confidence if dob else None,
            "phone_raw": phone_raw,
            "phone_e164": normalize_phone(phone_raw),
            "kebele": normalize_kebele(p.get("kebele")),
            "reference_year": ref.year,
        }

    rules = [
        in_set("sex", ["M", "F"], allow_null=False),
        rule("dob_resolved", _dob_ok, description="birth date unreadable or ambiguous (EC/GC)"),
        rule(
            "dob_calendar_assumed",
            lambda r: r["dob_confidence"] != "assumed",
            description="birth date valid in both calendars; source's preferred calendar used",
        ),
        rule(
            "age_plausible",
            lambda r: r["birth_year"] is None or r["reference_year"] - r["birth_year"] <= 120,
            description="age over 120",
        ),
        rule(
            "phone_valid",
            lambda r: r["phone_raw"] is None or r["phone_e164"] is not None,
            description="phone is not a valid Ethiopian number",
        ),
        not_null("given_name", severity="warn"),
        not_null("father_name", severity="warn"),
    ]

    def analyst(r: dict[str, Any]) -> dict[str, Any]:
        return {
            "patient_key": r["patient_key"],
            "mrn_token": r["mrn_token"],
            "sex": r["sex"],
            "birth_year": r["birth_year"],
            "birth_month": r["birth_month"],
            "dob_calendar": r["dob_calendar"],
            "dob_confidence": r["dob_confidence"],
            "has_phone": r["phone_e164"] is not None,
        }

    def identity(r: dict[str, Any]) -> dict[str, Any]:
        return {f.name: r[f.name] for f in IDENTITY_SCHEMA}

    return SilverModel(
        name=f"{system}.patient",
        system=system,
        entity="patient",
        transform=transform,
        rules=rules,
        outputs=[
            Output("patient", PATIENT_SCHEMA, ["patient_key"], analyst),
            Output(
                "patient_identity",
                IDENTITY_SCHEMA,
                ["patient_key"],
                identity,
                zone="silver_restricted",
            ),
        ],
        description="Patients: pseudonymised analyst table + restricted identity for the MPI",
    )


# -- encounter --------------------------------------------------------------------------------

ENCOUNTER_SCHEMA = pa.schema(
    [
        ("encounter_id", pa.string()),
        ("patient_key", pa.string()),
        ("encounter_date", pa.date32()),
        ("encounter_date_calendar", pa.string()),
        ("encounter_date_confidence", pa.string()),
        ("ethiopian_fiscal_year", pa.int32()),
        ("facility_name", pa.string()),
        ("mfr_id", pa.string()),
        ("facility_match_status", pa.string()),
        ("facility_match_method", pa.string()),
        ("facility_match_score", pa.float32()),
    ]
)


def encounter_model(spec: EmrSourceSpec) -> SilverModel:
    system = spec.system_id
    date_spec = spec.date_field("encounter_date")
    go_live = date.fromisoformat(spec.go_live_date) if spec.go_live_date else None

    def transform(p: dict[str, Any], meta: dict[str, Any], ctx) -> dict[str, Any]:
        raw_date = _str(p.get("encounter_date"))
        res = (
            resolve_date(
                raw_date,
                date_spec.calendar,
                reference=_reference_date(meta),
                not_before=go_live,
                prefer=date_spec.prefer,
            )
            if raw_date
            else None
        )
        facility = _str(p.get("facility_name"))
        match = ctx.registry.match(facility, region=spec.default_region) if facility else None
        enc_date = res.gregorian if res else None
        pid = _str(p.get("patient_id"))
        return {
            "encounter_id": _str(p.get("encounter_id")),
            "patient_key": ctx.pii.token("patient", system, pid) if pid else None,
            "encounter_date": enc_date,
            "encounter_date_calendar": res.calendar if res else None,
            "encounter_date_confidence": res.confidence if res else None,
            "ethiopian_fiscal_year": ethiopian_fiscal_year(enc_date) if enc_date else None,
            "facility_name": facility,
            "mfr_id": match.mfr_id if match and match.ok else None,
            "facility_match_status": match.status if match else "unmatched",
            "facility_match_method": match.method if match else "none",
            "facility_match_score": match.score if match else None,
        }

    rules = [
        not_null("patient_key"),
        rule(
            "encounter_date_resolved",
            lambda r: r["encounter_date"] is not None,
            "error",
            "encounter date missing, unreadable or ambiguous between EC and GC",
        ),
        rule(
            "facility_matched",
            lambda r: r["facility_match_status"] == "matched",
            description="facility not matched to the MFR (unmatched or needs review)",
        ),
    ]

    return SilverModel(
        name=f"{system}.encounter",
        system=system,
        entity="encounter",
        transform=transform,
        rules=rules,
        outputs=[
            Output(
                "encounter",
                ENCOUNTER_SCHEMA,
                ["encounter_id"],
                lambda r: {f.name: r[f.name] for f in ENCOUNTER_SCHEMA},
            ),
        ],
        description="Encounters with resolved dates and MFR facility IDs",
    )


# -- diagnosis --------------------------------------------------------------------------------

DIAGNOSIS_SCHEMA = pa.schema(
    [
        ("diagnosis_id", pa.string()),
        ("encounter_id", pa.string()),
        ("code_raw", pa.string()),
        ("description_raw", pa.string()),
        ("icd10_code", pa.string()),
        ("coding_method", pa.string()),
        ("idsr_disease", pa.string()),
    ]
)


def diagnosis_model(spec: EmrSourceSpec) -> SilverModel:
    system = spec.system_id

    def transform(p: dict[str, Any], meta: dict[str, Any], ctx) -> dict[str, Any]:
        code, desc = _str(p.get("code")), _str(p.get("description"))
        coding = ctx.terminology.code(code, desc)
        return {
            "diagnosis_id": _str(p.get("diagnosis_id")),
            "encounter_id": _str(p.get("encounter_id")),
            "code_raw": code,
            "description_raw": desc,
            "icd10_code": coding.icd10_code,
            "coding_method": coding.method,
            "idsr_disease": coding.idsr_disease,
        }

    rules = [
        not_null("encounter_id"),
        rule(
            "diagnosis_coded",
            lambda r: r["coding_method"] != "unmapped",
            description="diagnosis could not be mapped to ICD-10; add it to diagnosis_map.csv",
        ),
    ]

    return SilverModel(
        name=f"{system}.diagnosis",
        system=system,
        entity="diagnosis",
        transform=transform,
        rules=rules,
        outputs=[
            Output(
                "diagnosis",
                DIAGNOSIS_SCHEMA,
                ["diagnosis_id"],
                lambda r: {f.name: r[f.name] for f in DIAGNOSIS_SCHEMA},
            ),
        ],
        description="Diagnoses coded to ICD-10 with IDSR priority disease",
    )


def models(spec: EmrSourceSpec) -> list[SilverModel]:
    return [patient_model(spec), encounter_model(spec), diagnosis_model(spec)]
