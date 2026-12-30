"""attendance.py: who came, the choices about unknown names, the WhatsApp text and their routes. Made-up names."""
import json
import os

import pytest

from test_web_app import app, finished, serve, tools  # noqa: F401  (fixtures and a finished session)
import attendance
import class_list
import roster as rostermod
import session_store as store
from attendance import Attendance, choose, read_choices, summarise, whatsapp_text

SEMINAR = "Demo Seminar"
CLASS = ["Asha Rao", "Ravi Kumar", "Meena Iyer"]


def people(*names, **extra):
    return [{"name": n, "joined": True, "kind": "participant", **extra} for n in names]


def save_list(root, *names, **columns):
    rows = [{"name": n, "group": "", "communicator": "", "role": "member", "aliases": "", "listed": "yes", **columns}
            for n in names]
    class_list.save(root, SEMINAR, rows, {"name", *columns})


def roster(root):
    return rostermod.load_roster(root / "rosters" / "demo-seminar.csv")


def now(root, zoom):
    """The attendance as the page would get it, with the saved list and choices."""
    return summarise(zoom, roster(root), read_choices(root, SEMINAR))


def aliases(root, name):
    return next(r["aliases"] for r in class_list.read(root, SEMINAR) if r["name"] == name)


def file_of(root):
    return root / "rosters" / "demo-seminar.choices.json"


# ---- counting ---------------------------------------------------------------------------------------

def test_attended_counts_two_devices_once(tmp_path):
    save_list(tmp_path, *CLASS)
    a = now(tmp_path, people("Asha Rao", "asha rao (me)", "Rao Asha") + [
        {"name": "Ravi Kumar", "joined": False, "kind": "participant"}])
    assert a.attended == ["Asha Rao"]
    assert a.not_joined == ["Meena Iyer", "Ravi Kumar"]  # only seen in a breakout room is not joined
    assert a.unknown == [] and a.guests == []


def test_class_list_people_count_whatever_their_role(tmp_path):
    save_list(tmp_path, "Asha Rao", role="staff")
    a = now(tmp_path, people("Asha Rao", kind="host"))
    assert a.attended == ["Asha Rao"] and a.team == []


def test_team_is_known_only_by_symbol(tmp_path):
    save_list(tmp_path, *CLASS)
    zoom = people("% Zed Host", kind="host") + people("^ Yan Lead", kind="leader") + people(
        "# Xia Helper", kind="assistant") + people("Old Communicator", kind="communicator")
    a = now(tmp_path, zoom)
    assert a.team == ["Xia Helper", "Yan Lead", "Zed Host"]
    assert [u["name"] for u in a.unknown] == ["Old Communicator"]  # that kind only ever came from a list


def test_skip_removes_from_count_and_undo_restores(tmp_path):
    save_list(tmp_path, *CLASS)
    zoom = people("Asha Rao", "Some Visitor")
    for name in ("Asha Rao", "Some Visitor", "Meena Iyer"):
        choose(tmp_path, SEMINAR, name, "skip")
    a = now(tmp_path, zoom)
    assert a.attended == [] and a.unknown == []
    assert a.skipped == ["Asha Rao", "Meena Iyer", "Some Visitor"]
    assert a.not_joined == ["Ravi Kumar"]
    choose(tmp_path, SEMINAR, "Asha Rao", "undo")
    assert now(tmp_path, zoom).attended == ["Asha Rao"]


def test_skip_leaves_the_other_choice_underneath(tmp_path):
    save_list(tmp_path, *CLASS)
    zoom = people("AR phone")
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    choose(tmp_path, SEMINAR, "AR phone", "skip")
    assert now(tmp_path, zoom).attended == []
    choose(tmp_path, SEMINAR, "AR phone", "undo")
    assert now(tmp_path, zoom).attended == ["Asha Rao"]


# ---- guests ------------------------------------------------------------------------------------------

def test_guest_names_wait_to_be_accepted(tmp_path):
    save_list(tmp_path, *CLASS)
    a = now(tmp_path, people("Meera Pillai / Asha Rao", "Kiran Das (she/her)", "Devi w/ iPad"))
    assert {u["name"]: u["maybe_guest"] for u in a.unknown} == {
        "Meera Pillai / Asha Rao": True, "Kiran Das (she/her)": False, "Devi w/ iPad": False}
    assert a.guests == [] and "Meera" not in whatsapp_text(a, SEMINAR, "7 Jan 2026")


def test_guest_renames_merge(tmp_path):
    save_list(tmp_path, "Asha Rao")
    zoom = [{"name": n, "joined": True, "kind": "participant", "last": f"2026-01-07T10:0{i}:00+00:00"}
            for i, n in enumerate(["Ravi Kumar", "Ravi Kumar / Asha", "^02 ravi kumar / Asha Rao"])]
    choose(tmp_path, SEMINAR, "Ravi Kumar / Asha", "guest")
    a = now(tmp_path, zoom[::-1])  # the page's order is by talk time, not by when
    assert a.guests == ["ravi kumar / Asha Rao"] and a.unknown == [] and a.attended == []


def test_a_guest_number_is_not_dropped_from_the_middle(tmp_path):
    for n in ("Guest 1 / Asha", "Guest 2 / Asha"):
        choose(tmp_path, SEMINAR, n, "guest")
    assert len(summarise(people("Guest 1 / Asha", "Guest 2 / Asha"), None, read_choices(tmp_path, SEMINAR)).guests) == 2


def test_the_class_list_wins_over_a_guest_name(tmp_path):
    save_list(tmp_path, *CLASS)
    choose(tmp_path, SEMINAR, "Ravi Kumar / Asha", "guest")
    a = now(tmp_path, people("Ravi Kumar"))
    assert a.attended == ["Ravi Kumar"] and a.guests == []


def test_guests_with_different_names_can_be_merged_and_undone(tmp_path):
    zoom = people("Meera P / Asha", "Mira Pillai / Asha")
    choose(tmp_path, SEMINAR, "Meera P / Asha", "guest")
    choose(tmp_path, SEMINAR, "Mira Pillai / Asha", "guest")
    assert len(now(tmp_path, zoom).guests) == 2
    choose(tmp_path, SEMINAR, "Mira Pillai / Asha", "guest", "Meera P / Asha")
    assert now(tmp_path, zoom).guests == ["Meera P / Asha"]
    with pytest.raises(class_list.ListError):  # round in a circle
        choose(tmp_path, SEMINAR, "Meera P / Asha", "guest", "Mira Pillai / Asha")
    choose(tmp_path, SEMINAR, "Mira Pillai / Asha", "undo")  # guests again, each by their own name
    assert now(tmp_path, zoom).guests == ["Meera P / Asha", "Mira Pillai / Asha"]
    choose(tmp_path, SEMINAR, "Mira Pillai / Asha", "undo")
    assert [u["name"] for u in now(tmp_path, zoom).unknown] == ["Mira Pillai / Asha"]


def test_same_guest_follows_a_chain_and_accepts_the_target(tmp_path):
    zoom = people("A One / Asha", "B Two / Asha", "C Three / Asha")
    choose(tmp_path, SEMINAR, "A One / Asha", "guest", "B Two / Asha")
    choose(tmp_path, SEMINAR, "B Two / Asha", "guest", "C Three / Asha")
    assert now(tmp_path, zoom).guests == ["C Three / Asha"]
    assert now(tmp_path, people("A One")).guests == ["C Three / Asha"]  # the others didn't come this time


def test_undoing_the_target_leaves_the_other_a_guest(tmp_path):
    zoom = people("A One / Asha", "B Two / Asha")
    choose(tmp_path, SEMINAR, "A One / Asha", "guest", "B Two / Asha")
    choose(tmp_path, SEMINAR, "B Two / Asha", "undo")
    a = now(tmp_path, zoom)
    assert a.guests == ["A One / Asha"] and [u["name"] for u in a.unknown] == ["B Two / Asha"]


# ---- remembering ------------------------------------------------------------------------------------

def test_choice_is_remembered_for_the_next_session(tmp_path):
    save_list(tmp_path, *CLASS)
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    choose(tmp_path, SEMINAR, "Meera Pillai / Asha Rao", "guest")
    assert aliases(tmp_path, "Asha Rao") == "AR phone"
    a = now(tmp_path, people("AR phone", "meera pillai / Ann"))
    assert a.attended == ["Asha Rao"] and a.guests == ["meera pillai / Ann"] and a.unknown == []
    choose(tmp_path, SEMINAR, "AR phone", "undo")
    assert aliases(tmp_path, "Asha Rao") == ""
    assert [u["name"] for u in now(tmp_path, people("AR phone")).unknown] == ["AR phone"]


def test_person_choice_beats_a_tied_match(tmp_path):
    save_list(tmp_path, "Anil Shah", "Zara Shah", aliases="Shah family")
    choose(tmp_path, SEMINAR, "Shah family", "person", "Zara Shah")
    assert now(tmp_path, people("Shah family")).attended == ["Zara Shah"]


def test_undo_keeps_an_alias_the_class_list_already_had(tmp_path):
    save_list(tmp_path, "Asha Rao", aliases="AR phone")
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    choose(tmp_path, SEMINAR, "AR phone", "undo")
    assert aliases(tmp_path, "Asha Rao") == "AR phone"


def test_a_new_choice_drops_the_old_one(tmp_path):
    save_list(tmp_path, *CLASS)
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    choose(tmp_path, SEMINAR, "AR phone", "person", "Meena Iyer")
    assert aliases(tmp_path, "Asha Rao") == "" and aliases(tmp_path, "Meena Iyer") == "AR phone"
    choose(tmp_path, SEMINAR, "AR phone", "guest")
    assert aliases(tmp_path, "Meena Iyer") == ""
    assert read_choices(tmp_path, SEMINAR)["person"] == {}
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    assert read_choices(tmp_path, SEMINAR)["guest"] == {}


def test_undo_works_after_the_person_or_the_list_is_gone(tmp_path):
    save_list(tmp_path, *CLASS)
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    save_list(tmp_path, "Meena Iyer")
    choose(tmp_path, SEMINAR, "AR phone", "undo")
    assert read_choices(tmp_path, SEMINAR)["person"] == {}
    choose(tmp_path, SEMINAR, "MI", "person", "Meena Iyer")
    (tmp_path / "rosters" / "demo-seminar.csv").unlink()
    choose(tmp_path, SEMINAR, "MI", "undo")
    assert read_choices(tmp_path, SEMINAR)["person"] == {}


def test_person_must_be_on_the_class_list(tmp_path):
    save_list(tmp_path, *CLASS)
    with pytest.raises(class_list.ListError):
        choose(tmp_path, SEMINAR, "AR phone", "person", "Nobody Here")
    with pytest.raises(ValueError):
        choose(tmp_path, SEMINAR, "AR phone", "dance")
    assert not file_of(tmp_path).exists()


def test_locked_choices_are_not_wiped(tmp_path, monkeypatch):
    save_list(tmp_path, *CLASS)
    choose(tmp_path, SEMINAR, "Someone", "skip")
    before = file_of(tmp_path).read_bytes()
    real = attendance.Path.read_text

    def locked(path, *a, **k):
        if path.name.endswith(".choices.json"):
            raise PermissionError("in use")
        return real(path, *a, **k)

    monkeypatch.setattr(attendance.Path, "read_text", locked)
    monkeypatch.setattr(store.time, "sleep", lambda _: None)
    with pytest.raises(OSError):
        read_choices(tmp_path, SEMINAR)
    with pytest.raises(OSError):
        choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    assert file_of(tmp_path).read_bytes() == before and aliases(tmp_path, "Asha Rao") == ""


def test_a_failed_write_takes_the_new_alias_back(tmp_path, monkeypatch):
    save_list(tmp_path, *CLASS)

    def full(*a):
        raise OSError("disk full")

    monkeypatch.setattr(attendance.store, "write_json", full)
    with pytest.raises(OSError):
        choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    assert aliases(tmp_path, "Asha Rao") == ""


@pytest.mark.parametrize("content", ["{half", "[]", '{"skip": "Ann"}', '{"guest": {"a": 1}}'])
def test_damaged_choices_are_kept_aside_before_writing(tmp_path, content):
    (tmp_path / "rosters").mkdir()
    file_of(tmp_path).write_text(content, encoding="utf-8")
    with pytest.raises(attendance.Damaged):
        read_choices(tmp_path, SEMINAR)
    choose(tmp_path, SEMINAR, "Ann", "skip")
    assert read_choices(tmp_path, SEMINAR)["skip"] == ["Ann"]
    kept = list((tmp_path / "rosters").glob("demo-seminar.choices.*.bak.json"))
    assert [p.read_text(encoding="utf-8") for p in kept] == [content]


# ---- without a class list, suggestions and the text ----------------------------------------------------

def test_no_class_list(tmp_path):
    zoom = people("Asha Rao", "asha rao", "Ravi Kumar", "Meera / Asha") + people("% Zed", kind="host")
    a = now(tmp_path, zoom)
    assert a.attended == ["asha rao", "Ravi Kumar"] and a.team == ["Zed"] and a.not_joined == []
    assert [(u["name"], u["maybe_guest"], u["suggest"]) for u in a.unknown] == [("Meera / Asha", True, [])]
    choose(tmp_path, SEMINAR, "Ravi Kumar", "skip")  # the page sends the name it shows
    assert now(tmp_path, zoom).attended == ["asha rao"]


def test_suggestions_put_those_not_joined_first(tmp_path):
    save_list(tmp_path, "Ravi Kumar", "Ravi Menon", "Ravi Shah", "Ravi Das", "Meena Iyer")
    a = now(tmp_path, people("Ravi Kumar", "Ravi K phone"))
    (only,) = a.unknown
    assert len(only["suggest"]) == 3 and "Meena Iyer" not in only["suggest"]
    assert "Ravi Kumar" not in only["suggest"]  # they are already here: the others come first


A = Attendance(attended=["Asha Rao", "Ravi Kumar"], not_joined=["Meena Iyer"], skipped=[],
               guests=["Meera Pillai / Asha Rao"], team=["Zed"], unknown=[{"name": "Q", "suggest": [], "maybe_guest": False}])


def test_whatsapp_text_is_exact():
    assert whatsapp_text(A, "My Seminar", "7 Jan 2026") == (
        "*My Seminar – 7 Jan 2026*\nAttended: *2*\nGuests: *1*\n\n*Attended (2)*\n1. Asha Rao\n2. Ravi Kumar\n\n"
        "*Guests (1)*\n1. Meera Pillai / Asha Rao")


def test_whatsapp_text_with_nobody():
    empty = Attendance([], [], [], [], [], [])
    assert whatsapp_text(empty, "My Seminar", "7 Jan 2026") == "*My Seminar – 7 Jan 2026*\nAttended: *0*\nGuests: *0*"


# ---- the routes ---------------------------------------------------------------------------------------

def live(app, sid, folder, zoom):
    (folder(app.root, sid) / "live.json").write_text(json.dumps(
        {"updated": "", "here_now": 1, "zoom_people": zoom, "listed": None}), encoding="utf-8")


def attendance_of(app, sid):
    r = app.get("/api/session/attendance?id=" + sid)
    assert r.status == 200, r.body
    return r.json


def test_text_and_page_totals_agree(app):
    sid = finished(app)
    save_list(app.root, *CLASS)
    live(app, sid, store.raw_dir, people("Stale Person"))
    live(app, sid, store.report_dir, people("Asha Rao", "Ravi Kumar", "AR phone", "Meera Pillai / Asha Rao",
                                            "Nobody Known") + [{"joined": True}, "junk"])
    assert app.post("/api/choice", {"seminar": SEMINAR, "name": "Meera Pillai / Asha Rao", "action": "guest"}).status == 200
    got = attendance_of(app, sid)
    assert got["available"] and got["state"] == "done" and got["roster"] == sorted(CLASS)
    assert got["attended"] == ["Asha Rao", "Ravi Kumar"] and got["guests"] == ["Meera Pillai / Asha Rao"]
    assert [u["name"] for u in got["unknown"]] == ["AR phone", "Nobody Known"]
    assert got["choices"] == [{"name": "Meera Pillai / Asha Rao", "label": "Guest: Meera Pillai / Asha Rao"}]
    assert got["text"].startswith("*Demo Seminar – 7 Jan 2026*\nAttended: *2*\nGuests: *1*\n")
    assert f"*Attended ({len(got['attended'])})*" in got["text"] and f"*Guests ({len(got['guests'])})*" in got["text"]
    assert "AR phone" not in got["text"] and got["warning"] == ""


def test_attendance_without_live_json_says_so(app):
    sid = finished(app)
    assert attendance_of(app, sid) == {"available": False, "state": "done"}
    (store.report_dir(app.root, sid) / "live.json").write_text("{half", encoding="utf-8")
    assert attendance_of(app, sid) == {"available": False, "state": "done"}
    assert app.get("/api/session/attendance?id=../x").status == 400
    assert app.get("/api/session/attendance").status == 400
    assert app.send("GET", "/api/session/attendance?id=" + sid, headers={}).status == 403


def test_damaged_choices_are_said(app):
    sid = finished(app)
    live(app, sid, store.report_dir, people("Ann"))
    (app.root / "rosters").mkdir()
    file_of(app.root).write_text("{half", encoding="utf-8")
    got = attendance_of(app, sid)
    assert got["attended"] == ["Ann"] and "can't be read" in got["warning"]


def test_choice_input_is_checked(app):
    save_list(app.root, *CLASS)
    good = {"seminar": SEMINAR, "name": "AR phone", "action": "person", "person": "Asha Rao"}
    for bad in ({"seminar": ""}, {"name": ""}, {"name": "  "}, {"name": 5}, {"name": "a\nb"}, {"name": "x" * 301},
                {"name": "\ud800"}, {"action": "dance"}, {"action": None}, {"person": None}, {"person": 3},
                {"person": "Nobody Here"}, {"action": "guest", "person": "b\x00"}):
        r = app.post("/api/choice", {**good, **bad})
        assert r.status == 400 and r.json["error"], bad
    assert not file_of(app.root).exists()
    assert app.post("/api/choice", good).status == 200
    assert app.post("/api/choice", {**good, "action": "undo", "person": None}).status == 200
    assert aliases(app.root, "Asha Rao") == ""
    assert app.post("/api/choice", good, **{"X-Zoom-Tracker": None}).status == 403


def test_exact_and_guest_names_need_no_fuzzy_matching(tmp_path, monkeypatch):
    """Comparing everyone with everyone takes most of a minute for a big seminar; the page asks every few seconds."""
    save_list(tmp_path, "Asha Rao", "Ravi Kumar", "Meena Iyer", aliases="")

    def slow(*a):
        raise AssertionError("compared the slow way")

    monkeypatch.setattr(rostermod, "score", slow)
    found = rostermod.match_detail(roster(tmp_path), ["Asha Rao", "Kumar Ravi", "MeenaIyer", "Some Guest / Ann"])
    assert found == {"Asha Rao": ("Asha Rao", 1.0, "exact"), "Kumar Ravi": ("Ravi Kumar", 1.0, "same"),
                     "MeenaIyer": ("Meena Iyer", 1.0, "same")}


def test_an_accepted_guest_is_not_lost_to_a_near_match(tmp_path):
    """Only the same name (or an alias) is "on the class list"; "Colin Testerly Q" just looks like Colin Testerly."""
    save_list(tmp_path, "Asha Rao", "Colin Testerly")
    assert now(tmp_path, people("Colin Testerly Q")).attended == []
    choose(tmp_path, SEMINAR, "Colin Testerly Q / Asha", "guest")
    a = now(tmp_path, people("Colin Testerly Q"))
    assert a.attended == [] and a.guests == ["Colin Testerly Q"] and "Colin Testerly" in a.not_joined


def test_nobody_is_in_two_lists(tmp_path):
    save_list(tmp_path, *CLASS)
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    choose(tmp_path, SEMINAR, "AR phone", "skip")
    a = now(tmp_path, people("AR phone"))
    assert a.skipped == ["Asha Rao"] and "Asha Rao" not in a.not_joined + a.attended
    a = now(tmp_path, people("AR phone", "Asha Rao"))  # the other device counts
    assert a.attended == ["Asha Rao"] and a.skipped == [] and "Asha Rao" not in a.not_joined


# ---- the team is known by symbol, not by what the class list once said ----------------------------------

@pytest.mark.parametrize("old_file", [False, True])
def test_undo_after_a_rebuild_leaves_a_staff_alias_unsorted(tmp_path, old_file):
    """The rebuilt live.json says "host" for an alias of a staff member; without the choice it is just unknown."""
    save_list(tmp_path, "Asha Rao", role="staff")
    choose(tmp_path, SEMINAR, "AR phone", "person", "Asha Rao")
    zoom = people("AR phone", kind="host", **({} if old_file else {"zoom_kind": "participant"}))
    assert now(tmp_path, zoom).attended == ["Asha Rao"]
    choose(tmp_path, SEMINAR, "AR phone", "undo")
    a = now(tmp_path, zoom)
    assert a.team == [] and [u["name"] for u in a.unknown] == ["AR phone"]


def test_team_follows_zoom_kind_when_live_json_has_it():
    zoom = (people("Zed Host", kind="participant", zoom_kind="host") +  # marked host by Zoom, no symbol
            people("% Yan", kind="host"))                                # an older file: the symbol says so
    a = summarise(zoom, None, {"guest": {}, "person": {}, "skip": []})
    assert a.team == ["Yan", "Zed Host"] and a.attended == []


# ---- a class list saved by Excel ----------------------------------------------------------------------

def ansi_list(root):
    (root / "rosters").mkdir(parents=True, exist_ok=True)
    (root / "rosters" / "demo-seminar.csv").write_bytes(
        "group,communicator,name,role,aliases,listed\r\n,,José Demo,member,,yes\r\n".encode("cp1252"))


def test_a_class_list_saved_as_ansi_loads(tmp_path):
    ansi_list(tmp_path)
    assert list(roster(tmp_path).people) == ["José Demo"]


def test_the_page_reads_a_class_list_saved_as_ansi(app):
    sid = finished(app)
    ansi_list(app.root)
    live(app, sid, store.report_dir, people("José Demo"))
    assert attendance_of(app, sid)["attended"] == ["José Demo"]


# ---- asked every few seconds --------------------------------------------------------------------------

def test_the_answer_is_kept_until_a_file_changes(app, monkeypatch):
    sid = finished(app)
    live(app, sid, store.report_dir, people("Ann Demo"))
    looks = []
    real = attendance.summarise
    monkeypatch.setattr(attendance, "summarise", lambda *a: looks.append(1) or real(*a))
    first = attendance_of(app, sid)
    assert attendance_of(app, sid) == first and len(looks) == 1
    live(app, sid, store.report_dir, people("Ann Demo", "Ben Demo"))
    assert attendance_of(app, sid)["attended"] == ["Ann Demo", "Ben Demo"]
    save_list(app.root, "Ann Demo")  # the class list appears
    assert [u["name"] for u in attendance_of(app, sid)["unknown"]] == ["Ben Demo"]
    choose(app.root, SEMINAR, "Ben Demo", "guest")  # the choices appear
    assert attendance_of(app, sid)["guests"] == ["Ben Demo"]
    file_of(app.root).unlink()
    assert attendance_of(app, sid)["guests"] == [] and len(looks) == 5
