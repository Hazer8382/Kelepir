"""Time helpers. All timestamps are timezone-aware and expressed in Europe/Istanbul.

DB convention (docs/contracts.md): timestamps are stored as ISO-8601 text produced by
:func:`to_db` (fixed width, microseconds, ``+03:00`` offset), so lexical order equals
chronological order and plain string comparison works in SQL.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo

TIMEZONE_NAME = "Europe/Istanbul"


@cache
def tr_tz() -> ZoneInfo:
    """The Europe/Istanbul zone (needs the ``tzdata`` package on Windows)."""
    return ZoneInfo(TIMEZONE_NAME)


def now() -> datetime:
    """Current time, aware, in Europe/Istanbul."""
    return datetime.now(tr_tz())


def to_tr(dt: datetime) -> datetime:
    """Convert to Europe/Istanbul; naive datetimes are interpreted as Istanbul local time."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tr_tz())
    return dt.astimezone(tr_tz())


def to_db(dt: datetime | None) -> str | None:
    """Serialize a datetime for SQLite (fixed-width ISO-8601 in Istanbul time)."""
    if dt is None:
        return None
    return to_tr(dt).isoformat(timespec="microseconds")


def from_db(value: str | None) -> datetime | None:
    """Parse a timestamp written by :func:`to_db` (or any ISO-8601 string)."""
    if value is None or value == "":
        return None
    return to_tr(datetime.fromisoformat(value))


def date_to_db(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def date_from_db(value: str | None) -> date | None:
    if value is None or value == "":
        return None
    return date.fromisoformat(value[:10])


def start_of_day(dt: datetime | None = None) -> datetime:
    """Midnight (Istanbul) of the given moment's day (default: today)."""
    base = to_tr(dt) if dt is not None else now()
    return datetime.combine(base.date(), time(0, 0), tzinfo=tr_tz())


def days_ago(days: float, *, reference: datetime | None = None) -> datetime:
    """``reference`` (default now) minus ``days`` days."""
    return (to_tr(reference) if reference is not None else now()) - timedelta(days=days)


def in_window(t: time, start: time, end: time) -> bool:
    """True if ``t`` lies in [start, end); windows may wrap midnight (e.g. 23:00-08:00)."""
    if start <= end:
        return start <= t < end
    return t >= start or t < end
