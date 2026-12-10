from datetime import date
from decimal import Decimal

import pytest

from solution.normalize import (norm_header, parse_date, parse_decimal, parse_enum,
                                parse_phone, parse_ts, to_ist)


@pytest.mark.parametrize("raw", [
    "9876543210", "+91 98765 43210", "09876543210", "91-98765-43210",
    "(+91) 9876543210", "+919876543210",
])
def test_phone_all_generator_formats(raw):
    assert parse_phone(raw) == "+919876543210"


@pytest.mark.parametrize("raw", [
    "987654321",        # 9 digits
    "5876543210",       # starts with 5
    "022-2345-6789",    # landline: 11 digits with 0 -> 2234567890, starts with 2
    "N/A",              # present but no digits
    "+1 415 555 0134",  # US number, 11 digits not starting with 0
])
def test_phone_invalid(raw):
    assert parse_phone(raw) is None


@pytest.mark.parametrize("raw", ["2026-12-01", "01/12/2026", "01-12-2026", "01-Dec-2026", "01-DEC-2026"])
def test_date_formats_are_day_first(raw):
    assert parse_date(raw) == date(2026, 12, 1)


@pytest.mark.parametrize("raw", ["31/02/2026", "2026-13-01", "soon", "TBD", "01-Foo-2026", ""])
def test_date_invalid(raw):
    assert parse_date(raw) is None


@pytest.mark.parametrize("raw,expected", [
    ("12345", "12345.00"), ("12345.678", "12345.68"), ("12345.675", "12345.68"),
    ("₹27,554", "27554.00"), ("Rs. 1234", "1234.00"), ("rs1234", "1234.00"),
    ("INR 18678.3", "18678.30"), ("inr 0", "0.00"),
])
def test_decimal_valid(raw, expected):
    assert parse_decimal(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", ["N/A", "-", "twelve thousand", "-500", "₹"])
def test_decimal_invalid(raw):
    assert parse_decimal(raw) is None


def test_enum_case_insensitive_stored_lower():
    langs = ["en", "hi", "ta"]
    assert parse_enum("HI", langs) == "hi"
    assert parse_enum("Hindi", langs) is None


def test_header_normalisation():
    assert norm_header("  Mobile_No ") == "mobile no"
    assert norm_header("Insured   Name") == "insured name"
    assert norm_header("policy__number") == "policy number"


def test_timestamp_three_forms_agree():
    utc = parse_ts("2026-10-03T04:31:00Z")
    assert utc is not None
    assert utc == parse_ts("2026-10-03T10:01:00+05:30")
    assert utc == parse_ts("2026-10-03 10:01:00")  # naive means IST
    assert to_ist(utc).isoformat() == "2026-10-03T10:01:00+05:30"


@pytest.mark.parametrize("raw", ["yesterday", None, 123])
def test_timestamp_invalid(raw):
    assert parse_ts(raw) is None
