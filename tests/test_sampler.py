from datetime import timedelta

from factories import SESSION, T0, FakeClock, ScriptedReader

from zt.sampler import Stream, WindowNotFound, run_sampler, run_streams
from zt.schema import ALL_ROOMS, RowState
from zt.store import SessionStore, load_session

ROWS = [RowState("Asha - 5", mic="on", camera="on", speaking="yes"),
        RowState("Ravi", mic="off", camera="off", speaking="no")]


def make(tmp_path, script, read_s=1.0):
    clock = FakeClock(T0)
    return clock, ScriptedReader(clock, script, read_s), SessionStore(tmp_path, SESSION, "laptop-1")


def test_samples_until_end(tmp_path):
    clock, reader, store = make(tmp_path, [ROWS])
    stats = run_sampler(reader, store, "session", T0 + timedelta(seconds=20), 5, clock, clock.sleep, log=lambda m: None)
    assert (stats.cycles, stats.ok) == (4, 4)
    assert clock.sleeps == [4.0, 4.0, 4.0, 4.0]
    cycles, samples = load_session(tmp_path, SESSION)
    assert [c.cycle for c in cycles] == [0, 1, 2, 3]
    assert len(samples) == 8 and samples[0].ts == cycles[0].start_ts == T0
    assert samples[0].mic == "on" and samples[1].name == "Ravi"


def test_missing_window_then_recovery(tmp_path):
    clock, reader, store = make(tmp_path, [WindowNotFound("no panel"), ROWS])
    logs = []
    stats = run_sampler(reader, store, "session", T0 + timedelta(seconds=30), 5, clock, clock.sleep, log=logs.append)
    cycles, _ = load_session(tmp_path, SESSION)
    assert cycles[0].status == "no_window" and cycles[0].error == "no panel" and cycles[0].rows == 0
    assert all(c.status == "ok" for c in cycles[1:]) and stats.no_window == 1
    assert clock.sleeps[0] == 10.0
    assert "no_window" in logs[0] and "ok" in logs[1]


def test_read_errors_are_recorded_and_sampling_continues(tmp_path):
    clock, reader, store = make(tmp_path, [RuntimeError("boom"), ROWS])
    stats = run_sampler(reader, store, "session", T0 + timedelta(seconds=30), 5, clock, clock.sleep, log=lambda m: None)
    cycles, _ = load_session(tmp_path, SESSION)
    assert cycles[0].status == "error" and cycles[0].error == "RuntimeError: boom"
    assert stats.errors == 1 and stats.ok == len(cycles) - 1


def test_restart_continues_cycle_numbers(tmp_path):
    for _ in range(2):
        clock, reader, store = make(tmp_path, [ROWS])
        run_sampler(reader, store, "session", T0 + timedelta(seconds=10), 5, clock, clock.sleep, log=lambda m: None)
    cycles, _ = load_session(tmp_path, SESSION)
    assert [c.cycle for c in cycles] == [0, 1, 2, 3]


def test_slow_reads_do_not_sleep_and_warn(tmp_path):
    clock, reader, store = make(tmp_path, [ROWS], read_s=8)
    logs = []
    stats = run_sampler(reader, store, "session", T0 + timedelta(seconds=20), 5, clock, clock.sleep, log=logs.append)
    assert stats.cycles == 3 and clock.sleeps == [] and stats.max_read_s == 8
    assert any("read took 8.0s" in m for m in logs)


def test_never_sleeps_past_end(tmp_path):
    clock, reader, store = make(tmp_path, [ROWS])
    run_sampler(reader, store, "session", T0 + timedelta(seconds=20), 30, clock, clock.sleep, log=lambda m: None)
    assert clock.sleeps == [19.0]


def test_two_streams_interleave_and_rows_carry_their_room(tmp_path):
    clock = FakeClock(T0)
    panel = ScriptedReader(clock, [ROWS])
    rooms = ScriptedReader(clock, [[RowState("Asha - 5", room="room-7"), RowState("Ravi", room="session")]])
    streams = [
        Stream(panel, SessionStore(tmp_path, SESSION, "laptop-1"), "session", 5),
        Stream(rooms, SessionStore(tmp_path, SESSION, "laptop-1-rooms"), ALL_ROOMS, 15),
    ]
    stats = run_streams(streams, T0 + timedelta(seconds=30), clock, clock.sleep, log=lambda m: None)
    assert stats["laptop-1"].cycles == 6 and stats["laptop-1-rooms"].cycles == 2
    cycles, samples = load_session(tmp_path, SESSION)
    assert {c.room for c in cycles if c.observer == "laptop-1-rooms"} == {"*"}
    assert {(s.name, s.room) for s in samples if s.observer == "laptop-1-rooms"} == {
        ("Asha - 5", "room-7"), ("Ravi", "session")}
    assert {s.room for s in samples if s.observer == "laptop-1"} == {"session"}


def test_short_read_is_flagged_but_ok(tmp_path):
    clock, reader, store = make(tmp_path, [ROWS])
    reader.expected = 67
    run_sampler(reader, store, "session", T0 + timedelta(seconds=5), 5, clock, clock.sleep, log=lambda m: None)
    cycles, _ = load_session(tmp_path, SESSION)
    assert cycles[0].status == "ok" and cycles[0].error == "short: read 2 of 67"


def test_complete_read_has_no_error(tmp_path):
    clock, reader, store = make(tmp_path, [ROWS])
    reader.expected = 2
    run_sampler(reader, store, "session", T0 + timedelta(seconds=5), 5, clock, clock.sleep, log=lambda m: None)
    cycles, _ = load_session(tmp_path, SESSION)
    assert cycles[0].error == ""
