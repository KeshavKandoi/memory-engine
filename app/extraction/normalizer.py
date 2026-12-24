import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

MONTHS: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

WEEKDAYS: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_ISO_DATE_RE = re.compile(r"^(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})$")
_DMY_TEXT_RE = re.compile(
    r"^(?:the\s+)?(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month>[A-Za-z]+)(?:,?\s+(?P<year>\d{4}))?$",
    re.IGNORECASE,
)
_MDY_TEXT_RE = re.compile(
    r"^(?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(?P<year>\d{4}))?$",
    re.IGNORECASE,
)
_SLASH_DATE_RE = re.compile(r"^(?P<a>\d{1,2})[/-](?P<b>\d{1,2})[/-](?P<year>\d{4})$")
_WEEKDAY_RE = re.compile(
    r"^(?:(?P<qualifier>next|this|coming)\s+)?(?P<weekday>monday|mon|tuesday|tues|tue|wednesday|wed|thursday|thurs|thur|thu|friday|fri|saturday|sat|sunday|sun)$",
    re.IGNORECASE,
)
_IN_DAYS_RE = re.compile(r"^in\s+(?P<count>\d{1,3})\s+days?$", re.IGNORECASE)
_IN_WEEKS_RE = re.compile(r"^in\s+(?P<count>\d{1,2})\s+weeks?$", re.IGNORECASE)
_LEADING_PREP_RE = re.compile(r"^(?:by|on|before|due|until|no later than)\s+", re.IGNORECASE)
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?]+$")
_MULTI_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class DateParseResult:
    status: Literal["resolved", "ambiguous", "invalid"]
    value: date | None
    reason: str | None = None


def normalize_whitespace(value: str) -> str:
    return _MULTI_SPACE_RE.sub(" ", value.strip())


def normalize_entity(value: str) -> str:
    cleaned = _TRAILING_PUNCT_RE.sub("", normalize_whitespace(value))
    lowered = cleaned.casefold()
    if lowered in {"i", "me", "myself"}:
        return "I"
    return cleaned


def normalize_item(value: str) -> str:
    cleaned = _TRAILING_PUNCT_RE.sub("", normalize_whitespace(value))
    return cleaned


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _resolve_year_for_month_day(month: int, day: int, reference_date: date) -> date | None:
    candidate = _safe_date(reference_date.year, month, day)
    if candidate is None:
        return None
    if candidate < reference_date:
        next_year = _safe_date(reference_date.year + 1, month, day)
        if next_year is not None:
            return next_year
    return candidate


def parse_due_date(expression: str, reference_date: date) -> DateParseResult:
    cleaned = _TRAILING_PUNCT_RE.sub("", normalize_whitespace(expression))
    cleaned = _LEADING_PREP_RE.sub("", cleaned).strip()
    if not cleaned:
        return DateParseResult(status="invalid", value=None, reason="empty_date_expression")

    lowered = cleaned.casefold()

    if lowered in {
        "asap",
        "soon",
        "later",
        "sometime",
        "eventually",
        "tbd",
        "next week",
        "next month",
        "end of month",
        "end of week",
        "eod",
        "eow",
    }:
        return DateParseResult(
            status="ambiguous", value=None, reason="underspecified_relative_date"
        )

    if lowered == "today":
        return DateParseResult(status="resolved", value=reference_date)
    if lowered == "tomorrow":
        return DateParseResult(status="resolved", value=reference_date + timedelta(days=1))
    if lowered == "day after tomorrow":
        return DateParseResult(status="resolved", value=reference_date + timedelta(days=2))
    if lowered == "yesterday":
        return DateParseResult(status="resolved", value=reference_date - timedelta(days=1))

    match = _ISO_DATE_RE.match(cleaned)
    if match:
        parsed = _safe_date(
            int(match.group("year")), int(match.group("month")), int(match.group("day"))
        )
        if parsed is None:
            return DateParseResult(status="invalid", value=None, reason="invalid_calendar_date")
        return DateParseResult(status="resolved", value=parsed)

    match = _DMY_TEXT_RE.match(cleaned)
    if match:
        month_num = MONTHS.get(match.group("month").casefold())
        if month_num is None:
            return DateParseResult(status="invalid", value=None, reason="unknown_month")
        day_num = int(match.group("day"))
        year_str = match.group("year")
        if year_str:
            parsed = _safe_date(int(year_str), month_num, day_num)
        else:
            parsed = _resolve_year_for_month_day(month_num, day_num, reference_date)
        if parsed is None:
            return DateParseResult(status="invalid", value=None, reason="invalid_calendar_date")
        return DateParseResult(status="resolved", value=parsed)

    match = _MDY_TEXT_RE.match(cleaned)
    if match:
        month_num = MONTHS.get(match.group("month").casefold())
        if month_num is None:
            return DateParseResult(status="invalid", value=None, reason="unknown_month")
        day_num = int(match.group("day"))
        year_str = match.group("year")
        if year_str:
            parsed = _safe_date(int(year_str), month_num, day_num)
        else:
            parsed = _resolve_year_for_month_day(month_num, day_num, reference_date)
        if parsed is None:
            return DateParseResult(status="invalid", value=None, reason="invalid_calendar_date")
        return DateParseResult(status="resolved", value=parsed)

    match = _SLASH_DATE_RE.match(cleaned)
    if match:
        first = int(match.group("a"))
        second = int(match.group("b"))
        year_num = int(match.group("year"))
        if first <= 12 and second <= 12 and first != second:
            return DateParseResult(
                status="ambiguous", value=None, reason="ambiguous_numeric_date_order"
            )
        if first > 12:
            parsed = _safe_date(year_num, second, first)
        else:
            parsed = _safe_date(year_num, first, second)
        if parsed is None:
            return DateParseResult(status="invalid", value=None, reason="invalid_calendar_date")
        return DateParseResult(status="resolved", value=parsed)

    match = _WEEKDAY_RE.match(cleaned)
    if match:
        target_weekday = WEEKDAYS[match.group("weekday").casefold()]
        qualifier = (match.group("qualifier") or "").casefold()
        delta = (target_weekday - reference_date.weekday()) % 7
        if qualifier == "next":
            delta = delta + 7 if delta < 7 else delta
            if delta == 0:
                delta = 7
        elif delta == 0:
            delta = 0
        return DateParseResult(status="resolved", value=reference_date + timedelta(days=delta))

    match = _IN_DAYS_RE.match(cleaned)
    if match:
        return DateParseResult(
            status="resolved", value=reference_date + timedelta(days=int(match.group("count")))
        )

    match = _IN_WEEKS_RE.match(cleaned)
    if match:
        return DateParseResult(
            status="resolved", value=reference_date + timedelta(weeks=int(match.group("count")))
        )

    return DateParseResult(status="invalid", value=None, reason="unrecognized_date_expression")
