"""Time helpers: DB timestamp format and windows."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from kelepir.core.hashing import content_hash, sha256_bytes, sha256_file, short_hash
from kelepir.core.timeutil import (
    date_from_db,
    from_db,
    in_window,
    now,
    start_of_day,
    to_db,
    to_tr,
)


def test_now_is_istanbul_aware() -> None:
    current = now()
    assert current.tzinfo is not None
    assert current.utcoffset() == timedelta(hours=3)


def test_to_db_is_fixed_width_and_sortable() -> None:
    a = to_tr(datetime(2026, 11, 29, 9, 0, 0))
    b = a + timedelta(microseconds=1)
    c = datetime(2026, 11, 29, 6, 0, 30, tzinfo=timezone.utc)  # 09:00:30 Istanbul
    sa, sb, sc = to_db(a), to_db(b), to_db(c)
    assert sa == "2026-11-29T09:00:00.000000+03:00"
    assert len(sa) == len(sb) == len(sc)
    assert sa < sb < sc
    assert from_db(sc) == c
    assert to_db(None) is None and from_db(None) is None and from_db("") is None


def test_naive_datetimes_are_istanbul_local() -> None:
    naive = datetime(2026, 12, 1, 8, 0)
    assert to_tr(naive).utcoffset() == timedelta(hours=3)
    assert to_tr(naive).hour == 8


def test_in_window_wraps_midnight() -> None:
    quiet_start, quiet_end = time(23, 0), time(8, 0)
    assert in_window(time(23, 30), quiet_start, quiet_end)
    assert in_window(time(7, 59), quiet_start, quiet_end)
    assert not in_window(time(8, 0), quiet_start, quiet_end)
    assert not in_window(time(12, 0), quiet_start, quiet_end)
    assert in_window(time(9, 0), time(8, 0), time(23, 0))


def test_start_of_day_and_dates() -> None:
    sod = start_of_day(to_tr(datetime(2026, 11, 29, 17, 45)))
    assert (sod.hour, sod.minute) == (0, 0) and sod.day == 29
    assert date_from_db("2026-11-28T10:00:00+03:00").isoformat() == "2026-11-28"


def test_hashing_helpers(tmp_path) -> None:  # type: ignore[no-untyped-def]
    f = tmp_path / "a.bin"
    f.write_bytes(b"kelepir")
    assert sha256_file(f) == sha256_bytes(b"kelepir")
    assert content_hash("a", None, "b") != content_hash("a", "b")
    assert content_hash("a", f) == content_hash("a", f)
    assert len(short_hash("x")) == 16
