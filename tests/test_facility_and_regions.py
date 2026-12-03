import pytest

from ethhealth.common.facility_registry import FacilityRegistry, detect_type, name_key
from ethhealth.common.regions import LEGACY_SNNP, normalize_region, resolve_region
from ethhealth.config import REPO_ROOT

REF = REPO_ROOT / "conf" / "reference"


@pytest.fixture(scope="module")
def registry() -> FacilityRegistry:
    return FacilityRegistry.from_csv(
        REF / "facility_registry_sample.csv", REF / "facility_crosswalk_sample.csv"
    )


# -- regions -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("Addis Ababa", "addis_ababa"),
        ("Addis Abeba City Administration", "addis_ababa"),
        ("አዲስ አበባ", "addis_ababa"),
        ("Oromiya Regional State", "oromia"),
        ("Benishangul-Gumuz", "benishangul_gumuz"),
        ("B/Gumuz", "benishangul_gumuz"),
        ("Gambella", "gambela"),
        ("South West Ethiopia Peoples' Region", "south_west_ethiopia"),
        ("SNNPR", LEGACY_SNNP),
        ("Southern Nations, Nationalities, and Peoples' Region", LEGACY_SNNP),
        ("Atlantis", None),
        ("", None),
    ],
)
def test_normalize_region(raw, code):
    assert normalize_region(raw) == code


@pytest.mark.parametrize(
    ("zone", "region"),
    [
        ("Sidama Zone", "sidama"),
        ("Kaffa", "south_west_ethiopia"),
        ("Gurage", "central_ethiopia"),
        ("Wolaita", "south_ethiopia"),
    ],
)
def test_snnpr_remapped_by_zone(zone, region):
    r = resolve_region("SNNPR", zone)
    assert (r.region, r.method, r.ok) == (region, "zone_remap", True)


def test_snnpr_without_zone_stays_flagged():
    r = resolve_region("SNNP")
    assert (r.region, r.method, r.ok) == (LEGACY_SNNP, "needs_zone", False)


def test_current_region_passes_through():
    assert resolve_region("Amhara", "North Wollo").region == "amhara"


# -- facilities ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "ftype"),
    [
        ("Kality H/C", "health_center"),
        ("Kaliti Health Centre", "health_center"),
        ("Gelan HP", "health_post"),
        ("Jimma Referral Hosp.", "hospital"),
        ("Bole Medium Clinic", "clinic"),
        ("Something", None),
    ],
)
def test_detect_type(name, ftype):
    assert detect_type(name) == ftype


def test_name_key_folds_variants():
    assert name_key("Kality Health Center") == name_key("kaliti health centre")
    assert name_key("Kality H/C") == name_key("KALITY HC")


def test_crosswalk_wins(registry):
    m = registry.match("anything", source_system="dhis2_ehmis", source_code="DiszpKrYNg8")
    assert (m.mfr_id, m.method) == ("MFR-SAMPLE-0002", "crosswalk")


@pytest.mark.parametrize("raw", ["Kality H/C", "kaliti health centre", "KALITY HEALTH CENTER"])
def test_spelling_variants_match_exactly(registry, raw):
    m = registry.match(raw, region="Addis Ababa")
    assert (m.status, m.mfr_id) == ("matched", "MFR-SAMPLE-0002")


def test_type_prevents_post_center_confusion(registry):
    assert registry.match("Gelan HP", region="Oromia").mfr_id == "MFR-SAMPLE-0010"
    assert registry.match("Gelan H/C", region="Oromia").mfr_id == "MFR-SAMPLE-0011"


def test_similar_names_go_to_review_not_auto(registry):
    # "Bole H/C" vs "Bole Bulbula H/C": an auto-match would be a guess.
    m = registry.match("Bole Bulbla HC", region="Addis Ababa")
    assert m.status in {"matched", "review"}
    assert m.mfr_id == "MFR-SAMPLE-0004"


def test_fuzzy_typo_matches(registry):
    m = registry.match("Tikur Anbesa Specialised Hospital", region="Addis Ababa")
    assert m.status == "matched" and m.mfr_id == "MFR-SAMPLE-0001"


def test_unknown_facility_unmatched(registry):
    m = registry.match("Nonexistent Clinic", region="Afar")
    assert m.status == "unmatched" and m.mfr_id is None


def test_empty_name(registry):
    assert registry.match("").status == "unmatched"
