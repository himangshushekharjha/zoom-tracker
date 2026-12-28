from factories import SESSION, cyc, smp

from zt import store as store_mod
from zt.schema import SAMPLE_FIELDS
from zt.store import SessionStore, load_session


def test_round_trip_keeps_unicode_and_commas(tmp_path):
    st = SessionStore(tmp_path, SESSION, "laptop-1")
    st.append_cycle(cyc(0, 0, rows=2), [smp(0, 0, "Priya Sharma – 1042", mic="on"), smp(0, 0, "Doe, John - 7")])
    st.append_cycle(cyc(1, 5, status="no_window"), [])
    cycles, samples = load_session(tmp_path, SESSION)
    assert [c.status for c in cycles] == ["ok", "no_window"]
    assert [s.name for s in samples] == ["Priya Sharma – 1042", "Doe, John - 7"]
    assert samples[0].mic == "on" and samples[0].ts == cyc(0, 0).start_ts


def test_next_cycle_resumes_after_restart(tmp_path):
    SessionStore(tmp_path, SESSION, "laptop-1").append_cycle(cyc(0, 0), [])
    SessionStore(tmp_path, SESSION, "laptop-1").append_cycle(cyc(1, 5), [])
    assert SessionStore(tmp_path, SESSION, "laptop-1").next_cycle() == 2


def test_orphan_samples_are_ignored_and_their_cycle_number_skipped(tmp_path):
    st = SessionStore(tmp_path, SESSION, "laptop-1")
    st.append_cycle(cyc(0, 0), [smp(0, 0, "A - 1")])
    # Simulate a crash after samples were written but before the cycle row.
    store_mod._append(st.samples_path, SAMPLE_FIELDS, [store_mod._sample_row(smp(1, 5, "B - 2"))])
    assert st.next_cycle() == 2
    _, samples = load_session(tmp_path, SESSION)
    assert [s.name for s in samples] == ["A - 1"]


def test_truncated_last_line_is_tolerated(tmp_path):
    st = SessionStore(tmp_path, SESSION, "laptop-1")
    st.append_cycle(cyc(0, 0), [smp(0, 0, "A - 1")])
    with open(st.cycles_path, "ab") as f:
        f.write(b"2026-11-04,laptop-1,session,1,2026-11-04T13:3")  # power cut mid-row
    st.append_cycle(cyc(2, 10), [smp(2, 10, "A - 1")])
    cycles, samples = load_session(tmp_path, SESSION)
    assert [c.cycle for c in cycles] == [0, 2]
    assert len(samples) == 2


def test_load_merges_observers(tmp_path):
    SessionStore(tmp_path, SESSION, "laptop-1").append_cycle(cyc(0, 0), [smp(0, 0, "A - 1")])
    SessionStore(tmp_path, SESSION, "member-2").append_cycle(
        cyc(0, 0, observer="member-2", room="room-3"),
        [smp(0, 0, "B - 2", observer="member-2", room="room-3")],
    )
    cycles, samples = load_session(tmp_path, SESSION)
    assert {(c.observer, c.room) for c in cycles} == {("laptop-1", "session"), ("member-2", "room-3")}
    assert {s.name for s in samples} == {"A - 1", "B - 2"}


def test_load_missing_session_is_empty(tmp_path):
    assert load_session(tmp_path, "2026-01-01") == ([], [])
