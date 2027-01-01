"""Names, room titles, chat and class lists are typed by other people: none of it may reach a report as HTML."""
import csv
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_hostile", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

T0 = datetime(2026, 1, 7, 13, 30, tzinfo=timezone.utc)

# Neither holds a comma or " (": Zoom's row text would be cut there, and the payload with it.
TAG = "<img src=x onerror=alert.call`1`>"
QUOTE = "q'\"><img src=y onerror=b> z' onfocus='c"
RAW = ("<img", "onfocus='c", "\"><")


def at(minutes):
    return (T0 + timedelta(minutes=minutes)).isoformat()


def row(name):
    return f"{name}, Computer audio muted,Video on"


def room(title, *members):
    return ([[1, "TreeItemControl", f"Level 0, {title}, {len(members)} participants"]]
            + [[2, "TreeItemControl", f"Level 1, {m}, "] for m in members])


def record(raw, people, gone, rooms, chat_of):
    """30 one-minute reads; `gone` leave the main list at minute 10 and are read in the rooms from then on."""
    raw.mkdir(parents=True)

    def jl(name, records):
        (raw / name).write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    reads = []
    for minute in range(30):
        items = [row(n) for n in people if minute < 10 or n not in gone]
        items += [f"{QUOTE}, Computer audio unmuted,Video on, Hand raised", row(QUOTE)]  # a hand, a second device
        reads.append({"ts": at(minute), "status": "ok", "items": items, "expected": len(items)})
    jl("panel.jsonl", reads)
    jl("tiles.jsonl", [{"ts": at(m / 6), "status": "ok", "tiles": [f"{TAG}, Computer audio unmuted, Active speaker"]}
                      for m in range(60)])
    jl("rooms.jsonl", [{"ts": at(m), "status": "ok", "nodes": rooms} for m in range(10, 30)])
    jl("chat.jsonl", [{"ts": at(2), "sender": n, "time": "19:02", "text": chat_of} for n in people[:3]])


def roster_of(path):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["group", "communicator", "name", "role", "aliases", "listed"])
        w.writerow(["1", TAG, TAG, "communicator", "", "yes"])
        w.writerow(["1", TAG, QUOTE, "member", "", "yes"])
        w.writerow(["2", QUOTE, "Absent " + TAG, "member", "", "yes"])
    return ld.rostermod.load_roster(path)


def pages(tmp_path, gone_count):
    """Every HTML made from a recording full of hostile text: the live page, the report and the email copy."""
    people = [TAG, QUOTE] + [f"Person {i:02} Demo" for i in range(18)]
    gone = people[:gone_count]  # few: a leave is seen per person; many: the move into rooms is inferred
    record(tmp_path / "raw", people, gone, room("Room " + TAG, *gone) + room("Room " + QUOTE), TAG + QUOTE)
    listed = roster_of(tmp_path / "roster.csv")
    out, export = {}, {}
    out["report"] = ld.build(tmp_path / "raw", T0, final=True, export=export, roster=listed, seminar=TAG + QUOTE)
    out["email"], out["summary"] = export["email_html"], export["summary_html"]
    live = {}
    out["dashboard"] = ld.build(tmp_path / "raw", T0, export=live, roster=listed, seminar=TAG + QUOTE)
    out["live summary"] = live["summary_html"]
    return out, export


@pytest.mark.parametrize("gone_count", [2, 14])
def test_hostile_text_is_escaped_everywhere(tmp_path, gone_count):
    out, export = pages(tmp_path, gone_count)
    assert any("Room <img" in e[2] for e in export["events"])  # the room title really reached a label
    for name, page in out.items():
        for raw in RAW:
            assert raw not in page, (name, raw, page[max(0, page.find(raw) - 200):page.find(raw) + 100])
    for name in ("report", "dashboard", "email"):
        assert "&lt;img src=x" in out[name], name
        assert "→ Room &lt;img src=x" in out[name], name


# ---- half an emoji -------------------------------------------------------------------------------------

HALF = "\ud83d"  # one half of a surrogate pair: it can't be written as UTF-8


def test_half_an_emoji_does_not_lose_the_report(tmp_path):
    name = "Asha Demo " + HALF
    raw, out = tmp_path / "data" / "raw" / "s", tmp_path / "data" / "reports" / "s"
    raw.mkdir(parents=True)
    # json.dumps writes the half as an escape, so the file itself is readable
    reads = [{"ts": at(m), "status": "ok", "items": [row(name)] if m < 10 else [row("Ben Sample")], "expected": 1}
             for m in range(30)]
    (raw / "panel.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reads), encoding="utf-8")
    (raw / "chat.jsonl").write_text(json.dumps({"ts": at(2), "sender": name, "time": "19:02", "text": "hi " + HALF}) + "\n",
                                    encoding="utf-8")
    (raw / "rooms.jsonl").write_text(json.dumps({"ts": at(12), "status": "ok", "nodes": room("Room " + HALF, name)})
                                     + "\n", encoding="utf-8")
    assert ld.run_final(raw, T0, out, False, "none.toml", no_email=True, seminar="Demo " + HALF) == 0
    for file in ("report.html", "people.csv", "chat.csv", "events.csv", "live.json"):
        assert "Asha Demo ?" in (out / file).read_text(encoding="utf-8-sig") or file == "live.json", file
    assert json.loads((out / "live.json").read_text(encoding="utf-8"))["zoom_people"]
    assert list(out.glob("report-*.xlsx")) and list(out.glob("report-*-email.html"))


# ---- the CSVs open in a spreadsheet ---------------------------------------------------------------------

@pytest.mark.parametrize("text", ["=1+1", "+1", "-1+1", "@x", "\t=1+1", " =1+1", "\rplain", "\tplain", "  -1+1",
                                  "\uff1d1+1", "\uff0b1", "\uff0d1", "\uff20x"])
def test_a_cell_that_could_run_is_quoted(text):
    assert ld.csv_text(text) == "'" + text


@pytest.mark.parametrize("text,safe", [("hi;=1+1", "hi;'=1+1"), ("a; +1;@b", "a;' +1;'@b"),
                                       ("x;\t\uff1d1", "x;'\t\uff1d1"), ("=a;=b", "'=a;'=b")])
def test_text_after_a_semicolon_is_quoted_too(text, safe):
    assert ld.csv_text(text) == safe


@pytest.mark.parametrize("text", ["Asha Rao", "see you; bye", "great ;-) thanks", "a - b = c", "~19:02", "#02 Ravi",
                                  "^ Meena", "\u2192 Room 1", ""])
def test_ordinary_text_is_left_alone(text):
    assert ld.csv_text(text) == text
    assert ld.csv_text(-3.5) == -3.5  # numbers stay numbers


def test_a_room_title_cannot_run_in_the_events_csv(tmp_path):
    people = [f"Person {i:02} Demo" for i in range(20)]
    record(tmp_path / "raw", people, people[:2], room("Room 1;=1+1", *people[:2]), "hello")
    export = {}
    ld.build(tmp_path / "raw", T0, final=True, export=export, seminar="Demo")
    events = [e[2] for e in export["events"]]
    assert any(";'=1+1" in e for e in events) and not any(";=1+1" in e for e in events)


@pytest.mark.parametrize("text,safe", [("hi\n=1+1", "hi\n'=1+1"), ("a\r@b", "a\r'@b"), ("x\n  \uff0b1", "x\n'  \uff0b1"),
                                       ("see you\nbye ;-)", "see you\nbye ;-)"), ("a\n-) b", "a\n-) b"),
                                       ("\r=1+1", "'\r'=1+1"),
                                       ("Agenda:\n\n- one", "Agenda:\n\n'- one"),
                                       ("a\n \r\n\t=1", "a\n \r\n'\t=1")])
def test_text_after_a_line_break_is_quoted_too(text, safe):
    assert ld.csv_text(text) == safe
