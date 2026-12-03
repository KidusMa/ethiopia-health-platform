from datetime import date

from ethhealth.common.text import compact_key
from ethhealth.silver.mpi import candidate_pairs, resolve, score_pair


def person(key, given, father, grandfather=None, sex="M", dob=None, phone=None, kebele=None):
    return {
        "patient_key": key,
        "given_name_key": compact_key(given),
        "father_name_key": compact_key(father),
        "grandfather_name_key": compact_key(grandfather),
        "sex": sex,
        "birth_date": dob,
        "phone_e164": phone,
        "kebele": kebele,
    }


def test_same_person_spelling_variants_link():
    a = person("a", "Tesfaye", "Alemu", "Bekele", dob=date(1980, 5, 14), phone="+251911000001")
    b = person("b", "Tesfay", "Alemu", "Beqele", dob=date(1980, 5, 14), phone="+251911000001")
    assert score_pair(a, b).decision == "link"


def test_cross_script_names_only_go_to_review():
    a = person("a", "Tesfaye", "Alemu", "Bekele")
    b = person("b", "ተስፋዬ", "አለሙ", "በቀለ")
    assert score_pair(a, b).decision == "review"


def test_father_and_son_do_not_link():
    # Son's father name is the father's given name: classic Ethiopian false-positive trap.
    father = person("f", "Alemu", "Bekele", "Desta", dob=date(1955, 3, 1), phone="+251911111111")
    son = person("s", "Tesfaye", "Alemu", "Bekele", dob=date(1980, 5, 14), phone="+251911111111")
    assert score_pair(father, son).decision == "no_link"


def test_sex_disagreement_blocks_link():
    a = person("a", "Almaz", "Haile Mariam", "Desta", sex="F", dob=date(1993, 9, 8))
    b = person("b", "Almaz", "Hailemariam", "Desta", sex="M", dob=date(1993, 9, 8))
    assert score_pair(a, b).decision != "link"


def test_day_month_swap_is_partial_agreement():
    a = person("a", "Almaz", "Haile Mariam", "Desta", sex="F", dob=date(1993, 9, 8))
    b = person("b", "Almaz", "Hailemariam", "Desta", sex="F", dob=date(1993, 8, 9))
    r = score_pair(a, b)
    assert r.agreement["birth_date"] == "partial" and r.decision == "link"


def test_blocking_skips_unrelated_records():
    recs = [
        person("a", "Tesfaye", "Alemu", dob=date(1980, 1, 1)),
        person("b", "Almaz", "Desta", sex="F", dob=date(1993, 1, 1)),
    ]
    assert candidate_pairs(recs) == set()


def test_clusters_are_transitive_and_ids_stable():
    recs = [
        person("k1", "Tesfaye", "Alemu", "Bekele", dob=date(1980, 5, 14), phone="+251911000001"),
        person("k2", "Tesfay", "Alemu", "Bekele", dob=date(1980, 5, 14), phone="+251911000001"),
        person("k3", "Tesfaye", "Alemu", "Bekele", dob=date(1980, 5, 14), kebele="kebele 3"),
        person("k9", "Almaz", "Desta", sex="F"),
    ]
    r1, r2 = resolve(recs), resolve(list(reversed(recs)))
    ids = {x["patient_key"]: x["person_id"] for x in r1.xref}
    assert ids["k1"] == ids["k2"] == ids["k3"] != ids["k9"] and r1.persons == 2
    assert ids == {x["patient_key"]: x["person_id"] for x in r2.xref}  # order-independent
