"""The page, the WhatsApp text, the report, Excel and people.csv say the same thing. Made-up names.

A session on disk is built with the real --final entry point, then read back through the web server."""
import csv
import html
import io
import json
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone

from test_web_app import app, serve, tools  # noqa: F401  (fixtures)
import class_list
import live_dashboard as ld
import session_store as store
from attendance import choose

SEMINAR = "Demo Seminar"
SID = "2026-01-07-1500-demo-seminar"
START = datetime(2026, 1, 7, 9, 30, tzinfo=timezone.utc)
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

LISTED = ["Asha Rao", "Asharani Demo", "Ravi Kumar", "Devi Test", "Old Timer", "Meena Iyer", "Sam Staff"]
ZOOM = ["Asha Rao", "Asha", "Sam Staff", "Old Timer", "RK phone", "Meera / Asha Rao", "Mira P / Ravi",
        "# Tara Helper", "% Zed", "Hari Host (Co-host)"]
ASHA = "Asha joined, but isn't on the class list. Asharani Demo is on the list and hasn't joined. Asha Rao is already in."


def panel(root, sid, reads):
    """reads = [(seconds from the start, [Zoom rows])]; each read lasts until the next, at most 2 minutes."""
    raw = store.raw_dir(root, sid)
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "panel.jsonl").write_text("".join(json.dumps(
        {"ts": (START + timedelta(seconds=at)).isoformat(), "status": "ok", "expected": len(rows),
         "items": [f"{n}, Video on, Audio muted" for n in rows]}) + "\n" for at, rows in reads), encoding="utf-8")


def session(root, rows=ZOOM, names=LISTED, state="done"):
    store.raw_dir(root, SID).mkdir(parents=True)
    store.save(root, store.Session(id=SID, seminar=SEMINAR, utc_offset_min=330, started=START.isoformat(), state=state))
    panel(root, SID, [(i * 60, rows) for i in range(5)])
    class_list.save(root, SEMINAR, [{"name": n, "group": "", "communicator": "", "aliases": "", "listed": "yes",
                                     "role": "staff" if n == "Sam Staff" else "member"} for n in names], {"name", "role"})


def build(root):
    assert ld.main(["--raw", str(root / "raw"), "--session", SID, "--final", "--no-email",
                    "--stop-file", str(root / "STOP")]) == 0
    return store.report_dir(root, SID)


def decide(root):
    choose(root, SEMINAR, "RK phone", "person", "Ravi Kumar")
    choose(root, SEMINAR, "Meera / Asha Rao", "guest")
    choose(root, SEMINAR, "Mira P / Ravi", "guest", "Meera / Asha Rao")
    choose(root, SEMINAR, "Old Timer", "skip")
    choose(root, SEMINAR, "Meena Iyer", "skip")
    choose(root, SEMINAR, "# Tara Helper", "count")


def page_numbers(page):
    return {k: int(n) for k, n in re.findall(r"<button type=button class='nb[^']*' data-f='(\w+)'><b>(\d+)</b>", page)}


def sheets(data):
    """{sheet name: [row as a list of cell texts]}"""
    z = zipfile.ZipFile(io.BytesIO(data))
    words = ["".join(t.text or "" for t in si.iter(NS + "t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))]
    names = [s.get("name") for s in ET.fromstring(z.read("xl/workbook.xml")).iter(NS + "sheet")]
    found = {}
    for i, name in enumerate(names, 1):
        rows = []
        for row in ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml")).iter(NS + "row"):
            cells = {}
            for c in row.iter(NS + "c"):
                v = c.find(NS + "v")
                if v is not None:
                    col = 0
                    for letter in re.match("[A-Z]+", c.get("r")).group():
                        col = col * 26 + ord(letter) - 64
                    cells[col] = words[int(v.text)] if c.get("t") == "s" else v.text
            rows.append([cells.get(n, "") for n in range(1, max(cells, default=0) + 1)])
        found[name] = rows
    return found


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def attendance(app):
    r = app.get("/api/session/attendance?id=" + SID)
    assert r.status == 200, r.body
    return r.json


def test_every_place_says_the_same(app):
    session(app.root)
    decide(app.root)
    out = build(app.root)
    got = attendance(app)
    want = {"attended": ["Asha Rao", "Ravi Kumar", "Sam Staff", "Tara Helper"], "not_joined": ["Asharani Demo", "Devi Test"],
            "guests": ["Meera / Asha Rao"], "team": ["Hari Host", "Zed"], "skipped": ["Meena Iyer", "Old Timer"]}
    assert {k: got[k] for k in want} == want
    note = got["unknown"][0]["note"]
    assert note == ASHA + " Same person as one of them?"
    assert got["outdated"] is False
    assert "Attended: *4*\nGuests: *1*" in got["text"] and "Asha joined" not in got["text"]

    page = (out / "report.html").read_text(encoding="utf-8")
    email = next(out.glob("*-email.html")).read_text(encoding="utf-8")
    for text in (page, email):
        n = page_numbers(text)
        assert (n["att"], n["nj"], n["guest"], n["team"], n["unsorted"]) == (4, 2, 1, 2, 1)
        assert n["zoom"] == 9  # the two guest names are one; "Asha", Old Timer and the rest are there
        assert html.escape(note) in text and "1 name to check, see Notes" in text
        assert re.search(r"data-n='old timer[^']*'.*?Not counted", text)
    assert "type=\"application/octet-stream\"" not in email and "Blob" not in email

    book = sheets(next(out.glob("*.xlsx")).read_bytes())
    summary = {r[0]: r[1:] for r in book["Summary"] if r}
    for label, count in (("Attended", 4), ("Not joined", 2), ("Guests", 1), ("Hosts and helpers", 2)):
        assert summary[label][0] == f"{count} people", label
    assert summary["Not joined"][1] == "1 name to check, see Notes"
    assert [r[1] for r in book["Follow up"] if r[0] == "Not joined"] == want["not_joined"]
    assert [note] in book["Notes"]
    groups = {r[2]: r[5] for r in book["Groups"][1:]}
    assert [groups[n] for n in ("Asharani Demo", "Old Timer", "Meena Iyer", "Ravi Kumar")] == [
        "No", "Not counted", "Not counted", "Yes"]

    for rows in (read_csv(out / "people.csv"), [dict(zip(book["People"][0], r)) for r in book["People"][1:]]):
        as_ = lambda what: sorted(r.get("name", r.get("Name")) for r in rows  # noqa: E731
                                  if r.get("counted_as", r.get("Counted as")) == what)
        assert as_("Attended") == want["attended"]
        assert as_("Guest") == ["Meera / Asha Rao"]
        assert as_("Host or helper") == ["Hari Host", "Zed"]
        assert as_("Not counted") == ["Old Timer"]
        assert as_("Not sorted") == ["Asha"]

    live = json.loads((out / "live.json").read_text(encoding="utf-8"))
    assert live["listed"] == {"joined": 4, "total": 6}


def test_rebuild_is_offered_after_a_choice_until_it_is_done(app):
    session(app.root)
    build(app.root)
    assert attendance(app)["outdated"] is False
    before = (store.raw_dir(app.root, SID) / "panel.jsonl").read_bytes()
    choose(app.root, SEMINAR, "Asha", "person", "Asharani Demo")
    assert attendance(app)["outdated"] is True  # also in a page opened afresh
    out = build(app.root)
    assert attendance(app)["outdated"] is False and "Asharani Demo" in attendance(app)["attended"]
    assert page_numbers((out / "report.html").read_text(encoding="utf-8"))["att"] == len(attendance(app)["attended"])
    assert (store.raw_dir(app.root, SID) / "panel.jsonl").read_bytes() == before


def test_an_old_live_json_still_opens_and_is_offered_a_rebuild(app):
    session(app.root)
    out = build(app.root)
    live = json.loads((out / "live.json").read_text(encoding="utf-8"))
    del live["built"]
    for p in live["zoom_people"]:
        del p["marked"], p["zoom_kind"]
    (out / "live.json").write_text(json.dumps(live), encoding="utf-8")
    got = attendance(app)
    assert got["available"] and got["outdated"] is True and "Asha Rao" in got["attended"]


def test_minutes_of_one_person_with_several_names_are_joined_not_picked(app):
    """19:00-19:11 as one name, then until 20:40 as another: 100 minutes. Two devices for 60 minutes: 60."""
    session(app.root, names=["Asha Demo", "Ravi Test"])
    others = [f"Guest {c} / Host" for c in "ABCDEFGH"]  # so that two leaving doesn't look like a breakout
    reads = [(i * 60, (["Asha"] if i < 11 else ["Asha Demo"]) + (["Ravi Test", "Ravi phone"] if i < 60 else []) + others)
             for i in range(100)]
    panel(app.root, SID, reads)
    choose(app.root, SEMINAR, "Asha", "person", "Asha Demo")
    choose(app.root, SEMINAR, "Ravi phone", "person", "Ravi Test")
    rows = {r["name"]: r for r in read_csv(build(app.root) / "people.csv")}
    assert (rows["Asha Demo"]["present_min"], rows["Asha Demo"]["camera_min"], rows["Asha Demo"]["camera_pct"]) == (
        "100.0", "100.0", "100")
    assert (rows["Ravi Test"]["present_min"], rows["Ravi Test"]["camera_pct"]) == ("60.0", "100")
    book = sheets(next(store.report_dir(app.root, SID).glob("*.xlsx")).read_bytes())
    groups = {r[2]: r[6] for r in book["Groups"][1:]}
    assert round(float(groups["Asha Demo"])) == 100 and round(float(groups["Ravi Test"])) == 60


def test_copy_to_email_downloads_the_gmail_safe_copy(app):
    session(app.root)
    out = build(app.root)
    assert app.get("/api/sessions").json["sessions"][0]["files"]["email"] is True
    r = app.get(f"/report/{SID}/email")
    assert r.status == 200 and r.headers["Content-Disposition"] == f'attachment; filename="{SID}-email.html"'
    assert r.body == next(out.glob("*-email.html")).read_bytes()
    assert b"application/octet-stream" not in r.body and b"Blob" not in r.body
    next(out.glob("*-email.html")).unlink()
    assert app.get("/api/sessions").json["sessions"][0]["files"]["email"] is False
    assert app.get(f"/report/{SID}/email").status == 404


def test_breakout_rooms_do_not_change_the_class_list_total(app):
    """Guests, helpers and unsorted names are placed in the rooms too; "x of y on the class list" leaves them out."""
    session(app.root)
    decide(app.root)
    rooms = [{"room": "Group 1", "count": 4,
              "members": [{"name": n, "joined": True} for n in ("Asha Rao", "Asha", "Mira P / Ravi", "# Tara Helper")]}]
    (store.raw_dir(app.root, SID) / "rooms.jsonl").write_text("".join(json.dumps(
        {"ts": (START + timedelta(seconds=60 + i * 30)).isoformat(), "status": "ok", "rooms": rooms}) + "\n"
        for i in range(3)), encoding="utf-8")
    out = build(app.root)
    book = sheets(next(out.glob("*.xlsx")).read_bytes())
    summary = {r[0]: r[1:] for r in book["Summary"] if r}
    # on the list: Asha Rao, Ravi Kumar, Sam Staff came; Asharani Demo and Devi Test didn't
    assert summary["Attended"][1].startswith("3 of 5 on the class list")
    n = page_numbers((out / "report.html").read_text(encoding="utf-8"))
    got = attendance(app)
    assert (n["att"], n["nj"], n["guest"], n["team"]) == tuple(len(got[k]) for k in ("attended", "not_joined", "guests", "team"))


def test_a_locked_choices_file_still_gives_a_report_but_no_email(app, monkeypatch, tmp_path, capsys):
    session(app.root)
    choose(app.root, SEMINAR, "Asha", "person", "Asharani Demo")
    choose(app.root, SEMINAR, "Sam Staff", "skip")
    sent = []
    import zt.emailer
    monkeypatch.setattr(zt.emailer, "send_report", lambda *a, **k: sent.append(a))
    config = tmp_path / "config.toml"
    config.write_text('[email]\nto = ["a@example.com"]\nauto = true\n', encoding="utf-8")
    real = ld.attendance.Path.read_text

    def locked(path, *a, **k):
        if path.name.endswith(".choices.json"):
            raise PermissionError("in use")
        return real(path, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(ld.attendance.Path, "read_text", locked)
        m.setattr(store.time, "sleep", lambda _: None)
        assert ld.main(["--raw", str(app.root / "raw"), "--session", SID, "--final", "--config", str(config),
                        "--stop-file", str(app.root / "STOP")]) == 0
    assert "can't be read" in capsys.readouterr().err and sent == []
    assert (store.report_dir(app.root, SID) / "report.html").is_file()
    assert attendance(app)["outdated"] is True  # once the file can be read again


def test_one_person_on_two_devices_raises_one_hand(app):
    session(app.root, names=["Asha Demo"])
    raw = store.raw_dir(app.root, SID)
    (raw / "panel.jsonl").write_text("".join(json.dumps(
        {"ts": (START + timedelta(seconds=i * 60)).isoformat(), "status": "ok", "expected": 2,
         "items": [f"{n}, Video off, Audio muted, Hand raised" for n in ("Asha Demo", "Asha phone")]}) + "\n"
        for i in range(5)), encoding="utf-8")
    choose(app.root, SEMINAR, "Asha phone", "person", "Asha Demo")
    (row,) = read_csv(build(app.root) / "people.csv")
    assert (row["present_min"], row["raises"], row["hand_up_min"]) == ("5.0", "1", "5.0")


def test_the_details_cover_every_name_a_person_used(app):
    session(app.root, names=["Asha Demo"])
    others = [f"Guest {c} / Host" for c in "ABCDEFGH"]
    panel(app.root, SID, [(i * 60, ["Asha Demo" if i < 6 else "AD phone"] + others) for i in range(8)])
    raw = store.raw_dir(app.root, SID)
    (raw / "chat.jsonl").write_text(json.dumps({"ts": (START + timedelta(minutes=7)).isoformat(), "sender": "AD phone",
                                                "time": "15:07", "text": "from the phone"}) + "\n", encoding="utf-8")
    (raw / "rooms.jsonl").write_text(json.dumps(
        {"ts": (START + timedelta(minutes=7)).isoformat(), "status": "ok",
         "rooms": [{"room": "Group 7", "count": 1, "members": [{"name": "AD phone", "joined": True}]}]}) + "\n",
        encoding="utf-8")
    choose(app.root, SEMINAR, "AD phone", "person", "Asha Demo")
    page = (build(app.root) / "report.html").read_text(encoding="utf-8")
    detail = page[page.index("<b>Asha Demo</b> · first seen"):]
    detail = detail[:detail.index("</dl>")]
    assert "from the phone" in detail and "Group 7" in detail.split("Breakout room")[1]
    assert "joined" in detail.split("Joins &amp; leaves")[1]  # the phone's


def test_copy_to_email_goes_by_the_date_in_the_name_not_by_the_file_time(app):
    session(app.root)
    out = store.report_dir(app.root, SID)
    out.mkdir(parents=True)
    names = ["report-2026-01-07-1500-email.html", "report-2026-01-07-2100-email.html", "report-2026-01-07-final-email.html"]
    for newest, expect in ((1, names[1]), (2, names[2])):
        for i, name in enumerate(names[:newest + 1]):
            (out / name).write_text(name, encoding="utf-8")
            os.utime(out / name, (2_000_000_000 - i * 100,) * 2)  # the older the name, the later it was touched
        assert app.get(f"/report/{SID}/email").body.decode() == expect
