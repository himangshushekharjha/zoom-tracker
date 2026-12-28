import csv

from factories import t

from zt.metrics import NOTE_SCRIBE, NOTE_SCRIBE_ONLY, PersonMetrics, RoomStats
from zt.report import CSV_FIELDS, Coverage, ReportMeta, person_row, render_html, write_csv


def make_person():
    p = PersonMetrics("id:5", "Asha Rao", "5", ["Asha – 5"], ["name_differs_from_roster"],
                      first_seen=t(0), last_seen=t(2400), last_seen_approx=True,
                      logout_note=NOTE_SCRIBE, ranges=[(t(0), t(1140))])
    p.rooms["session"] = RoomStats(present_min=19.0, camera_min=5.5, unmuted_min=1.0, unmute_count=2,
                                   talk_min=0.5, turns=1, talk_share=0.25, silent=False)
    p.rooms["room-3"] = RoomStats(present_min=9.0)
    p.scribe = {"room-3": {"spoke": True, "camera": False}}
    return p


def test_person_row_formats_values():
    row = person_row(make_person(), "session")
    assert set(row) == set(CSV_FIELDS)
    assert row["first_seen"] == "19:00:00" and row["last_seen"] == "~19:40:00"
    assert row["present_ranges"] == "19:00:00–19:19:00"
    assert row["logout_note"] == NOTE_SCRIBE and row["flags"] == "name_differs_from_roster"
    assert row["session_present_min"] == "19.0" and row["session_camera_min"] == "5.5"
    assert row["session_unmute_count"] == "2" and row["session_talk_share"] == "0.25"
    assert row["session_silent"] == "no" and row["returned_after_breakout"] == "no"
    assert row["rooms_observed"] == "room-3" and row["rooms_present_min"] == "9.0"
    assert row["rooms_talk_min"] == "n/a" and row["rooms_turns"] == "n/a" and row["rooms_silent"] == "n/a"
    assert row["rooms_unmute_count"] == "0"
    assert row["scribe_rooms"] == "room-3" and row["scribe_spoke"] == "yes" and row["scribe_camera"] == "no"


def test_scribe_only_row_has_blank_observer_columns():
    p = PersonMetrics("id:9", "Vik Das", "9", [], ["scribe_only"], logout_note=NOTE_SCRIBE_ONLY,
                      scribe={"room-2": {"spoke": True, "camera": True}})
    row = person_row(p, "session")
    assert row["first_seen"] == "" and row["session_present_min"] == ""
    assert row["rooms_observed"] == "" and row["rooms_present_min"] == ""
    assert row["scribe_rooms"] == "room-2" and row["scribe_camera"] == "yes"


def test_write_csv_header_and_unicode(tmp_path):
    path = tmp_path / "report.csv"
    write_csv([make_person()], "session", path)
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0].keys()) == CSV_FIELDS
    assert rows[0]["display_names"] == "Asha – 5"


def test_html_escapes_and_shows_warnings_and_coverage():
    p = make_person()
    p.name = "<b>Asha</b>"
    meta = ReportMeta("2026-11-04", "session", t(3600),
                      [Coverage("laptop-1", "session", t(0), t(3600), 700, 0, 1)],
                      ["Observer laptop-1 (session) has no data from 19:03:02 to 19:06:40 IST"])
    page = render_html([p], meta)
    assert "&lt;b&gt;Asha&lt;/b&gt;" in page and "<b>Asha" not in page
    assert "has no data from 19:03:02" in page
    assert "1 participants" in page and "laptop-1" in page
    assert "19:00:00–19:19:00" in page


def test_html_body_stays_under_gmail_clip_limit():
    people = []
    for i in range(250):
        p = make_person()
        p.name, p.id = f"Participant Number {i}", str(i)
        people.append(p)
    page = render_html(people, ReportMeta("2026-11-04", "session", t(3600)))
    assert len(page.encode("utf-8")) < 100_000
    assert "<style>" in page and 'style="' not in page.split("</head>")[1]
