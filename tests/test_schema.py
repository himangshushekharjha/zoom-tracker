from datetime import datetime, time, timedelta, timezone

import pytest

from zt.schema import RowState, at_ist, fmt_ist, from_iso, session_id, to_iso


def test_iso_round_trip_keeps_milliseconds():
    dt = datetime(2026, 11, 4, 15, 42, 7, 310000, tzinfo=timezone.utc)
    assert to_iso(dt) == "2026-11-04T15:42:07.310Z"
    assert from_iso("2026-11-04T15:42:07.310Z") == dt


def test_to_iso_converts_to_utc():
    ist = timezone(timedelta(hours=5, minutes=30))
    assert to_iso(datetime(2026, 11, 4, 21, 12, 7, tzinfo=ist)) == "2026-11-04T15:42:07.000Z"


def test_to_iso_rejects_naive_datetimes():
    with pytest.raises(ValueError):
        to_iso(datetime(2026, 11, 4))


def test_at_ist_and_fmt_ist():
    start = at_ist("2026-11-04", time(19, 0))
    assert start == datetime(2026, 11, 4, 13, 30, tzinfo=timezone.utc)
    assert fmt_ist(start) == "19:00:00"


def test_session_id_uses_ist_date():
    assert session_id(datetime(2026, 11, 4, 13, 30, tzinfo=timezone.utc)) == "2026-11-04"
    assert session_id(datetime(2026, 11, 4, 19, 0, tzinfo=timezone.utc)) == "2026-11-05"


@pytest.mark.parametrize("kwargs", [
    {"name": "  "},
    {"name": "A", "mic": "muted"},
    {"name": "A", "camera": "yes"},
    {"name": "A", "speaking": "on"},
])
def test_rowstate_validates(kwargs):
    with pytest.raises(ValueError):
        RowState(**kwargs)


def test_rowstate_room_defaults_to_none():
    assert RowState("A").room is None
    assert RowState("A", room="room-3").room == "room-3"
