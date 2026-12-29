"""What the page says is wrong while recording (recording.py), and what the recorders tell it. Made-up data."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import record_raw  # noqa: E402
import recording  # noqa: E402
import session_store as store  # noqa: E402
from test_recording import data, jl, make_session  # noqa: E402,F401

NOW = datetime(2026, 1, 7, 15, 0, tzinfo=timezone.utc)
STARTED = NOW - timedelta(hours=1)
SLOW = "Zoom is slow to read. Still trying."


def read(ago, status="ok", rows=40, expected=40, read_s=1.0, **more):
    return {"ts": (NOW - timedelta(seconds=ago)).isoformat(), "status": status, "read_s": read_s,
            "items": [f"Person {i}" for i in range(rows)], "expected": expected, **more}


def bad(ago, status="no_list", **more):
    return read(ago, status, 0, None, **more)


def health(folder, panel, rooms=None, chat=None, live=None, started=STARTED, now=NOW, **more):
    jl(folder / "panel.jsonl", panel)
    if rooms is not None:
        jl(folder / "rooms.jsonl", rooms)
    if chat is not None:
        (folder / "chat_state.json").write_text(json.dumps(chat), encoding="utf-8")
    if live is not None:
        (folder / "live.json").write_text(json.dumps({"updated": (NOW - timedelta(seconds=live)).isoformat()}),
                                          encoding="utf-8")
    return recording.health(folder, started, now, **more)


def said(got):
    assert not (got["alert"] and got["tip"]), "one message at a time"
    return got["alert"], got["tip"]


# 1. slow is not stopped ----------------------------------------------------------------------------------

@pytest.mark.parametrize("age", [125, 180, 400])
def test_a_slow_read_is_never_called_stopped(tmp_path, age):
    assert said(health(tmp_path, [read(age)])) == (None, SLOW)


def test_the_slow_timing_of_a_real_evening_gives_no_stopped_alert(tmp_path):
    """Reads of 15 s median and up to 99 s, stamped at their start and written when done."""
    reads, clock = [], STARTED
    for took in [15, 12, 99, 80, 15, 60, 99, 15, 14, 16] * 6:
        reads.append((clock, clock + timedelta(seconds=took)))
        clock += timedelta(seconds=took + 1)
    path = tmp_path / "panel.jsonl"
    now = STARTED
    while now < clock:
        done = [{"ts": a.isoformat(), "status": "ok", "read_s": (b - a).total_seconds(), "items": ["Ann"],
                 "expected": 1} for a, b in reads if b <= now]
        jl(path, done)
        recording._tails.clear()
        got = recording.health(tmp_path, STARTED, now)
        assert got["alert"] is None and got["tip"] in (None, SLOW), now
        now += timedelta(seconds=5)


def test_stopped_is_only_for_a_dead_runner(data):
    s = make_session(data, runner="alive")
    jl(store.raw_dir(data, s.id) / "panel.jsonl", [])
    rec = recording.Recorder(data)
    got = rec.status(s.id, datetime.now(timezone.utc))
    assert said(got) == (None, SLOW)
    dead = make_session(data, runner="dead", seminar="Other Seminar")
    got = rec.status(dead.id, datetime.now(timezone.utc))
    assert got["alert"] == "Recording has stopped. Press Stop, then Start again."


# 2. the real reason --------------------------------------------------------------------------------------

@pytest.mark.parametrize("record,alert", [
    (bad(5, zoom="minimised"),
     "Not recording: Zoom is minimised. Bring its window back; it can sit behind other windows."),
    (bad(5, zoom="ended"), "The meeting seems to have ended. Press Stop to get your report."),
    (bad(5), "Not recording: the Participants list is closed. Open it in Zoom."),
    (bad(5, "panel_collapsed"),
     "Zoom's list is open but hides people. Clear its search box and open the 'Joined' section."),
    (read(5, rows=0, expected=None, zoom="minimised"),
     "Not recording: Zoom is minimised. Bring its window back; it can sit behind other windows."),
])
def test_the_alert_gives_the_real_reason(tmp_path, record, alert):
    assert said(health(tmp_path, [read(125), record])) == (alert, None)
    recording._tails.clear()
    assert said(health(tmp_path, [read(100), record])) == (None, None)


def test_a_closed_joined_section_counts_as_a_hidden_list():
    items = ["Waiting room (1), Expanded", "Zed, Press Space to admit", "Joined (30), Collapsed"]
    lst = SimpleNamespace(Exists=lambda **k: True,
                          GetChildren=lambda: [SimpleNamespace(Name=i, ControlTypeName="ListItemControl")
                                               for i in items])
    header = SimpleNamespace(Exists=lambda **k: True, Name="Participants (31)")
    win = SimpleNamespace(Name="Zoom Meeting", ListControl=lambda **k: lst, TextControl=lambda **k: header)
    assert record_raw.read_panel([win], scroll=False)["status"] == "panel_collapsed"


@pytest.mark.parametrize("titles,iconic,reason", [
    (["Zoom Meeting", "Zoom Workplace"], {"Zoom Meeting"}, "minimised"),
    (["Participants (3)"], {"Participants (3)"}, "minimised"),
    (["Zoom Meeting"], set(), None),
    (["Zoom Workplace", ""], {"Zoom Workplace"}, "ended"),
    ([], set(), "ended"),
    (["Something while sharing"], set(), None),          # not known: don't claim the meeting ended
])
def test_the_recorder_sees_why_the_list_is_gone(monkeypatch, titles, iconic, reason):
    windows = [SimpleNamespace(Name=t, NativeWindowHandle=t) for t in titles]
    monkeypatch.setattr(record_raw.auto, "IsIconic", lambda handle: handle in iconic)
    assert record_raw.window_problem(windows) == reason


@pytest.mark.parametrize("panel,looked", [
    ({"status": "no_list", "items": []}, True),
    ({"status": "ok", "partial": True, "items": ["Ann"], "expected": 40}, True),
    ({"status": "ok", "items": ["Ann"], "expected": 1}, False),
])
def test_the_window_is_looked_at_only_when_the_read_failed(tmp_path, monkeypatch, panel, looked):
    monkeypatch.setattr(record_raw, "zoom_windows", lambda: ["a window"])
    monkeypatch.setattr(record_raw, "read_panel", lambda windows: dict(panel))
    monkeypatch.setattr(record_raw, "window_problem", lambda windows: "minimised")
    record_raw.panel_step(tmp_path, False, None)
    written = json.loads((tmp_path / "panel.jsonl").read_text(encoding="utf-8"))
    assert written.get("zoom") == ("minimised" if looked else None)


# 3. a half-read list -------------------------------------------------------------------------------------

def test_a_half_read_list_is_said_after_two_minutes(tmp_path):
    reads = [read(200)] + [read(ago, rows=5, expected=81) for ago in range(180, 0, -30)]
    assert said(health(tmp_path, reads)) == (
        "Zoom shows 81 people but only 5 can be read. Make the Participants window taller.", None)
    recording._tails.clear()
    assert said(health(tmp_path, [read(100), read(5, rows=5, expected=81)])) == (None, None)


def test_only_half_reads_never_counts_as_a_good_reading(tmp_path):
    got = health(tmp_path, [read(ago, rows=5, expected=81) for ago in range(180, 0, -30)])
    assert got["last_good"] is None and got["alert"].startswith("Zoom shows 81 people but only 5")


# 4. chat -------------------------------------------------------------------------------------------------

CHAT = "Chat is not being recorded. Open Chat in Zoom."


@pytest.mark.parametrize("closed,checked,tip", [
    (299, 5, None),
    (301, 5, CHAT),
    (None, 5, None),             # open
    (4000, 4000, None),          # from before this run
])
def test_chat_closed_for_five_minutes_is_said(tmp_path, closed, checked, tip):
    iso = lambda ago: None if ago is None else (NOW - timedelta(seconds=ago)).isoformat()  # noqa: E731
    got = health(tmp_path, [read(5)], chat={"closed_since": iso(closed), "checked": iso(checked)})
    assert said(got) == (None, tip)


# 5. rooms closed up --------------------------------------------------------------------------------------

CLOSED_UP = ("Some breakout rooms are closed up. In the Breakout Rooms window, click the arrow next to each room.")


def rooms(ago, *members):
    nodes = []
    for i, names in enumerate(members):
        nodes.append([1, "TreeItemControl", f"Level 0, Group {i + 1}, 9 participants"])
        nodes += [[2, "TreeItemControl", f"Level 1, {n}, "] for n in names]
    return {"ts": (NOW - timedelta(seconds=ago)).isoformat(), "status": "ok", "nodes": nodes}


@pytest.mark.parametrize("reads,tip", [
    ([rooms(35, [], [], []), rooms(5, [], [], [])], CLOSED_UP),
    ([rooms(35, ["Ann"], []), rooms(5, ["Ann"], [])], CLOSED_UP),
    ([rooms(35, ["Ann"], ["Bob"]), rooms(5, ["Ann"], ["Bob"])], None),
    ([rooms(35, ["Ann"], ["Bob"]), rooms(5, ["Ann"], [])], None),        # one odd read is not shown
    ([rooms(300, []), rooms(200, [])], None),                            # the window has been closed since
])
def test_closed_up_rooms_are_said(tmp_path, reads, tip):
    assert said(health(tmp_path, [read(5)], rooms=reads)) == (None, tip)


# 6. old numbers ------------------------------------------------------------------------------------------

def test_old_numbers_are_dated(tmp_path):
    ist = timezone(timedelta(hours=5, minutes=30))
    assert said(health(tmp_path, [read(5)], live=170, tz=ist)) == (None, None)
    assert said(health(tmp_path, [read(5)], live=360, tz=ist)) == (None, "Numbers are from 20:24. Recording goes on.")


def test_numbers_from_before_the_break_get_a_few_minutes(tmp_path):
    assert said(health(tmp_path, [read(5)], live=1800, started=NOW - timedelta(seconds=60))) == (None, None)


# order ---------------------------------------------------------------------------------------------------

def test_one_message_at_a_time_most_serious_first(tmp_path):
    iso = (NOW - timedelta(seconds=900)).isoformat()
    everything = dict(chat={"closed_since": iso, "checked": NOW.isoformat()}, live=900,
                      rooms=[rooms(35, []), rooms(5, [])])
    closed = health(tmp_path, [read(130), bad(5)], **everything)
    assert closed["alert"].endswith("Open it in Zoom.") and closed["tip"] is None
    recording._tails.clear()
    assert said(health(tmp_path, [read(130)], **everything)) == (None, SLOW)
    recording._tails.clear()
    assert said(health(tmp_path, [read(5)], **everything)) == (None, CHAT)
    del everything["chat"]
    (tmp_path / "chat_state.json").unlink()
    recording._tails.clear()
    assert said(health(tmp_path, [read(5)], **everything)) == (None, CLOSED_UP)


# 9b. the warning before the stop time --------------------------------------------------------------------

@pytest.mark.parametrize("ahead,stops", [(timedelta(minutes=4), True), (timedelta(minutes=8), False)])
def test_five_minutes_before_the_stop_time_the_page_says_so(data, ahead, stops):
    s = make_session(data, runner="alive")
    now = datetime.now(timezone.utc)
    at = (now + ahead).astimezone(timezone(timedelta(minutes=s.utc_offset_min)))
    s.until, s.launched = f"{at:%H:%M}", now.isoformat()
    store.save(data, s)
    got = recording.Recorder(data).status(s.id, now)
    assert got["stops"] == (f"Stops at {at:%H:%M}." if stops else None)


# 4b. the chat recorder says whether it can read -----------------------------------------------------------

import record_chat  # noqa: E402


def chat_run(tmp_path, monkeypatch, panel_open, seconds):
    """The recorder's loop on a fake clock; panel_open(t) -> is Chat open at t. -> (times of passes, states)."""
    clock, passes, states = [0.0], [], []

    def sleep(_):
        clock[0] += 1
        path = tmp_path / "chat_state.json"
        if path.exists():
            states.append((clock[0], json.loads(path.read_text(encoding="utf-8"))["closed_since"] is not None))
        if clock[0] >= seconds:
            (tmp_path / "STOP").write_text("")

    def full_pass(sink):
        passes.append(clock[0])
        return 0 if panel_open(clock[0]) else None

    monkeypatch.setattr(record_chat.time, "sleep", sleep)
    monkeypatch.setattr(record_chat.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(record_chat, "full_pass", full_pass)
    monkeypatch.setattr(record_chat, "chat_list", lambda: (1, 2) if panel_open(clock[0]) else (None, None))
    monkeypatch.setattr("sys.argv", ["record_chat.py", "--session-dir", str(tmp_path), "--stop-file",
                                     str(tmp_path / "STOP"), "--until", "2999-01-01T00:00:00+05:30"])
    assert record_chat.main() == 0
    return passes, states


def test_a_closed_chat_is_noticed_and_read_as_soon_as_it_opens(tmp_path, monkeypatch):
    passes, states = chat_run(tmp_path, monkeypatch, lambda t: t >= 400, 600)
    assert passes[0] == 0 and 400 <= passes[1] <= 460 and len(passes) == 3  # start, on opening, final
    assert all(closed for t, closed in states if t < 400) and not states[-1][1]


def test_closing_the_chat_later_is_noticed_without_a_pass(tmp_path, monkeypatch):
    passes, states = chat_run(tmp_path, monkeypatch, lambda t: t < 100, 500)
    assert len(passes) == 2 and states[-1][1]


def test_one_missed_look_does_not_scroll_the_chat_again(tmp_path, monkeypatch):
    passes, _ = chat_run(tmp_path, monkeypatch, lambda t: not 100 <= t < 115, 500)
    assert len(passes) == 2


def test_the_half_read_message_counts_each_name_once(tmp_path):
    record = read(5, rows=40, expected=44, partial=True)
    record["items"] += ["Person 0"] * 4
    got = health(tmp_path, [read(200), record])
    assert got["alert"].startswith("Zoom shows 44 people but only 40 can be read.")
