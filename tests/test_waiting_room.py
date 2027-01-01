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


def window(monkeypatch, lst, header, title="Zoom Meeting"):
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
    return type("Win", (), {"Name": title, "ListControl": lambda self, **k: lst,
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


# ---- section headings of other shapes, and invitees who haven't joined -------------------------------------
# The text of a not-joined row hasn't been seen on a real PC: these are the likely shapes.

HEADINGS = ["Joined (10)", "Waiting room (3)", "Not joined (4), Expanded", "Not Joined (4)", "Invited (2), Collapsed",
            "In this meeting (5), Expanded", "In the meeting (5)", "Panelists (2), Expanded", "Observers (1), Collapsed"]


@pytest.mark.parametrize("text", HEADINGS)
def test_a_heading_of_any_of_these_shapes_is_not_a_person(text):
    assert rawnames.meeting_rows([text, HOST])[0] == [HOST]


def test_a_bare_name_with_a_number_stays_a_person():
    assert rawnames.meeting_rows(["Asha Demo (2)", HOST])[0] == ["Asha Demo (2)", HOST]


@pytest.mark.parametrize("name", ["Not joined (4), Expanded", "Invited (2)", "In this meeting (1), Collapsed"])
def test_a_person_named_like_a_new_heading_hides_nobody(name):
    rows, joined, collapsed = rawnames.meeting_rows(["Joined (3)", row(name), HOST, row("Ann")])
    assert rows == [row(name), HOST, row("Ann")] and joined == 3 and not collapsed


@pytest.mark.parametrize("heading", ["Not joined (3), Expanded", "Invited (3)"])
def test_rows_under_not_joined_are_not_in_the_meeting_up_to_the_next_heading(heading):
    items = [heading, "Asha Demo", "Ravi Test, Press Tab for more options", row("Really Here"), "Dev Demo",
             "Observers (1), Expanded", "Meera Demo"]
    assert rawnames.meeting_rows(items)[0] == [row("Really Here"), "Meera Demo"]


@pytest.mark.parametrize("end", ["Not joined", "Accepted", "Declined", "Maybe", "No response",
                                 "Maybe, Press Tab for more options."])
def test_a_row_ending_in_an_invitation_answer_is_not_in_the_meeting(end):
    assert rawnames.meeting_rows([f"Asha Demo, {end}", HOST])[0] == [HOST]
    assert rawnames.meeting_rows([row(f"Asha, {end}")])[0] == [row(f"Asha, {end}")]  # a name, with audio and video


@pytest.mark.parametrize("word", ["In this meeting", "In the meeting"])
def test_in_this_meeting_counts_as_joined_and_not_joined_never_does(word):
    rows, joined, collapsed = rawnames.meeting_rows([f"{word} (2), Expanded", HOST, row("Ann"), "Not joined (40)"])
    assert rows == [HOST, row("Ann")] and joined == 2 and not collapsed
    assert rawnames.meeting_rows([f"{word} (2), Collapsed", "Not joined (1), Expanded", "Ben Demo"])[1:] == (2, True)
    read = {"status": "ok", "expected": 42, "partial": True,
            "items": [f"{word} (2)", HOST, row("Ann"), "Not joined (40)"] + [f"Guest {i:02}" for i in range(40)]}
    assert rawnames.good_read(read) and not rawnames.short_read(rawnames.meeting_only(read))
    assert rawnames.meeting_only(read)["expected"] == 2


INVITEES = [f"Invitee {i:02}" for i in range(60)]
WITH_INVITEES = (["Joined (12), Expanded", HOST] + [row(f"Person {i:02}") for i in range(11)]
                 + ["Not joined (60), Expanded"] + INVITEES)


@pytest.mark.parametrize("left_at,answer", [(0, ""), (0, ", No response"), (65, ", No response")])
def test_a_scrolled_read_keeps_invitees_out_when_their_heading_is_off_screen(monkeypatch, left_at, answer):
    # the user can leave the list scrolled down among the invitees
    lst = List([i + answer if i in INVITEES else i for i in WITH_INVITEES], 5)
    lst.top = left_at
    got = rr.read_panel([window(monkeypatch, lst, 12)])
    assert got["status"] == "ok" and not got["partial"] and got["expected"] == 12
    assert rr._unique(got["items"]) == {"Hari Host", *(f"Person {i:02}" for i in range(11))}


def test_a_screen_of_bare_invitee_names_is_not_taken_for_the_meeting(monkeypatch):
    lst = List(WITH_INVITEES, 5)
    lst.top = 40
    got = rr.read_panel([window(monkeypatch, lst, 12)])
    assert got == {"status": "no_list", "items": []}  # no audio or video anywhere: not read at all


def test_an_invitee_and_a_joined_person_of_one_name_are_not_one_row(monkeypatch):
    items = ["Not joined (1), Expanded", "Ann", "Joined (6), Expanded", HOST] + [row(n) for n in
             ("Ann", "Ben", "Cara", "Dev", "Eli")]
    got = rr.read_panel([window(monkeypatch, List(items, 4), 6)])
    assert rr._unique(got["items"]) == {"Hari Host", "Ann", "Ben", "Cara", "Dev", "Eli"} and not got["partial"]


def test_the_report_has_only_the_people_in_the_meeting(tmp_path):
    raw = tmp_path / "raw" / "2026-11-04"
    raw.mkdir(parents=True)
    items = (["Waiting room (1)", admit("Wait Demo"), "Joined (3)", HOST, row("Asha Demo"), "", row("Ravi Test"),
              "Panelists (0), Expanded", "Not joined (2), Expanded", "Absent Demo", "Busy Demo, No response",
              "Invited (1)", "Other Demo, Accepted", "In this meeting (3), Expanded"])
    t0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)
    (raw / "panel.jsonl").write_text("".join(json.dumps(
        {"ts": (t0 + timedelta(seconds=30 * i)).isoformat(), "status": "ok", "items": items, "expected": 7})
        + "\n" for i in range(4)), encoding="utf-8")
    before = (raw / "panel.jsonl").read_bytes()
    assert ld.main(["--raw", str(tmp_path / "raw"), "--date", "2026-11-04", "--since", "19:40", "--seminar",
                    "Demo Seminar", "--stop-file", str(tmp_path / "STOP"), "--final", "--no-email"]) == 0
    live = json.loads((tmp_path / "reports" / "2026-11-04" / "live.json").read_text(encoding="utf-8"))
    assert sorted(p["name"] for p in live["zoom_people"]) == ["Asha Demo", "Hari Host", "Ravi Test"]
    assert live["here_now"] == 3
    assert (raw / "panel.jsonl").read_bytes() == before


# ---- a list left scrolled among the invitees ------------------------------------------------------------------

JOINED = {"Hari Host", *(f"Person {i:02}" for i in range(11))}


class Known(List):
    """A list Windows can tell apart from another."""

    def GetRuntimeId(self):
        return [42, id(self)]


def test_a_popped_out_participants_window_is_read_wherever_it_was_left(monkeypatch):
    lst = List(WITH_INVITEES, 8)
    lst.top = 45
    got = rr.read_panel([window(monkeypatch, lst, 12, title="Participants (12)")])
    assert got["status"] == "ok" and rr._unique(got["items"]) == JOINED and lst.top == 0


def test_a_list_read_before_is_known_again_among_the_invitees(monkeypatch):
    lst = Known(WITH_INVITEES, 8)
    docked = window(monkeypatch, lst, 12)
    assert rr.read_panel([docked])["status"] == "ok"
    lst.top = 45
    got = rr.read_panel([docked])
    assert got["status"] == "ok" and rr._unique(got["items"]) == JOINED and lst.top == 0


def test_a_header_alone_does_not_make_the_first_list_the_participants(monkeypatch):
    chat = Known([f"Line {i}" for i in range(30)], 8)  # docked, the first list can be the chat
    assert rr.read_panel([window(monkeypatch, chat, 12)]) == {"status": "no_list", "items": []}
    assert chat.wheels == []


def test_a_rescued_list_that_will_not_scroll_counts_nobody(monkeypatch):
    lst = List(WITH_INVITEES, 8)
    lst.top = 45
    win = window(monkeypatch, lst, 12, title="Participants (12)")
    monkeypatch.setattr(rr, "post_wheel", lambda *a: None)
    assert rr.read_panel([win]) == {"status": "no_list", "items": []}


@pytest.mark.parametrize("left_at", [33, 34, 35, 60])
def test_scrolling_up_does_not_stop_in_the_middle_of_the_meeting(monkeypatch, left_at):
    lst = List([i + ", No response" if i in INVITEES else i for i in WITH_INVITEES], 8)
    lst.top = left_at
    got = rr.read_panel([window(monkeypatch, lst, 12)])
    assert rr._unique(got["items"]) == JOINED and lst.top == 0


@pytest.mark.parametrize("name", ["Joined (4), (me)", "Invited (2), (Guest)", "Not joined (3), (Co-host, me)"])
def test_a_heading_like_name_with_a_zoom_tag_is_a_person(name):
    assert rawnames.meeting_rows([name, HOST])[0] == [name, HOST]


@pytest.mark.parametrize("text", ["Joined (10), Press Tab for more options",
                                  "Not joined (4), Expanded, Press Tab for more options."])
def test_a_heading_with_the_press_tab_hint_is_a_heading(text):
    assert rawnames.meeting_rows([text])[0] == []


# ---- Chat is never the Participants list ---------------------------------------------------------------------

def message(text):
    return f"Asha Demo, , {text}, 19:41, "


class Chat(Known):
    Name = "Chat messages history, use arrow keys to read"


def chat(*texts):
    return Chat([message(t) for t in texts] + [message(f"line {i:02}") for i in range(30)], 8)


def windows(monkeypatch, *each):
    """One Zoom window per (title, lists), the lists in the order a search finds them."""
    window(monkeypatch, List([], 1), 12)  # stands in the wheel

    class Found:
        def __init__(self, found):
            self.found = found

        def Exists(self, maxSearchSeconds=0):
            return self.found

        Name = "Participants (12)"

    def make(title, lists):
        def find(self, foundIndex=1, searchDepth=0):
            return lists[foundIndex - 1] if foundIndex <= len(lists) else Found(False)

        return type("Win", (), {"Name": title, "ListControl": find,
                                "TextControl": lambda self, **k: Found(True)})()

    return [make(title, lists) for title, lists in each]


TEXTS = ("audio is breaking", "the video froze")


@pytest.mark.parametrize("layout", ["docked", "popped out"])
def test_the_participants_are_found_past_a_chat(monkeypatch, layout):
    talk, people = chat(*TEXTS), List(WITH_INVITEES, 8)
    each = ([("Zoom Meeting", [talk, people])] if layout == "docked"
            else [("Meeting chat", [talk]), ("Participants (12)", [people])])
    got = rr.read_panel(windows(monkeypatch, *each))
    assert got["status"] == "ok" and rr._unique(got["items"]) == JOINED and talk.wheels == []


@pytest.mark.parametrize("texts", [TEXTS, ()])
@pytest.mark.parametrize("scroll", [True, False])  # False: the readiness check, which must not say "ready"
def test_a_chat_alone_is_no_list_and_is_never_scrolled(monkeypatch, texts, scroll):
    talk = chat(*texts)
    rr._known_lists.add(tuple(talk.GetRuntimeId()))  # as an earlier read under the old rule left it
    try:
        got = rr.read_panel(windows(monkeypatch, ("Participants (12)", [talk])), scroll=scroll)
    finally:
        rr._known_lists.discard(tuple(talk.GetRuntimeId()))
    assert got == {"status": "no_list", "items": []} and talk.wheels == []


def test_a_chat_is_not_remembered(monkeypatch):
    talk = chat(*TEXTS)
    rr.read_panel(windows(monkeypatch, ("Zoom Meeting", [talk])))
    assert tuple(talk.GetRuntimeId()) not in rr._known_lists


def test_chat_messages_are_not_video_tiles(monkeypatch):
    def control(kind, name):
        return type("C", (), {"ControlTypeName": kind, "Name": name})(), 1

    tile = "Asha Demo, Computer audio unmuted,Video on"
    found = [control("ListControl", Chat.Name), control("ListItemControl", message("audio and video are fine")),
             control("PaneControl", tile)]
    monkeypatch.setattr(rr.auto, "WalkControl", lambda win, maxDepth=6: found)
    assert rr.read_tiles([type("Win", (), {"Name": "Meeting chat"})()])["tiles"] == [tile]
