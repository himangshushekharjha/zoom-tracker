import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from timeutil import IST, local_offset_min, parse_since, parse_until, zone, zone_label  # noqa: E402


def test_until_earlier_than_now_is_tomorrow():
    now = datetime(2026, 1, 7, 23, 0, tzinfo=IST)
    assert parse_until("00:30", now) == datetime(2026, 1, 8, 0, 30, tzinfo=IST)
    assert parse_until("23:30", now) == datetime(2026, 1, 7, 23, 30, tzinfo=IST)


def test_until_equal_to_now_is_tomorrow():
    now = datetime(2026, 1, 7, 23, 0, tzinfo=IST)
    assert parse_until("23:00", now) == datetime(2026, 1, 8, 23, 0, tzinfo=IST)


def test_until_and_since_accept_iso_with_offset():
    now = datetime(2026, 1, 7, 23, 0, tzinfo=IST)
    want = datetime(2026, 1, 9, 5, 15, tzinfo=timezone(timedelta(hours=1)))
    assert parse_until("2026-01-09T05:15+01:00", now) == want
    assert parse_since("2026-01-09T05:15+01:00", date(2026, 1, 7), IST) == want


def test_since_is_on_the_given_day_in_the_given_zone():
    got = parse_since("19:40", date(2026, 1, 7), zone(-210))
    assert got == datetime(2026, 1, 7, 19, 40, tzinfo=zone(-210))
    assert got.utcoffset() == timedelta(minutes=-210)


@pytest.mark.parametrize("bad", ["", "soon", "25:00", "19:60", "2026-01-09", "2026-01-09T05:15"])
def test_bad_or_zoneless_times_are_refused(bad):
    with pytest.raises(ValueError):
        parse_until(bad, datetime(2026, 1, 7, 23, 0, tzinfo=IST))
    with pytest.raises(ValueError):
        parse_since(bad, date(2026, 1, 7), IST)


def test_zone_label():
    assert zone_label(zone(330)) == "IST" and zone_label(zone(-210)) == "UTC-03:30"
    assert zone_label(zone(60)) == "UTC+01:00" and zone_label(zone(0)) == "UTC+00:00"


def test_local_offset_is_the_pcs_offset():
    now = datetime(2026, 1, 7, 12, 0, tzinfo=timezone.utc)
    assert local_offset_min(now) == now.astimezone().utcoffset() // timedelta(minutes=1)
    assert isinstance(local_offset_min(), int)
