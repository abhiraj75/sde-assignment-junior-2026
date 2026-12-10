"""Pure value parsers: return the clean value, or None if invalid."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

IST = timezone(timedelta(hours=5, minutes=30))  # fixed offset: India has no DST

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

# Accepted date formats -> (day, month, year)
_DATE_PATTERNS = [
    (re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})"), lambda m: (m[3], m[2], m[1])),  # YYYY-MM-DD
    (re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})"), lambda m: (m[1], m[2], m[3])),  # DD/MM/YYYY
    (re.compile(r"(\d{1,2})-(\d{1,2})-(\d{4})"), lambda m: (m[1], m[2], m[3])),  # DD-MM-YYYY
    (re.compile(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})"), lambda m: (m[1], m[2], m[3])),  # DD-Mon-YYYY
]
_CURRENCY_PREFIX = re.compile(r"^(₹|rs\.?|inr)\s*", re.IGNORECASE)
_PLAIN_NUMBER = re.compile(r"\d+(\.\d+)?")


def norm_header(header: str) -> str:
    """'  Mobile_No ' -> 'mobile no'."""
    return re.sub(r"[_\s]+", " ", header.lower().strip())


def parse_phone(raw: str) -> str | None:
    """Any Indian mobile format -> '+91XXXXXXXXXX'."""
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    return None


def parse_date(raw: str) -> date | None:
    """Day-first date in any accepted format."""
    for pattern, parts in _DATE_PATTERNS:
        m = pattern.fullmatch(raw)
        if not m:
            continue
        day, month, year = parts(m)
        month_num = MONTHS.get(month.lower()) if month.isalpha() else int(month)
        if month_num is None:
            return None
        try:
            return date(int(year), month_num, int(day))
        except ValueError:  # impossible date, e.g. 31/02
            return None
    return None


def parse_decimal(raw: str) -> Decimal | None:
    """'₹12,345' / 'Rs. 12345' / 'INR 12345.6' -> Decimal, 2 places."""
    number = _CURRENCY_PREFIX.sub("", raw).replace(",", "")
    if not _PLAIN_NUMBER.fullmatch(number):  # rejects '-', 'N/A', negatives
        return None
    return Decimal(number).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def parse_enum(raw: str, values: list[str]) -> str | None:
    """Case-insensitive match, returned lower-case."""
    value = raw.lower()
    return value if value in {v.lower() for v in values} else None


def parse_ts(raw: object) -> int | None:
    """'...Z' / '...+05:30' / naive (IST) -> epoch seconds."""
    if not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)
    return int(dt.timestamp())


def to_ist(epoch: int) -> datetime:
    """Epoch seconds -> IST datetime."""
    return datetime.fromtimestamp(epoch, IST)
