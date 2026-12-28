import pytest
from factories import SESSION, smp, t, timeline

from zt.identity import resolve
from zt.intervals import build_intervals
from zt.metrics import (
    NOTE_OBSERVED, NOTE_SCRIBE, NOTE_SCRIBE_ONLY, NOTE_UNKNOWN, MetricsConfig, compute, union,
)
from zt.scribe import ScribeRow

# Breakout at t(1200); "left for breakout" window is [t(900), t(1500)].
CFG = MetricsConfig(session_room="session", breakout_start=t(1200), breakout_end=t(2400),
                    breakout_tolerance_s=300, room_move_merge_s=120, silent_min=10)


def run(cycles, samples, scribe_rows=(), roster=None):
    intervals, _ = build_intervals(cycles, samples, max_cycle_gap_s=90, turn_merge_cycles=1)
    roster = roster or {}
    identities = resolve({s.name for s in samples}, roster)
    return {p.key: p for p in compute(intervals, samples, identities, list(scribe_rows), roster, CFG)}


def test_union_merges_overlaps_and_small_gaps():
    assert union([(t(10), t(20)), (t(0), t(12)), (t(50), t(60))]) == [(t(0), t(20)), (t(50), t(60))]
    assert union([(t(0), t(10)), (t(40), t(50))], merge_gap_s=30) == [(t(0), t(50))]


def test_presence_camera_and_unmute_minutes():
    c, s = timeline({"Asha - 5": "PCCUUP"}, period_s=60)
    p = run(c, s)["id:5"]
    st = p.rooms["session"]
    assert st.present_min == pytest.approx((5 * 60 + 2) / 60)
    assert st.camera_min == pytest.approx(2.0)
    assert st.unmuted_min == pytest.approx(2.0) and st.unmute_count == 1
    assert p.first_seen == t(0) and p.last_seen == t(302)
    assert p.ranges == [(t(0), t(302))]


def test_talk_time_turns_share_and_silent():
    c, s = timeline({"A - 1": "SSPPS" + "P" * 7, "B - 2": "PPSPP" + "P" * 7, "C - 3": "P" * 12}, period_s=60)
    people = run(c, s)
    a, b, cc = (people[k].rooms["session"] for k in ("id:1", "id:2", "id:3"))
    assert a.turns == 2 and a.talk_min == pytest.approx(3.0)
    assert b.turns == 1 and b.talk_min == pytest.approx(1.0)
    assert a.talk_share == pytest.approx(0.75) and b.talk_share == pytest.approx(0.25)
    assert cc.turns == 0 and cc.silent is True and cc.talk_share == 0.0
    assert a.silent is False


def test_speaking_unknown_room_reports_none():
    c, s = timeline({"A - 1": "?" * 12}, period_s=60)
    st = run(c, s)["id:1"].rooms["session"]
    assert (st.talk_min, st.turns, st.silent, st.talk_share) == (None, None, None, None)


def test_breakout_exodus_is_not_logout():
    c, s = timeline({
        "A - 1": "P" * 19,                      # leaves at breakout, nothing else known
        "B - 2": "P" * 40,                      # stays all along
        "C - 3": "P" * 19 + "_" * 11 + "P" * 10,  # leaves, comes back
        "D - 4": "P" * 19,                      # leaves; scribe saw them in room-4
    }, period_s=60)
    scribe = [ScribeRow(SESSION, "room-4", "4", frozenset({"4"}), frozenset(), frozenset())]
    people = run(c, s, scribe)
    a = people["id:1"]
    assert a.logout_note == NOTE_UNKNOWN and a.last_seen == t(1140) and not a.last_seen_approx
    assert people["id:2"].logout_note == ""
    assert people["id:3"].returned_after_breakout and people["id:3"].logout_note == ""
    d = people["id:4"]
    assert d.logout_note == NOTE_SCRIBE and d.last_seen == t(2400) and d.last_seen_approx
    assert d.scribe == {"room-4": {"spoke": False, "camera": False}}


def test_breakout_with_room_observer_data():
    c1, s1 = timeline({"A - 1": "P" * 19 + "_" * 21, "B - 2": "P" * 40}, period_s=60)
    c2, s2 = timeline({"A - 1": "P" * 10}, period_s=60, offset_s=1200, observer="member-2", room="room-3")
    a = run(c1 + c2, s1 + s2)["id:1"]
    assert a.logout_note == NOTE_OBSERVED
    assert a.rooms["room-3"].present_min == pytest.approx((9 * 60 + 2) / 60)
    assert a.ranges == [(t(0), t(1742))]
    assert a.last_seen == t(1742)


def test_spellings_merge_and_scribe_only_and_duplicates():
    c, s = timeline({"Asha – 5": "PP", "asha-5": "__PP"}, period_s=60)
    s = s + [smp(0, 0, "Rahul"), smp(0, 0, "Rahul")]
    scribe = [ScribeRow(SESSION, "room-2", "9", frozenset({"9"}), frozenset({"9"}), frozenset())]
    people = run(c, s, scribe, roster={"5": "Asha Rao", "9": "Vik Das"})
    asha = people["id:5"]
    assert asha.display_names == ["Asha – 5", "asha-5"] and asha.name == "Asha Rao"
    assert asha.ranges == [(t(0), t(182))]
    vik = people["id:9"]
    assert vik.name == "Vik Das" and "scribe_only" in vik.flags and vik.logout_note == NOTE_SCRIBE_ONLY
    assert vik.scribe == {"room-2": {"spoke": True, "camera": False}}
    assert "same_name_seen_twice_at_once" in people["name:rahul"].flags
