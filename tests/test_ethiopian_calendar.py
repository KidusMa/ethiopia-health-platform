from datetime import date, timedelta

import pytest

from ethhealth.common.ethiopian_calendar import (
    EthiopianDate,
    InvalidEthiopianDate,
    days_in_month,
    ethiopian_fiscal_year,
    is_leap_year,
    parse_dhis2_period,
    parse_parts,
    resolve_date,
    to_ethiopian,
    to_gregorian,
)


@pytest.mark.parametrize(
    ("ec", "gc"),
    [
        ((2017, 1, 1), date(2024, 9, 11)),  # New Year 2017 EC
        ((2016, 1, 1), date(2023, 9, 12)),  # New Year before a Gregorian leap year
        ((2015, 13, 6), date(2023, 9, 11)),  # Pagume 6 in a leap year
        ((2016, 4, 28), date(2024, 1, 7)),  # Genna: Tahsas 28 in the year before a GC leap
        ((2016, 5, 11), date(2024, 1, 20)),  # Timket (Epiphany) in a Gregorian leap year
        ((1888, 6, 23), date(1896, 3, 1)),  # Battle of Adwa
    ],
)
def test_known_dates(ec, gc):
    assert to_gregorian(*ec) == gc
    assert to_ethiopian(gc) == EthiopianDate(*ec)


def test_round_trip_every_day_1900_to_2100():
    start = date(1900, 1, 1)
    for i in range((date(2100, 12, 31) - start).days + 1):
        g = start + timedelta(days=i)
        assert to_ethiopian(g).to_gregorian() == g


def test_leap_years_and_pagume():
    assert is_leap_year(2015) and not is_leap_year(2016)
    assert days_in_month(2015, 13) == 6
    assert days_in_month(2016, 13) == 5
    with pytest.raises(InvalidEthiopianDate):
        EthiopianDate(2016, 13, 6)
    with pytest.raises(InvalidEthiopianDate):
        EthiopianDate(2016, 14, 1)


def test_month_name_and_str():
    d = EthiopianDate(2017, 1, 1)
    assert d.month_name == "Meskerem"
    assert str(d) == "1 Meskerem 2017 EC"


@pytest.mark.parametrize(
    ("raw", "parts"),
    [
        ("2017-02-10", (2017, 2, 10)),
        ("2017/2/10", (2017, 2, 10)),
        ("10/02/2017", (2017, 2, 10)),  # day-first, as written in Ethiopia
        ("20170210", (2017, 2, 10)),
        ("2017-02-10T08:30:00", (2017, 2, 10)),
        ("", None),
        ("not a date", None),
        (None, None),
    ],
)
def test_parse_parts(raw, parts):
    assert parse_parts(raw) == parts


class TestResolveDate:
    def test_declared_ethiopian(self):
        r = resolve_date("2017-01-01", "ethiopian")
        assert r.gregorian == date(2024, 9, 11) and r.confidence == "declared"

    def test_declared_ethiopian_invalid(self):
        assert resolve_date("2017-01-31", "ethiopian").confidence == "invalid"

    def test_declared_gregorian_rejects_month_13(self):
        r = resolve_date("1985-13-03", "gregorian")
        assert r.confidence == "invalid" and "looks Ethiopian" in r.reason

    def test_mixed_month_13_is_certainly_ethiopian(self):
        r = resolve_date("1985-13-03", "mixed")
        assert (r.calendar, r.confidence) == ("ethiopian", "certain")
        assert r.gregorian == date(1993, 9, 8)

    def test_mixed_day_31_is_certainly_gregorian(self):
        r = resolve_date("2024-01-31", "mixed")
        assert (r.calendar, r.confidence) == ("gregorian", "certain")

    def test_mixed_future_reading_dropped(self):
        # Read as Ethiopian, Hidar 20 2017 = 2024-11-29: after the record was captured.
        r = resolve_date("2017-03-20", "mixed", reference=date(2024, 10, 25))
        assert r.calendar == "gregorian" and r.confidence == "inferred"
        assert r.gregorian == date(2017, 3, 20)

    def test_mixed_outside_window_in_both(self):
        r = resolve_date("2030-01-01", "mixed", reference=date(2024, 10, 25))
        assert r.confidence == "invalid" and len(r.candidates) == 2

    def test_mixed_not_before_resolves_encounter(self):
        r = resolve_date(
            "2017-02-10", "mixed", reference=date(2024, 10, 25), not_before=date(2020, 1, 1)
        )
        assert r.gregorian == date(2024, 10, 20) and r.calendar == "ethiopian"

    def test_mixed_ambiguous_is_not_guessed(self):
        r = resolve_date("2017-02-10", "mixed", reference=date(2024, 10, 25))
        assert r.confidence == "ambiguous" and r.gregorian is None
        assert r.candidates == (date(2017, 2, 10), date(2024, 10, 20))

    def test_unparseable(self):
        assert not resolve_date("tomorrow", "mixed").ok


class TestDhis2Periods:
    def test_ethiopian_month(self):
        p = parse_dhis2_period("201701")
        assert (p.start, p.end) == (date(2024, 9, 11), date(2024, 10, 10))

    def test_ethiopian_pagume(self):
        p = parse_dhis2_period("201613")
        assert (p.start, p.end) == (date(2024, 9, 6), date(2024, 9, 10))

    def test_ethiopian_q4_includes_pagume(self):
        p = parse_dhis2_period("2017Q4")
        assert p.end == date(2025, 9, 10)

    def test_ethiopian_year_is_contiguous(self):
        a, b = parse_dhis2_period("2016"), parse_dhis2_period("2017")
        assert b.start - a.end == timedelta(days=1)

    def test_gregorian_month_and_week(self):
        assert parse_dhis2_period("202402", "gregorian").end == date(2024, 2, 29)
        w = parse_dhis2_period("2024W1", "gregorian")
        assert (w.start, w.end) == (date(2024, 1, 1), date(2024, 1, 7))

    def test_ethiopian_weekly_rejected(self):
        with pytest.raises(ValueError):
            parse_dhis2_period("2017W1")

    def test_unknown_format(self):
        with pytest.raises(ValueError):
            parse_dhis2_period("2017BiW1")


def test_fiscal_year():
    assert ethiopian_fiscal_year(date(2024, 7, 8)) == 2017  # Hamle 1, 2016 EC
    assert ethiopian_fiscal_year(date(2024, 7, 7)) == 2016  # Sene 30, 2016 EC
    assert ethiopian_fiscal_year(date(2025, 7, 7)) == 2017
