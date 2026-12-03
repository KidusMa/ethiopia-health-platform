from datetime import date

import pytest

from ethhealth.common.ethiopian_calendar import resolve_date
from ethhealth.common.text import compact_key, match_key, normalize, transliterate_ethiopic
from ethhealth.config import REPO_ROOT
from ethhealth.silver.pii import (
    MissingKeyError,
    Pseudonymizer,
    normalize_kebele,
    normalize_phone,
    normalize_sex,
)
from ethhealth.silver.quality import RuleSet, between, in_set, matches, not_null, rule
from ethhealth.silver.terminology import Terminology, normalize_icd10

# -- text ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fidel", "latin"),
    [("ተስፋዬ", "tesfaye"), ("አበበ", "abebe"), ("አለሙ", "alemu"), ("አልማዝ", "almaz"), ("ደስታ", "desta")],
)
def test_transliterate(fidel, latin):
    assert transliterate_ethiopic(fidel) == latin


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("ተስፋዬ", "Tesfaye"),
        ("Tesfay", "TESFAYE"),
        ("በቀለ", "Bekele"),
        ("Beqele", "Bekele"),
        ("አበበ ቢቂላ", "Abebe Bikila"),
        ("ሃይለ ማርያም", "Haile Mariam"),
        ("Kality", "Kaliti"),
        ("Gellan", "Gelan"),
    ],
)
def test_match_key_equates_variants(a, b):
    assert match_key(a) == match_key(b)


def test_compact_key_ignores_spacing():
    assert compact_key("Haile Mariam") == compact_key("HaileMariam")


def test_normalize_keeps_script_and_strips_punctuation():
    assert normalize("  አበበ፡ ቢቂላ። ") == "አበበ ቢቂላ"
    assert normalize("") is None and normalize(None) is None


# -- PII -------------------------------------------------------------------------------


def test_tokens_are_stable_domain_separated_and_keyed():
    p = Pseudonymizer("k" * 32)
    assert p.token("patient", "emr", "1") == p.token("patient", "emr", "1")
    assert p.token("patient", "emr", "1") != p.token("mrn", "emr", "1")
    assert p.token("patient", "emr", "1") != Pseudonymizer("j" * 32).token("patient", "emr", "1")
    assert p.token("mrn", None) is None and len(p.token("x", "y")) == 32


@pytest.mark.parametrize("key", [None, "", "short", "generate-with-openssl-rand-hex-32"])
def test_missing_or_weak_key_refused(key):
    with pytest.raises(MissingKeyError):
        Pseudonymizer(key)


@pytest.mark.parametrize(
    ("raw", "e164"),
    [
        ("+251911000001", "+251911000001"),
        ("0911000001", "+251911000001"),
        ("911000001", "+251911000001"),
        ("00251 911 000 001", "+251911000001"),
        ("0711234567", "+251711234567"),  # Safaricom
        ("011-551-2345", "+251115512345"),  # Addis Ababa fixed line
        ("12345", None),
        ("0811000001", None),
        (None, None),
    ],
)
def test_normalize_phone(raw, e164):
    assert normalize_phone(raw) == e164


def test_normalize_sex_and_kebele():
    assert [normalize_sex(v) for v in ("m", "Female", "ወንድ", "ሴት", "X", None)] == [
        "M",
        "F",
        "M",
        "F",
        None,
        None,
    ]
    assert normalize_kebele("Kebele 03") == normalize_kebele("keb. 3") == "kebele 3"


# -- calendar preference -------------------------------------------------------------------


def test_prefer_resolves_ambiguous_as_assumed():
    r = resolve_date("1980-05-14", "mixed", reference=date(2024, 10, 1), prefer="gregorian")
    assert (r.gregorian, r.confidence) == (date(1980, 5, 14), "assumed")
    certain = resolve_date("1985-13-03", "mixed", prefer="gregorian")
    assert certain.calendar == "ethiopian" and certain.confidence == "certain"


# -- terminology -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("B54", "B54"),
        ("b54.0", "B54.0"),
        ("B540", "B54.0"),
        (" a09 ", "A09"),
        ("U07.1", "U07.1"),
        ("malaria", None),
        ("123", None),
        (None, None),
    ],
)
def test_normalize_icd10(raw, code):
    assert normalize_icd10(raw) == code


@pytest.fixture(scope="module")
def terms() -> Terminology:
    return Terminology.from_dir(REPO_ROOT / "conf" / "reference")


def test_terminology_paths(terms):
    assert terms.code("B50.9").idsr_disease == "malaria"
    local = terms.code("malaria")
    assert (local.icd10_code, local.method, local.idsr_disease) == ("B54", "local_term", "malaria")
    assert terms.code(None, "ወባ").icd10_code == "B54"  # Amharic free text
    assert terms.code("A00.1").idsr_disease == "cholera"
    assert terms.code("I10").idsr_disease is None
    assert terms.code("ZZZ", "headache").method == "unmapped"


def test_idsr_longest_prefix_wins(terms):
    assert terms.code("A06.0").idsr_disease == "dysentery"
    assert terms.code("A01.0").idsr_disease == "typhoid_fever"


# -- quality rules -------------------------------------------------------------------------------


def test_ruleset_counts_and_severity():
    rs = RuleSet(
        [
            not_null("id"),
            in_set("sex", ["M", "F"]),
            matches("code", r"[A-Z]\d{2}"),
            between("age", 0, 120),
            rule("boom", lambda r: r["missing_field"] > 0),  # crashing rule == failed rule
        ]
    )
    ok = rs.evaluate({"id": 1, "sex": "M", "code": "B54", "age": 30, "missing_field": 1})
    bad = rs.evaluate({"id": None, "sex": "X", "code": "malaria", "age": 200})
    assert ok.passed and not ok.warnings
    assert bad.errors == ["id_not_null"]
    assert bad.warnings == ["sex_in_set", "code_format", "age_range", "boom"]
    stats = {r["rule"]: (r["checked"], r["failed"]) for r in rs.results()}
    assert stats["id_not_null"] == (2, 1) and stats["boom"] == (2, 1)
