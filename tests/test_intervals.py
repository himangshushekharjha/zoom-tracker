from dataclasses import replace

from factories import cyc, smp, t, timeline

from zt.intervals import Gap, build_intervals


def spans(intervals, kind, name="A"):
    return [(iv.start, iv.end) for iv in intervals if iv.kind == kind and iv.name == name]


def test_continuous_presence_uses_slots():
    iv, gaps = build_intervals(*timeline({"A": "PPPP"}))
    assert spans(iv, "presence") == [(t(0), t(17))]
    assert gaps == []


def test_absence_splits_presence():
    iv, _ = build_intervals(*timeline({"A": "PP_P"}))
    assert spans(iv, "presence") == [(t(0), t(10)), (t(15), t(17))]


def test_camera_and_unmuted_intervals():
    iv, _ = build_intervals(*timeline({"A": "PCCU"}))
    assert spans(iv, "camera") == [(t(5), t(15))]
    assert spans(iv, "unmuted") == [(t(15), t(17))]


def test_speaking_merges_one_silent_cycle():
    iv, _ = build_intervals(*timeline({"A": "SPS"}), turn_merge_cycles=1)
    assert spans(iv, "speaking") == [(t(0), t(12))]
    iv, _ = build_intervals(*timeline({"A": "SPPS"}), turn_merge_cycles=1)
    assert spans(iv, "speaking") == [(t(0), t(5)), (t(15), t(17))]
    iv, _ = build_intervals(*timeline({"A": "SPS"}), turn_merge_cycles=0)
    assert spans(iv, "speaking") == [(t(0), t(5)), (t(10), t(12))]


def test_unknown_states_count_as_present_only():
    iv, _ = build_intervals(*timeline({"A": "??"}))
    assert spans(iv, "presence") == [(t(0), t(7))]
    assert [i for i in iv if i.kind != "presence"] == []


def test_long_hole_is_gap_not_absence():
    c1, s1 = timeline({"A": "PP"})
    c2, s2 = timeline({"A": "PP"}, offset_s=100, first_cycle=2)
    iv, gaps = build_intervals(c1 + c2, s1 + s2, max_cycle_gap_s=60)
    assert spans(iv, "presence") == [(t(0), t(7)), (t(100), t(107))]
    assert gaps == [Gap("laptop-1", "session", t(7), t(100))]


def test_failed_cycle_does_not_break_presence():
    c, s = timeline({"A": "PPP"})
    c[1] = replace(c[1], status="error")
    s = [x for x in s if x.cycle != 1]
    iv, gaps = build_intervals(c, s)
    assert spans(iv, "presence") == [(t(0), t(12))]
    assert gaps == []


def test_slow_reads_still_continuous():
    iv, gaps = build_intervals(*timeline({"A": "PPP"}, period_s=8, dur_s=8), max_cycle_gap_s=60)
    assert spans(iv, "presence") == [(t(0), t(24))]
    assert gaps == []


def test_duplicate_rows_in_a_cycle_are_ored():
    iv, _ = build_intervals([cyc(0, 0)], [smp(0, 0, "A", camera="off"), smp(0, 0, "A", camera="on")])
    assert spans(iv, "camera") == [(t(0), t(2))]


def test_streams_are_separate_per_observer_and_room():
    c1, s1 = timeline({"A": "PP"})
    c2, s2 = timeline({"A": "PP"}, observer="member-2", room="room-3")
    iv, _ = build_intervals(c1 + c2, s1 + s2)
    assert sorted({i.room for i in iv}) == ["room-3", "session"]


def test_room_list_cycle_yields_per_room_intervals():
    obs = "laptop-1-rooms"
    cycles = [cyc(k, k * 15, observer=obs, room="*") for k in range(3)]
    samples = [
        smp(0, 0, "A", observer=obs, room="session"),
        smp(1, 15, "A", observer=obs, room="room-7"),
        smp(2, 30, "A", observer=obs, room="room-7"),
        smp(0, 0, "B", observer=obs, room="room-2"),
    ]
    iv, gaps = build_intervals(cycles, samples)
    assert [(i.room, i.start, i.end) for i in iv if i.name == "A" and i.kind == "presence"] == [
        ("room-7", t(15), t(32)), ("session", t(0), t(15))]
    assert [(i.room, i.start, i.end) for i in iv if i.name == "B" and i.kind == "presence"] == [
        ("room-2", t(0), t(15))]
    assert gaps == []


def _stream(ok_start, ok_n, extra=()):
    cycles, samples = timeline({"A": "P" * ok_n}, period_s=5, offset_s=ok_start)
    return cycles + list(extra), samples


def test_leading_outage_becomes_gap():
    cycles, samples = _stream(300, 2, [cyc(90, 10, status="no_window")])
    _, gaps = build_intervals(cycles, samples, window_start=t(0))
    assert gaps == [Gap("laptop-1", "session", t(0), t(300))]


def test_leading_gap_needs_a_failed_cycle():
    cycles, samples = _stream(300, 2)  # sampler simply started late
    _, gaps = build_intervals(cycles, samples, window_start=t(0))
    assert gaps == []


def test_failed_cycle_before_window_start_does_not_count():
    cycles, samples = _stream(300, 2, [cyc(90, -50, status="no_window")])
    _, gaps = build_intervals(cycles, samples, window_start=t(0))
    assert gaps == []


def test_trailing_outage_becomes_gap():
    cycles, samples = _stream(0, 3, [cyc(90, 100, status="error")])
    _, gaps = build_intervals(cycles, samples, window_end=t(600))
    assert gaps == [Gap("laptop-1", "session", t(12), t(600))]


def test_trailing_stop_without_cycles_is_a_gap():
    cycles, samples = _stream(0, 3)
    _, gaps = build_intervals(cycles, samples, window_end=t(600))
    assert gaps == [Gap("laptop-1", "session", t(12), t(600))]


def test_window_edges_within_tolerance_make_no_gap():
    cycles, samples = _stream(0, 3, [cyc(90, 100, status="error")])
    _, gaps = build_intervals(cycles, samples, window_start=t(-30), window_end=t(60))
    assert gaps == []
