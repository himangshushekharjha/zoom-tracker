"""The Participants list with a waiting room: headings and people not yet admitted are not participants, and Zoom's
own host marking counts. Row texts as Zoom shows them, made-up names."""
import csv
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def load(name, alias):
    spec = importlib.util.spec_from_file_location(alias, TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ld = load("live_dashboard", "waiting_dashboard")
rr = load("record_raw", "waiting_record_raw")
import rawnames  # noqa: E402  (tools is on the path once the modules above are loaded)
import recording  # noqa: E402

HOST = "Hari Host, (Host, me), Computer audio muted,Video off, Press Tab for more options"


def row(name):
    return f"{name}, Computer audio muted,Video off, Press Tab for more options"


def admit(name):
    return f"{name}, Press Space to admit"


WAITING = ["Waiting room (3), Expanded, Tab to admit all", admit("Asha Demo"), admit("Ravi Test"),
           admit("Meera / Asha"), "Joined (2), Expanded", HOST, row("Joined Kumar")]
ADMITTED = ["Waiting room (2), Expanded, Tab to admit all", admit("Ravi Test"), admit("Meera / Asha"),
            "Joined (3), Expanded", HOST, row("Joined Kumar"), row("Asha Demo")]


@pytest.mark.parametrize("text", ["Waiting room (3), Expanded, Tab to admit all", "Waiting room (1), Expanded",
                                  "Waiting room (1), Collapsed", "Joined (1), Expanded", "Joined (12), Collapsed",
                                  admit("Asha Demo"), admit("Meera / Asha")])
def test_headings_and_waiting_people_are_not_rows_of_the_meeting(text):
    assert rawnames.meeting_rows([text, HOST])[0] == [HOST]


def test_a_person_named_joined_stays_a_person():
    rows, joined, collapsed = rawnames.meeting_rows([row("Joined Kumar"), "Joined (1), Expanded"])
    assert rows == [row("Joined Kumar")] and joined == 1 and not collapsed
    assert rawnames.person(rows[0]) == "Joined Kumar"
    assert rawnames.meeting_rows([row("Ann")]) == ([row("Ann")], None, False)
    assert rawnames.meeting_rows(["Joined (2), Collapsed"])[2] is True


@pytest.mark.parametrize("tag", ["(Host)", "(me)", "(Co-host)", "(Host, me)", "(Co-host, me)"])
def test_the_name_is_clean_and_the_host_mark_is_seen(tag):
    text = f"Hari Host, {tag}, Computer audio muted,Video off"
    assert rawnames.person(text) == "Hari Host"
    assert rawnames.person(f"Hari Host {tag}") == "Hari Host" and ld.chat_key(f"Hari Host, {tag}") == "hari host"
    assert rawnames.host_row(text) is ("host" in tag.lower())


@pytest.fixture
def recorded(tmp_path):
    """Four reads of the old kind: every row kept, the header count and "partial" as they were then."""
    raw = tmp_path / "raw" / "2026-11-04"
    raw.mkdir(parents=True)
    t0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)
    reads = [WAITING, WAITING, ADMITTED, ADMITTED]
    (raw / "panel.jsonl").write_text("".join(json.dumps(
        {"ts": (t0 + timedelta(seconds=30 * i)).isoformat(), "status": "ok", "items": items,
         "expected": 6, "partial": i < 2}) + "\n" for i, items in enumerate(reads)), encoding="utf-8")
    return tmp_path


def test_a_rebuild_repairs_a_waiting_room_recording(recorded):
    before = (recorded / "raw" / "2026-11-04" / "panel.jsonl").read_bytes()
    assert ld.main(["--raw", str(recorded / "raw"), "--date", "2026-11-04", "--since", "19:40", "--seminar",
                    "Demo Seminar", "--final", "--no-email", "--stop-file", str(recorded / "STOP")]) == 0
    out = recorded / "reports" / "2026-11-04"
    live = json.loads((out / "live.json").read_text(encoding="utf-8"))
    seen = {p["name"]: (p["joined"], p["zoom_kind"]) for p in live["zoom_people"]}
    assert seen == {"Hari Host": (True, "host"), "Joined Kumar": (True, "participant"),
                    "Asha Demo": (True, "participant")}
    assert live["here_now"] == 3
    with open(out / "people.csv", encoding="utf-8-sig", newline="") as f:
        people = {r["name"]: r for r in csv.DictReader(f)}
    assert set(people) == set(seen)
    with open(out / "events.csv", encoding="utf-8-sig", newline="") as f:
        events = [(r["name"], r["event"]) for r in csv.DictReader(f)]
    assert events == [("Asha Demo", "joined")]  # from admission
    assert (recorded / "raw" / "2026-11-04" / "panel.jsonl").read_bytes() == before


def test_the_class_list_role_wins_over_zooms_mark(recorded):
    (recorded / "roster.csv").write_text("group,communicator,name,role,aliases,listed\n1,,Hari Host,member,,yes\n",
                                         encoding="utf-8")
    assert ld.main(["--raw", str(recorded / "raw"), "--date", "2026-11-04", "--since", "19:40", "--seminar",
                    "Demo Seminar", "--roster", str(recorded / "roster.csv"), "--stop-file",
                    str(recorded / "STOP")]) == 0
    live = json.loads((recorded / "raw" / "2026-11-04" / "live.json").read_text(encoding="utf-8"))
    host = next(p for p in live["zoom_people"] if p["name"] == "Hari Host")
    assert (host["kind"], host["zoom_kind"]) == ("participant", "host")


# ---- the recorder ----------------------------------------------------------------------------------------

class List:
    """Zoom's list as the recorder sees it: `page` rows at a time, moved by the wheel."""

    def __init__(self, rows, page):
        self.rows, self.page, self.top, self.wheels = rows, page, 0, []

    def Exists(self, maxSearchSeconds=0):
        return True

    def GetChildren(self):
        return [type("Item", (), {"Name": r, "ControlTypeName": "ListItemControl"})
                for r in self.rows[self.top:self.top + self.page]]


def window(monkeypatch, lst, header):
    class Missing:
        def Exists(self, maxSearchSeconds=0):
            return True

        Name = f"Participants ({header})"

    def wheel(win, lst, notches):
        lst.wheels.append(notches)
        lst.top = max(0, min(len(lst.rows) - lst.page, lst.top + notches))

    monkeypatch.setattr(rr, "post_wheel", wheel)
    monkeypatch.setattr(rr.time, "sleep", lambda _: None)
    monkeypatch.setattr(rr, "wait_rows_change", lambda lst, before, **k: rr.list_items(lst))
    return type("Win", (), {"Name": "Zoom Meeting", "ListControl": lambda self, **k: lst,
                            "TextControl": lambda self, **k: Missing()})()


LONG = ([f"Waiting room (12), Expanded, Tab to admit all"] + [admit(f"Waiter {i:02}") for i in range(12)]
        + ["Joined (6), Expanded", HOST] + [row(n) for n in ("Ann", "Ben", "Cara", "Dev", "Waiter 00")])


@pytest.mark.parametrize("header", [6, 18])  # whether Zoom's header counts the waiting room isn't known
def test_a_long_waiting_room_is_scrolled_past(monkeypatch, header):
    lst = List(LONG, 5)
    got = rr.read_panel([window(monkeypatch, lst, header)])
    assert got["status"] == "ok" and not got["partial"] and got["expected"] == 6
    assert rr._unique(got["items"]) == {"Hari Host", "Ann", "Ben", "Cara", "Dev", "Waiter 00"}
    assert "Waiting room (12), Expanded, Tab to admit all" in got["items"]  # the raw rows are kept
    assert -lst.wheels[0] >= len(LONG)  # far enough up to reach the top
    assert lst.top == 0
    assert got["attempts"] == 1  # one full read is enough, whatever the header counts


def test_a_list_with_nobody_waiting_goes_to_the_top_once(monkeypatch):
    lst = List(["Joined (40), Expanded"] + [row(f"Person {i:02}") for i in range(40)], 5)
    got = rr.read_panel([window(monkeypatch, lst, 40)])
    assert len(rr._unique(got["items"])) == 40 and got["attempts"] == 1
    assert sum(n < 0 for n in lst.wheels) == 2  # to the top before reading, and back after


def test_a_first_page_of_waiting_people_is_still_the_list(monkeypatch):
    lst = List(LONG, 8)
    got = rr.read_panel([window(monkeypatch, lst, 18)], scroll=False)  # the readiness check
    assert got["status"] == "ok" and got["partial"] and lst.wheels == []


def test_a_collapsed_joined_section_is_not_everyone_leaving(monkeypatch):
    lst = List(["Waiting room (1), Expanded", admit("Ann"), "Joined (2), Collapsed"], 5)
    assert rr.read_panel([window(monkeypatch, lst, 2)])["status"] == "panel_collapsed"


def test_live_health_counts_only_people_in_the_meeting(tmp_path):
    now = datetime.now(timezone.utc)
    path = tmp_path / "panel.jsonl"
    path.write_text(json.dumps({"ts": now.isoformat(), "status": "ok", "items": WAITING, "expected": None}) + "\n",
                    encoding="utf-8")
    assert recording._tail(path).count == 2


@pytest.mark.parametrize("name", ["Joined (1), Collapsed", "Joined (99), Expanded", "Waiting room (3), Collapsed"])
def test_a_name_that_looks_like_a_heading_is_a_person(name):
    fake = row(name)
    rows, joined, collapsed = rawnames.meeting_rows(["Joined (2), Expanded", HOST, fake])
    assert rows == [HOST, fake] and joined == 2 and not collapsed


def test_a_waiting_row_that_looks_like_a_heading_is_not_one():
    for text in ("Joined (99), Collapsed, Press Space to admit", admit("Joined (1), Collapsed")):
        rows, joined, collapsed = rawnames.meeting_rows(["Joined (1), Expanded", HOST, text])
        assert rows == [HOST] and joined == 1 and not collapsed, text


def test_a_heading_like_name_does_not_mark_the_read_collapsed(monkeypatch):
    names = [HOST] + [row(f"Person {i:02}") for i in range(20)] + [row("Joined (99), Collapsed")]
    got = rr.read_panel([window(monkeypatch, List(["Joined (22), Expanded"] + names, 5), 22)])
    assert got["status"] == "ok" and not got["partial"] and got["expected"] == 22
    assert rawnames.good_read(got)
