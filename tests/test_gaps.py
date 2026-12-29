"""What counts as a good reading of the list, and what wasn't recorded (rawnames.py). Made-up data."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import rawnames  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 1, 7, 19, 0, tzinfo=IST)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def read(minutes, status="ok", rows=2, expected=2, read_s=1.0):
    return {"ts": at(minutes).isoformat(), "status": status, "read_s": read_s,
            "items": [f"Person {i}" for i in range(rows)], "expected": expected}


def minutes(*spans, step=1):
    return [read(m) for a, b in spans for m in range(a, b + 1, step)]


def lines(records, start=at(0), end=at(60), slept=()):
    return rawnames.not_recorded(records, start, end, slept, IST)[1]


def test_a_complete_recording_has_nothing_to_say():
    assert lines(minutes((0, 60))) == []


def test_a_twenty_minute_gap_is_named():
    assert lines(minutes((0, 40)) + minutes((60, 70)), end=at(70)) == ["Not recorded: 19:40-20:00."]


def test_three_minutes_is_not_a_gap():
    assert lines(minutes((0, 40), (43, 60))) == []


def test_failed_and_half_read_lists_are_part_of_the_gap():
    bad = [read(m, "no_list", 0, None) for m in range(41, 50)] + [read(m, rows=5, expected=81) for m in range(50, 60)]
    assert lines(minutes((0, 40)) + bad + minutes((60, 70)), end=at(70)) == ["Not recorded: 19:40-20:00."]


def test_the_start_counts_too():
    assert lines(minutes((6, 60))) == ["Not recorded: 19:00-19:06."]


def test_a_recording_that_ends_long_before_stop_says_when_it_last_read():
    assert lines(minutes((0, 40)), end=at(70)) == ["Last reading 19:40."]


def test_no_reading_at_all():
    assert lines([read(1, "no_list", 0, None)]) == ["Not recorded: 19:00-20:00."]


def test_without_a_known_start_and_end_only_the_middle_is_judged():
    assert lines(minutes((10, 20), (30, 40)), None, None) == ["Not recorded: 19:20-19:30."]


def test_the_pc_was_asleep_is_said_only_when_known():
    records = minutes((0, 8), (40, 60))
    assert lines(records) == ["Not recorded: 19:08-19:40."]
    slept = [[at(8).isoformat(), at(40).isoformat()]]
    assert lines(records, slept=slept) == ["Not recorded: 19:08-19:40 (the PC was asleep)."]


def test_slow_reads_stamped_at_their_start_are_not_gaps():
    records, clock = [], 0.0
    for took in [15, 99, 80, 60, 99, 15] * 10:
        records.append(read(clock / 60, read_s=took))
        clock += took
    assert lines(records, end=at(clock / 60)) == []
