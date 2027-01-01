"""Fix round 1 of the page's messages and the report: cases where they said something false. Made-up data."""
import io
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import zipfile
import pytest

from test_problems import (CHAT, CLOSED_UP, NOW, SLOW, STARTED, TOOLS, bad, health, read, rooms, said)  # noqa: F401
import record_raw
import recording
import rawnames
import session_store as store
from test_recording import data, jl, make_session  # noqa: F401
from test_report_gaps import T0, at, ld, recording as session_folder, report, shown, three_people
from test_web_app import app, serve, stopped_session, tools  # noqa: F401

IST = timezone(timedelta(hours=5, minutes=30))


def at_time(m):
    return datetime.fromisoformat(at(m))
CLOSED = "Not recording: the Participants list can't be seen. Open it in Zoom and scroll it to the top."


# 1. one failed read is never shown -------------------------------------------------------------------

def test_one_failed_read_after_a_slow_one_is_not_a_reason(tmp_path):
    reads = [read(185, read_s=60.0), bad(115, read_s=45.0)]
    assert said(health(tmp_path, reads)) == (None, SLOW)


def test_two_failed_reads_give_the_reason(tmp_path):
    assert said(health(tmp_path, [read(185), bad(60), bad(10)])) == (CLOSED, None)


def test_a_failed_read_from_the_run_before_does_not_count(tmp_path):
    got = health(tmp_path, [bad(900), bad(10)], started=NOW - timedelta(seconds=200))
    assert said(got) == (None, SLOW)


# 2. rows, not names; far fewer ------------------------------------------------------------------------

@pytest.mark.parametrize("rows,expected,far", [
    (81, 81, False), (77, 81, False), (65, 81, False), (64, 81, True), (7, 10, False), (6, 10, True), (0, 3, False),
])
def test_far_fewer_rows_than_the_header(rows, expected, far):
    assert rawnames.read_complete({"expected": expected, "items": ["x"] * rows}) is not far
    assert (record_raw.classify_panel(expected, rows, expected) == "partial") is far


def test_people_with_the_same_name_are_rows_too():
    items = ["Ann Demo, Computer audio muted"] * 5 + [f"P{i}, Computer audio muted" for i in range(76)]
    lst = SimpleNamespace(Exists=lambda **k: True,
                          GetChildren=lambda: [SimpleNamespace(Name=i, ControlTypeName="ListItemControl")
                                               for i in items])
    header = SimpleNamespace(Exists=lambda **k: True, Name="Participants (81)")
    win = SimpleNamespace(Name="Zoom Meeting", ListControl=lambda **k: lst, TextControl=lambda **k: header)
    got = record_raw.read_panel([win], scroll=False)
    assert (got["status"], got["partial"]) == ("ok", False)


def test_a_recording_flagged_by_the_old_rule_is_judged_by_the_rows_it_holds(tmp_path):
    record = {"ts": at(1), "status": "ok", "items": ["x"] * 77, "expected": 81, "partial": True}
    assert rawnames.good_read(record)


def test_a_search_is_mentioned_when_few_rows_can_be_read(tmp_path):
    got = health(tmp_path, [read(200), read(40, rows=5, expected=81), read(10, rows=5, expected=81)])
    assert got["alert"] == ("Zoom shows 81 people but only 5 can be read. Clear its search box, or make the "
                            "Participants window taller.")


# 3. a list that was found is not overruled by the window titles --------------------------------------

@pytest.mark.parametrize("panel,looked", [
    ({"status": "ok", "partial": True, "items": ["Ann"], "expected": 40}, False),
    ({"status": "panel_collapsed", "items": ["Ann"], "expected": 40}, False),
    ({"status": "ok", "items": [], "expected": None}, True),
])
def test_the_window_is_looked_at_only_when_nothing_was_read(tmp_path, monkeypatch, panel, looked):
    monkeypatch.setattr(record_raw, "zoom_windows", lambda: ["a window"])
    monkeypatch.setattr(record_raw, "read_panel", lambda windows: dict(panel))
    monkeypatch.setattr(record_raw, "window_problem", lambda windows: "ended")
    record_raw.panel_step(tmp_path, False, None)
    assert ("zoom" in json.loads((tmp_path / "panel.jsonl").read_text(encoding="utf-8"))) is looked


# 4. a gap makes nobody late ---------------------------------------------------------------------------

def flags(page):
    """The filter flags of each person's row."""
    return [f.split() for f in re.findall(r"data-n='[^']*' data-g='[^']*' data-f='([^']*)'", page)]


def test_someone_first_seen_after_an_early_gap_is_not_called_late(tmp_path):
    reads = [(m, ["Ann", "Bob"]) for m in (0, 1)] + [(m, ["Ann", "Bob", "Cy"]) for m in range(20, 41)]
    page, export = report(three_people(tmp_path, reads))
    text = shown(page)
    assert "Joined between 19:01 and 19:20" in text and "Joined 19:20" not in text
    cy = [r for r in export["events"] if r[1].startswith("Cy")]
    assert cy[0][2] == "joined between 19:01 and 19:20"
    assert flags(page) and not any("late" in f for f in flags(page))


def test_someone_first_seen_after_a_later_gap_is_late(tmp_path):
    reads = [(m, ["Ann", "Bob"]) for m in range(0, 16)] + [(m, ["Ann", "Bob", "Cy"]) for m in range(30, 41)]
    page, _ = report(three_people(tmp_path, reads))
    assert "Joined between 19:15 and 19:30" in shown(page)
    assert any("late" in f for f in flags(page))


# 5. what can be fixed comes first ---------------------------------------------------------------------

def test_a_part_that_gave_up_does_not_hide_what_can_be_fixed(tmp_path):
    iso = (NOW - timedelta(seconds=900)).isoformat()
    gave_up = {"record_chat": (NOW - timedelta(seconds=600)).isoformat()}
    assert said(health(tmp_path, [read(5)], rooms=[rooms(35, []), rooms(5, [])], gave_up=gave_up)) == (None, CLOSED_UP)
    (tmp_path / "rooms.jsonl").unlink()
    recording._tails.clear()
    assert said(health(tmp_path, [read(5)], live=900, gave_up=gave_up))[1].startswith("Numbers are from")
    (tmp_path / "live.json").unlink()
    recording._tails.clear()
    assert said(health(tmp_path, [read(5)], gave_up=gave_up,
                       chat={"closed_since": iso, "checked": NOW.isoformat()}))[1].startswith("Chat stopped recording")


def test_slow_reading_does_not_hide_chat_or_rooms(tmp_path):
    chat = {"closed_since": (NOW - timedelta(seconds=900)).isoformat(), "checked": NOW.isoformat()}
    assert said(health(tmp_path, [read(200)], chat=chat)) == (None, CHAT)
    recording._tails.clear()
    assert said(health(tmp_path, [read(200)], rooms=[rooms(35, []), rooms(5, [])])) == (None, CLOSED_UP)


# 6. a closed list is not breakout rooms ---------------------------------------------------------------

def closed_then_fewer(tmp_path, room_reads=()):
    everyone = [f"P{i} Demo" for i in range(40)]
    raw = session_folder(tmp_path, [], ended=70)
    jl(raw / "panel.jsonl",
       [{"ts": at(m), "status": "ok", "items": everyone, "expected": 40, "read_s": 1} for m in range(40)]
       + [{"ts": at(m), "status": "no_list", "items": []} for m in range(40, 60)]
       + [{"ts": at(m), "status": "ok", "items": everyone[:15], "expected": 15, "read_s": 1} for m in range(60, 71)])
    if room_reads:
        jl(raw / "rooms.jsonl", room_reads)
    return raw


def in_a_room(joined):
    return [{"ts": at(62), "status": "ok", "nodes": [
        [1, "TreeItemControl", "Level 0, Group 1, 5 participants"],
        [2, "TreeItemControl", f"Level 1, P20 Demo, {'' if joined else '(not joined)'}"]]}]


@pytest.mark.parametrize("room_reads", [(), in_a_room(False)])
def test_a_closed_list_is_not_called_breakout_rooms(tmp_path, room_reads):
    page, _ = report(closed_then_fewer(tmp_path, room_reads))
    text = shown(page)
    assert "breakout rooms from" not in text and "In a breakout room" not in text
    assert "Left between 19:39 and 20:00" in text


def test_people_seen_in_a_room_are_breakout_rooms(tmp_path):
    assert "breakout rooms from 19:40" in shown(report(closed_then_fewer(tmp_path, in_a_room(True)))[0])


# 7. small ones ----------------------------------------------------------------------------------------

def test_time_away_in_a_breakout_room_is_not_treated_as_a_gap():
    reads = [{"_ts": T0 + timedelta(seconds=s), "ts": (T0 + timedelta(seconds=s)).isoformat()} for s in (0, 600)]
    assert [d for _, d in ld.slots(reads, 120.0)] == [120.0, 60]             # not listed as not recorded
    assert [d for _, d in ld.slots(reads, 120.0, [(T0, T0 + timedelta(seconds=600))])] == [60, 60]


def test_the_runner_keeps_what_an_earlier_run_lost(tmp_path):
    record = {"record_chat": (NOW - timedelta(hours=2)).isoformat()}
    got = health(tmp_path, [read(5)], gave_up=record, started=NOW - timedelta(minutes=10))
    assert said(got) == (None, None)        # that was the run before: chat is being recorded again
    recording._tails.clear()
    got = health(tmp_path, [read(5)], gave_up={"record_raw": record["record_chat"]},
                 started=NOW - timedelta(minutes=10))
    assert said(got) == (None, None)


def test_the_breakout_tip_counts_from_this_run(tmp_path):
    reads = [read(3000, rows=60, expected=60), read(5, rows=20, expected=20)]
    assert said(health(tmp_path, reads, started=NOW - timedelta(minutes=10))) == (None, None)


@pytest.mark.parametrize("line,note", [
    ("Not recorded: 19:40-20:00.", "Chat stopped recording at 19:40."),
    ("Last reading 20:00.", "Chat stopped recording at 19:40."),
])
def test_everything_else_is_not_claimed_beside_a_gap(app, line, note):
    _, out = stopped_session(app, utc_offset_min=330, gave_up={"record_chat": "2026-01-07T14:10:00+00:00"})
    (out / "live.json").write_text(json.dumps({"not_recorded": [line]}), encoding="utf-8")
    assert app.get("/api/sessions").json["sessions"][0]["notes"] == [line, note]


@pytest.mark.parametrize("sleep,asleep", [((10, 11), False), ((10, 31), False), ((10, 33), True), ((5, 60), True)])
def test_asleep_only_when_the_sleep_covers_most_of_the_gap(sleep, asleep):
    records = [{"ts": at(m), "status": "ok", "items": ["x"], "expected": 1} for m in [*range(11), *range(52, 61)]]
    lines = rawnames.not_recorded(records, T0, T0 + timedelta(hours=1), [[at(sleep[0]), at(sleep[1])]], IST)[1]
    assert lines == ["Not recorded: 19:10-19:52" + (" (the PC was asleep)." if asleep else ".")]


# review of the fixes ----------------------------------------------------------------------------------

def test_a_list_closed_at_the_start_gives_nobody_a_joined_between(tmp_path):
    reads = [(m, ["Ann", "Bob"]) for m in range(12, 41)]
    raw = three_people(tmp_path, reads)
    closed = "".join(json.dumps({"ts": at(m), "status": "no_list", "items": []}) + "\n" for m in range(12))
    (raw / "panel.jsonl").write_text(closed + (raw / "panel.jsonl").read_text(), encoding="utf-8")
    page, export = report(raw)
    assert "oined between" not in shown(page)


def test_the_event_list_and_workbook_use_the_same_join_words(tmp_path):
    reads = [(m, ["Ann", "Bob"]) for m in (0, 1)] + [(m, ["Ann", "Bob", "Cy"]) for m in range(20, 41)]
    page, export = report(three_people(tmp_path, reads))
    assert shown(page).count("joined between 19:01 and 19:20") >= 2   # the person's chip and the event list
    book = zipfile.ZipFile(io.BytesIO(export["xlsx"]))
    cells = " ".join(book.read(n).decode("utf-8") for n in book.namelist())
    assert "joined between 19:01 and 19:20" in cells


CROWD = [f"Person{a}{b} Demo" for a in "ABCDEFGHI" for b in "abcdefghi"]  # 81


def crowd(tmp_path, spans):
    """spans = [(minutes, how many of the 81 rows were read)]."""
    raw = session_folder(tmp_path, [])
    (raw / "panel.jsonl").write_text("".join(json.dumps(
        {"ts": at(m), "status": "ok", "items": [f"{n}, Video on" for n in CROWD[:rows]], "expected": 81,
         "read_s": 1.0}) + "\n" for minutes, rows in spans for m in minutes), encoding="utf-8")
    return raw


def test_the_same_rows_unread_are_not_people_leaving(tmp_path):
    page, export = report(crowd(tmp_path, [(range(0, 21), 81), (range(21, 61), 66)]))
    assert export["events"] == [] and not re.search(r"Left \d\d:\d\d|left between|In and out \u00b7", shown(page))


def test_someone_who_did_leave_around_short_reads_has_no_exact_time(tmp_path):
    page, export = report(crowd(tmp_path, [(range(0, 21), 81), (range(21, 31), 66), (range(31, 61), 80)]))
    text = shown(page)
    assert "left between 19:20 and 19:31" in text and "Left 19:20" not in text
    assert [e[2] for e in export["events"]] == ["left between 19:20 and 19:31"]


def test_slow_reading_does_not_hide_that_chat_gave_up(tmp_path):
    gave_up = {"record_chat": (NOW - timedelta(seconds=600)).isoformat()}
    assert said(health(tmp_path, [read(200)], gave_up=gave_up))[1].startswith("Chat stopped recording")


# fix round 2: what a short read settles ---------------------------------------------------------------

FORTY = [f"Person{a}{b} Demo" for a in "ABCDE" for b in "abcdefgh"]  # 40
LAST = FORTY[39]
FULL = list(range(40))
SHORT = list(range(34))             # 85 % of 40: a short read
SHORT_WITH_39 = [*range(33), 39]


def forty(tmp_path, reads):
    """reads = [(minute, row numbers read[, header count])] of a meeting of 40."""
    raw = session_folder(tmp_path, [])
    (raw / "panel.jsonl").write_text("".join(json.dumps(
        {"ts": at(m), "status": "ok", "items": [f"{FORTY[i]}, Video on" for i in rows],
         "expected": header[0] if header else 40, "read_s": 1.0}) + "\n" for m, rows, *header in reads),
        encoding="utf-8")
    return raw


def row_of(export, name):
    return next(dict(zip(export["people_header"], r)) for r in export["people"] if r[0] == name)


def minutes(export, name):
    return float(next(v for k, v in row_of(export, name).items() if "present" in k.lower()))


def events_of(export, name):
    return [e[2] for e in export["events"] if e[1] == name]


def late(page):
    return sum("late" in f for f in flags(page))


def test_unread_at_the_start_is_not_late(tmp_path):
    reads = [(m, SHORT) for m in range(15)] + [(m, FULL) for m in range(15, 61)]
    page, export = report(forty(tmp_path, reads))
    assert events_of(export, LAST) == ["joined between 19:00 and 19:15"]
    assert "Joined between 19:00 and 19:15" in shown(page) and late(page) == 0


def test_unread_after_an_early_gap_is_not_late(tmp_path):
    reads = [(m, SHORT) for m in range(0, 3)] + [(m, SHORT) for m in (20, 21)] + [(m, FULL) for m in range(22, 61)]
    page, export = report(forty(tmp_path, reads))
    assert events_of(export, LAST) == ["joined between 19:00 and 19:22"] and late(page) == 0


def test_really_joining_late_is_still_late(tmp_path):
    reads = [(m, SHORT) for m in range(0, 15)] + [(15, list(range(39)))] + [(m, SHORT) for m in range(16, 20)] + \
            [(m, SHORT_WITH_39) for m in range(20, 41)]
    page, export = report(forty(tmp_path, reads))
    assert events_of(export, LAST) == ["joined between 19:15 and 19:20"] and late(page) == 1


def test_short_reads_do_not_cost_minutes(tmp_path):
    reads = [(m, FULL if m % 2 == 0 else SHORT) for m in range(61)]
    page, export = report(forty(tmp_path, reads))
    assert minutes(export, LAST) >= 60 and events_of(export, LAST) == [] and "In and out ·" not in shown(page)


def gone_eleven(first, last):
    """Rows 29-39 have left and Zoom says 29; each read misses 5 more, a different 5 every time."""
    return [(m, [i for i in range(29) if (i - m * 5) % 29 >= 5], 29)
            for m in range(first, last + 1)]


@pytest.mark.parametrize("short_reads,left", [(2, False), (3, True)])
def test_three_short_reads_settle_it_when_the_header_agrees(tmp_path, short_reads, left):
    reads = [(m, FULL) for m in range(21)] + gone_eleven(21, 20 + short_reads)
    _, export = report(forty(tmp_path, reads))
    assert bool(events_of(export, LAST)) == left


def test_the_header_has_dropped_so_they_left(tmp_path):
    raw = forty(tmp_path, [(m, FULL) for m in range(21)] + gone_eleven(21, 40))
    page, export = report(raw)
    for name in FORTY[29:]:
        assert events_of(export, name) == ["left between 19:20 and 19:21"]
    assert all(events_of(export, name) == [] for name in FORTY[:29])
    assert minutes(export, LAST) == 21 and minutes(export, FORTY[0]) >= 40
    live = {}
    now_page = ld.build(raw, T0, export=live, seminar="Demo", tz=IST)
    assert live["here_now"] == 29
    assert f"100% \u2014 Left between 19:20 and 19:21 {LAST} " in shown(now_page).split(f"{LAST} 19:00", 1)[1]


@pytest.mark.parametrize("header,rows", [(40, SHORT), (39, list(range(33)))])
def test_a_header_that_does_not_account_for_them_marks_nobody(tmp_path, header, rows):
    raw = forty(tmp_path, [(m, FULL) for m in range(21)] + [(m, rows, header) for m in range(21, 41)])
    page, export = report(raw)
    assert not any(events_of(export, name) for name in FORTY)
    assert not re.search(r"left between|Left \d\d:\d\d", shown(page))
    assert minutes(export, LAST) >= 40
    live = {}
    ld.build(raw, T0, export=live, seminar="Demo", tz=IST)
    assert live["here_now"] == header


PART = "Only part of the list could be read: 19:20-19:40."


def test_a_long_run_of_short_reads_is_said_at_the_top(tmp_path):
    reads = [(m, FULL) for m in range(21)] + [(m, SHORT) for m in range(21, 40)] + [(40, FULL)]
    page, export = report(forty(tmp_path, reads))
    assert PART in export["not_recorded"] and PART in shown(page) and PART in shown(export["email_html"])


@pytest.mark.parametrize("minutes_short,said_so", [(2, False), (4, True)])
def test_the_part_line_needs_more_than_three_minutes(minutes_short, said_so):
    reads = [{"ts": at(m), "status": "ok", "items": ["x"] * (34 if 0 < m <= minutes_short else 40),
              "expected": 40} for m in range(10)]
    gaps, lines = rawnames.not_recorded(reads, T0, at_time(9), None, IST)
    assert gaps == [] and any("Only part" in line for line in lines) == said_so


def test_the_part_line_stands_beside_not_recorded_and_stops_at_it():
    def read_(m, rows):
        return {"ts": at(m), "status": "ok", "items": ["x"] * rows, "expected": 40}

    reads = [read_(0, 40), *[read_(m, 34) for m in range(1, 11)], *[read_(m, 40) for m in range(20, 26)],
             *[read_(m, 34) for m in range(26, 31)]]
    _, lines = rawnames.not_recorded(reads, T0, at_time(30), None, IST)
    assert lines == ["Not recorded: 19:10-19:20.", "Only part of the list could be read: 19:00-19:10, 19:25-19:30."]


def test_a_finished_row_has_the_part_line(app):
    s, out = stopped_session(app, utc_offset_min=330)
    (out / "live.json").write_text(json.dumps({"not_recorded": [PART]}), encoding="utf-8")
    assert app.get("/api/sessions").json["sessions"][0]["notes"] == [PART]


def test_a_full_read_settles_it_at_once(tmp_path):
    reads = [(m, FULL) for m in range(11)] + [(11, SHORT), (12, list(range(39)))] + \
            [(m, list(range(39))) for m in range(13, 31)]
    _, export = report(forty(tmp_path, reads))
    assert events_of(export, LAST) == ["left between 19:10 and 19:12"]


def test_the_same_minute_is_said_once(tmp_path):
    reads = [(m, FULL) for m in range(11)] + [(10.25, SHORT), (10.5, list(range(39)))] + \
            [(m, list(range(39))) for m in range(11, 31)]
    page, export = report(forty(tmp_path, reads))
    assert "between 19:10 and 19:10" not in shown(page) and "Left 19:10" in shown(page)
    assert not any("between" in e[2] for e in export["events"])


def test_a_row_without_a_name_is_nobody(tmp_path):
    reads = [(m, ["Ann", "Bob"]) for m in range(0, 11)]
    raw = three_people(tmp_path, reads)
    record = {"ts": at(11), "status": "ok", "items": ["Ann Demo, Video on", ", Video on", " (Host), Video off"],
              "expected": 3, "read_s": 1.0}
    (raw / "panel.jsonl").write_text((raw / "panel.jsonl").read_text(encoding="utf-8") + json.dumps(record) + "\n",
                                     encoding="utf-8")
    jl(raw / "tiles.jsonl", [{"ts": at(5), "status": "ok", "tiles": [", Computer audio unmuted,Video on, Active speaker"]}])
    _, export = report(raw)
    assert sorted(r[0] for r in export["people"]) == ["Ann Demo", "Bob Demo"]
    assert rawnames.meeting_only(record)["items"] == ["Ann Demo, Video on"]
    assert rawnames.parse_rooms([[0, "", "Level 0, Room 1, 1 participants"], [1, "", "Level 1, , "]])[0]["members"] == []


def test_scrolling_keeps_two_people_with_one_name(monkeypatch):
    rows = ["Ann", "Bob", "Cy", "Asha, Video on", "Asha, Video off", "Dev", "Eve", "Fay"]  # the pair straddles a screen
    top = [0]

    def scroll(win, lst, notches):
        top[0] = min(max(top[0] + notches, 0), len(rows) - 4)

    monkeypatch.setattr(record_raw, "post_wheel", scroll)
    monkeypatch.setattr(record_raw, "list_items", lambda lst: rows[top[0]:top[0] + 4])
    monkeypatch.setattr(record_raw.time, "sleep", lambda s: None)
    monkeypatch.setattr(record_raw, "wait_rows_change", lambda *a, **k: None)
    got, _ = record_raw.wheel_collect(None, None, rows[:4], len(rows))
    assert got == rows


def test_slow_text_stays_beside_a_chat_that_gave_up(tmp_path):
    gave_up = {"record_chat": (NOW - timedelta(seconds=600)).isoformat()}
    tip = said(health(tmp_path, [read(200)], gave_up=gave_up))[1]
    assert SLOW in tip and "Chat stopped recording" in tip and "Everything else" not in tip


def test_a_hand_is_not_kept_up_for_somebody_who_is_not_read(tmp_path):
    raw = forty(tmp_path, [(m, FULL) for m in range(21)] + [(m, SHORT) for m in range(21, 41)])
    path = raw / "panel.jsonl"
    path.write_text(path.read_text(encoding="utf-8").replace(f"{LAST}, Video on", f"{LAST}, Hand raised, Video on"),
                    encoding="utf-8")
    live = {}
    page = shown(ld.build(raw, T0, export=live, seminar="Demo", tz=IST))
    assert "0 Hands up" in page and "Hand up 40 m" not in page


def rotating(people, first, last, header):
    """Short reads of `people` (row numbers): each misses 4 of them, a different 4 every time."""
    return [(m, [r for i, r in enumerate(people) if not (m * 4) % len(people) <= i < (m * 4) % len(people) + 4], header)
            for m in range(first, last + 1)]


def test_an_unchanged_header_marks_nobody_even_with_rows_never_read(tmp_path):
    reads = [(m, FULL) for m in range(11)] + rotating(range(38), 11, 30, 40)  # rows 38 and 39 never read
    page, export = report(forty(tmp_path, reads))
    assert export["events"] == [] and not re.search(r"left between|Left \d\d:\d\d", shown(page))


def test_one_leaver_is_marked_when_the_header_dropped_by_one(tmp_path):
    reads = [(m, FULL) for m in range(11)] + rotating(range(39), 11, 30, 39)
    _, export = report(forty(tmp_path, reads))
    assert [(e[1], e[2]) for e in export["events"]] == [(LAST, "left between 19:10 and 19:11")]
