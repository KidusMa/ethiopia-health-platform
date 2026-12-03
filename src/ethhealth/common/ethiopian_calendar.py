"""Ethiopian (Ge'ez) calendar support.

The Ethiopian calendar has 12 months of 30 days plus Pagume, a 13th month of 5 days
(6 in a leap year). An Ethiopian leap year is one where ``year % 4 == 3``; it precedes a
Gregorian leap year, which is why Ethiopian New Year (Meskerem 1) falls on 11 September
most years and on 12 September before a Gregorian leap year.

Conversion goes through the Julian Day Number (JDN), which makes it exact and
reversible for every date. All public functions are pure and safe to call from
Spark/Polars UDFs.

Main entry points
-----------------
* :class:`EthiopianDate` -- validated date value with ``to_gregorian`` / ``from_gregorian``.
* :func:`resolve_date` -- turn a raw source value into a Gregorian date, using the calendar
  the source declares, or inferring it for ``mixed`` sources, and saying how sure it is.
* :func:`parse_dhis2_period` -- DHIS2 period IDs (``201703``, ``2017Q1``, ...) to date ranges.
* :func:`ethiopian_fiscal_year` -- EFY used in Ministry of Health reporting (Hamle 1 - Sene 30).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

# JDN of the day before 1 Meskerem 1 (Amete Mihret epoch), so that
# jdn = _EPOCH + 365*(y-1) + y//4 + 30*(m-1) + d
_EPOCH = 1724220
_JDN_ORDINAL_OFFSET = 1721425  # date.toordinal() + offset == JDN

MONTH_NAMES = (
    "Meskerem",
    "Tikimt",
    "Hidar",
    "Tahsas",
    "Tir",
    "Yekatit",
    "Megabit",
    "Miyazya",
    "Ginbot",
    "Sene",
    "Hamle",
    "Nehase",
    "Pagume",
)

Calendar = Literal["ethiopian", "gregorian"]
CalendarHint = Literal["ethiopian", "gregorian", "mixed"]


class InvalidEthiopianDate(ValueError):
    """Raised for impossible Ethiopian dates such as Pagume 7 or month 14."""


def is_leap_year(year: int) -> bool:
    """Ethiopian leap year (Pagume has 6 days)."""
    return year % 4 == 3


def days_in_month(year: int, month: int) -> int:
    if not 1 <= month <= 13:
        raise InvalidEthiopianDate(f"month must be 1..13, got {month}")
    if month < 13:
        return 30
    return 6 if is_leap_year(year) else 5


def is_valid(year: int, month: int, day: int) -> bool:
    return 1 <= month <= 13 and 1 <= day <= days_in_month(year, month) and year >= 1


@dataclass(frozen=True, order=True, slots=True)
class EthiopianDate:
    year: int
    month: int
    day: int

    def __post_init__(self) -> None:
        if not is_valid(self.year, self.month, self.day):
            raise InvalidEthiopianDate(f"{self.year:04d}-{self.month:02d}-{self.day:02d}")

    # -- conversion -------------------------------------------------------------
    def to_jdn(self) -> int:
        y, m, d = self.year, self.month, self.day
        return _EPOCH + 365 * (y - 1) + y // 4 + 30 * (m - 1) + d

    @classmethod
    def from_jdn(cls, jdn: int) -> EthiopianDate:
        # Days since the epoch, grouped into 4-year cycles of 1461 days.
        # Within a cycle the leap year is the third (year % 4 == 3).
        n = jdn - _EPOCH - 1  # 0-based day number from 1 Meskerem 1
        cycle, r = divmod(n + 365, 1461)  # shift so each cycle ends on the leap year
        year_in_cycle = min(r // 365, 3)
        year = 4 * cycle + year_in_cycle
        day_of_year = r - 365 * year_in_cycle
        return cls(year, day_of_year // 30 + 1, day_of_year % 30 + 1)

    def to_gregorian(self) -> date:
        return date.fromordinal(self.to_jdn() - _JDN_ORDINAL_OFFSET)

    @classmethod
    def from_gregorian(cls, value: date) -> EthiopianDate:
        return cls.from_jdn(value.toordinal() + _JDN_ORDINAL_OFFSET)

    @classmethod
    def today(cls) -> EthiopianDate:
        return cls.from_gregorian(date.today())

    # -- helpers ----------------------------------------------------------------
    @property
    def month_name(self) -> str:
        return MONTH_NAMES[self.month - 1]

    def isoformat(self) -> str:
        return f"{self.year:04d}-{self.month:02d}-{self.day:02d}"

    def __str__(self) -> str:
        return f"{self.day} {self.month_name} {self.year} EC"


def to_gregorian(year: int, month: int, day: int) -> date:
    return EthiopianDate(year, month, day).to_gregorian()


def to_ethiopian(value: date) -> EthiopianDate:
    return EthiopianDate.from_gregorian(value)


def _gregorian_valid(y: int, m: int, d: int) -> bool:
    try:
        date(y, m, d)
    except ValueError:
        return False
    return True


# -----------------------------------------------------------------------------
# Raw value parsing and calendar resolution
# -----------------------------------------------------------------------------

_YMD = re.compile(r"^\s*(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s].*)?$")
_DMY = re.compile(r"^\s*(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?:\s.*)?$")
_COMPACT = re.compile(r"^\s*(\d{4})(\d{2})(\d{2})\s*$")


def parse_parts(value: object) -> tuple[int, int, int] | None:
    """Split a raw date into (year, month, day) without assuming a calendar.

    Accepts YYYY-MM-DD (also / or . separators, optional time), DD/MM/YYYY (day-first,
    as written in Ethiopia) and YYYYMMDD. Returns ``None`` when the value is not a date.
    """
    if value is None:
        return None
    if isinstance(value, date):
        return value.year, value.month, value.day
    text = str(value).strip()
    if not text:
        return None
    for pattern, order in ((_YMD, "ymd"), (_COMPACT, "ymd"), (_DMY, "dmy")):
        m = pattern.match(text)
        if m:
            a, b, c = (int(g) for g in m.groups())
            return (a, b, c) if order == "ymd" else (c, b, a)
    return None


Confidence = Literal["declared", "certain", "inferred", "assumed", "ambiguous", "invalid"]


@dataclass(frozen=True, slots=True)
class DateResolution:
    """Outcome of resolving one raw value. Silver keeps all fields for lineage."""

    raw: str | None
    gregorian: date | None
    calendar: Calendar | None
    confidence: Confidence
    reason: str = ""
    candidates: tuple[date, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.gregorian is not None


def resolve_date(
    value: object,
    calendar: CalendarHint,
    *,
    reference: date | None = None,
    not_before: date | None = None,
    prefer: Calendar | None = None,
    future_tolerance_days: int = 1,
) -> DateResolution:
    """Resolve a raw source date to a Gregorian ``date``.

    * ``calendar="ethiopian"`` / ``"gregorian"``: the source's declared calendar is used.
      The value is still validated (``confidence="declared"``).
    * ``calendar="mixed"``: both readings are tried.
        - Only one reading is valid (e.g. month 13 => Ethiopian, day 31 => Gregorian):
          ``certain``.
        - Both are valid: any reading later than ``reference`` (normally the record's
          capture or ingestion time) is impossible and dropped. If one remains it is
          ``inferred``; otherwise the result is ``ambiguous`` and ``gregorian`` is ``None``
          so Silver routes it to quarantine instead of guessing.
        - ``not_before`` drops readings earlier than a known lower bound, such as the
          EMR go-live date for encounter dates. Readings 7-8 years apart are then
          usually separable.
        - ``prefer`` resolves what is still ambiguous to that calendar, with
          ``confidence="assumed"`` so it stays visible (for example, birth dates in an EMR
          whose UI captures Gregorian but whose legacy imports were Ethiopian).
    """
    raw = None if value is None else str(value)
    parts = parse_parts(value)
    if parts is None:
        return DateResolution(raw, None, None, "invalid", "not a recognisable date")
    y, m, d = parts

    ec_ok = is_valid(y, m, d)
    gc_ok = _gregorian_valid(y, m, d)

    if calendar == "ethiopian":
        if not ec_ok:
            return DateResolution(raw, None, None, "invalid", "invalid Ethiopian date")
        return DateResolution(raw, to_gregorian(y, m, d), "ethiopian", "declared")
    if calendar == "gregorian":
        if not gc_ok:
            reason = "invalid Gregorian date" + (" (looks Ethiopian)" if ec_ok else "")
            return DateResolution(raw, None, None, "invalid", reason)
        return DateResolution(raw, date(y, m, d), "gregorian", "declared")

    # mixed
    if ec_ok and not gc_ok:
        return DateResolution(
            raw, to_gregorian(y, m, d), "ethiopian", "certain", "only valid as Ethiopian"
        )
    if gc_ok and not ec_ok:
        return DateResolution(raw, date(y, m, d), "gregorian", "certain", "only valid as Gregorian")
    if not (ec_ok or gc_ok):
        return DateResolution(raw, None, None, "invalid", "invalid in both calendars")

    as_ec, as_gc = to_gregorian(y, m, d), date(y, m, d)
    upper = reference + timedelta(days=future_tolerance_days) if reference else date.max
    lower = not_before or date.min

    def possible(x: date) -> bool:
        return lower <= x <= upper

    ec_possible, gc_possible = possible(as_ec), possible(as_gc)
    if ec_possible and not gc_possible:
        return DateResolution(
            raw, as_ec, "ethiopian", "inferred", "Gregorian reading is outside the plausible window"
        )
    if gc_possible and not ec_possible:
        return DateResolution(
            raw, as_gc, "gregorian", "inferred", "Ethiopian reading is outside the plausible window"
        )
    if not (ec_possible or gc_possible):
        return DateResolution(
            raw, None, None, "invalid", "outside the plausible window", candidates=(as_gc, as_ec)
        )
    if prefer is not None:
        chosen = as_ec if prefer == "ethiopian" else as_gc
        return DateResolution(
            raw,
            chosen,
            prefer,
            "assumed",
            f"valid in both calendars; {prefer} assumed",
            candidates=(as_gc, as_ec),
        )
    return DateResolution(
        raw, None, None, "ambiguous", "valid in both calendars", candidates=(as_gc, as_ec)
    )


# -----------------------------------------------------------------------------
# DHIS2 periods and fiscal year
# -----------------------------------------------------------------------------

PeriodType = Literal["daily", "weekly", "monthly", "quarterly", "yearly"]


@dataclass(frozen=True, slots=True)
class Period:
    period_id: str
    period_type: PeriodType
    calendar: Calendar
    start: date  # Gregorian, inclusive
    end: date  # Gregorian, inclusive


_P_DAILY = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_P_MONTHLY = re.compile(r"^(\d{4})(\d{2})$")
_P_QUARTERLY = re.compile(r"^(\d{4})Q([1-4])$")
_P_WEEKLY = re.compile(r"^(\d{4})W(\d{1,2})$")
_P_YEARLY = re.compile(r"^(\d{4})$")


def _ec_range(y1: int, m1: int, y2: int, m2: int) -> tuple[date, date]:
    start = to_gregorian(y1, m1, 1)
    end = to_gregorian(y2, m2, days_in_month(y2, m2))
    return start, end


def parse_dhis2_period(period_id: str, calendar: Calendar = "ethiopian") -> Period:
    """Convert a DHIS2 period ID to a Gregorian date range.

    For an Ethiopian-calendar instance, ``201701`` is Meskerem 2017 EC (Sep-Oct 2024).
    Ethiopian quarters are Q1 = months 1-3 ... Q4 = months 10-12 plus Pagume, so no day
    is lost. Check how your DHIS2 instance assigns Pagume and adjust if it differs.
    Weekly periods are supported for ISO (Gregorian) weeks only.
    """
    pid = period_id.strip()

    if m := _P_DAILY.match(pid):
        y, mo, d = (int(x) for x in m.groups())
        day = to_gregorian(y, mo, d) if calendar == "ethiopian" else date(y, mo, d)
        return Period(pid, "daily", calendar, day, day)

    if m := _P_MONTHLY.match(pid):
        y, mo = int(m[1]), int(m[2])
        if calendar == "ethiopian":
            start, end = _ec_range(y, mo, y, mo)
        else:
            start = date(y, mo, 1)
            end = (date(y + (mo == 12), mo % 12 + 1, 1)) - timedelta(days=1)
        return Period(pid, "monthly", calendar, start, end)

    if m := _P_QUARTERLY.match(pid):
        y, q = int(m[1]), int(m[2])
        first = 3 * (q - 1) + 1
        if calendar == "ethiopian":
            last = 13 if q == 4 else first + 2
            start, end = _ec_range(y, first, y, last)
        else:
            start = date(y, first, 1)
            end = date(y + (q == 4), (first + 2) % 12 + 1, 1) - timedelta(days=1)
        return Period(pid, "quarterly", calendar, start, end)

    if m := _P_WEEKLY.match(pid):
        if calendar != "gregorian":
            raise ValueError("weekly periods are only supported for ISO (Gregorian) weeks")
        y, w = int(m[1]), int(m[2])
        start = date.fromisocalendar(y, w, 1)
        return Period(pid, "weekly", calendar, start, start + timedelta(days=6))

    if m := _P_YEARLY.match(pid):
        y = int(m[1])
        if calendar == "ethiopian":
            start, end = _ec_range(y, 1, y, 13)
        else:
            start, end = date(y, 1, 1), date(y, 12, 31)
        return Period(pid, "yearly", calendar, start, end)

    raise ValueError(f"unsupported DHIS2 period id: {period_id!r}")


def ethiopian_fiscal_year(value: date) -> int:
    """Ethiopian fiscal year (EFY) of a Gregorian date.

    EFY N runs from Hamle 1 of EC year N-1 to Sene 30 of EC year N
    (for example EFY 2017 = 8 July 2024 to 7 July 2025).
    """
    ec = to_ethiopian(value)
    return ec.year + 1 if ec.month >= 11 else ec.year
