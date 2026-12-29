"""What the report says about the parts that weren't recorded. Made-up data."""
import importlib.util
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_gaps", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

IST = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 1, 7, 19, 0, tzinfo=IST)
PEOPLE = ["Ann Demo, Video on", "Bob Demo, Video off"]


def at(minute):
    return (T0 + timedelta(minutes=minute)).isoformat()


def jl(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def recording(tmp_path, spans, ended=60, **session):
    """spans = [(first minute, last minute)] with a good read each minute; the Stop was at `ended`."""
    raw = tmp_path / "2026-01-07-1900-demo"
    raw.mkdir()
    jl(raw / "panel.jsonl", [{"ts": at(m), "status": "ok", "items": PEOPLE, "expected": 2, "read_s": 1.0}
                             for a, b in spans for m in range(a, b + 1)])
    if ended is not None:
        (raw / "session.json").write_text(json.dumps(
            {"started": at(0), "ended": at(ended), "utc_offset_min": 330, **session}), encoding="utf-8")
    return raw


def report(raw, **kwargs):
    export = {}
    page = ld.build(raw, T0, final=True, export=export, seminar="Demo", tz=IST, **kwargs)
    return page, export


def shown(page):
    body = re.sub(r"<(script|style).*?</\1>", " ", page, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", body).split())


def test_a_gap_is_at_the_top_and_nobody_left_because_of_it(tmp_path):
    page, export = report(recording(tmp_path, [(0, 40), (60, 70)], ended=70))
    assert export["not_recorded"] == ["Not recorded: 19:40-20:00."]
    for text in (shown(page), shown(export["email_html"])):
        assert text.index("Not recorded: 19:40-20:00.") < text.index("In Zoom")
    assert "Left early ·" not in shown(page) and "In and out ·" not in shown(page)
    rows = [dict(zip(export["people_header"], r)) for r in export["people"]]
    present = [v for r in rows for k, v in r.items() if "present" in k.lower()]
    assert present and all(50 <= float(v) <= 53 for v in present), present   # not 70: the gap isn't counted


def test_a_list_closed_at_the_start_makes_nobody_late(tmp_path):
    raw = recording(tmp_path, [(12, 60)])
    closed = [{"ts": at(m), "status": "no_list", "items": []} for m in range(12)]
    jl(raw / "panel.jsonl", closed + [json.loads(x) for x in (raw / "panel.jsonl").read_text().splitlines()])
    page, export = report(raw)
    assert export["not_recorded"] == ["Not recorded: 19:00-19:12."]
    assert "Joined late" not in shown(page).split("Not recorded")[1].split("People")[1].split("More")[0]


def test_a_recording_that_ends_long_before_stop_says_so(tmp_path):
    assert report(recording(tmp_path, [(0, 30)]))[1]["not_recorded"] == ["Last reading 19:30."]


def test_the_report_says_the_pc_was_asleep_only_when_the_runner_saw_it(tmp_path):
    raw = recording(tmp_path, [(0, 10), (42, 60)], slept=[[at(10), at(42)]])
    assert report(raw)[1]["not_recorded"] == ["Not recorded: 19:10-19:42 (the PC was asleep)."]


def test_an_old_folder_without_session_json_claims_no_gap_at_the_start(tmp_path):
    assert report(recording(tmp_path, [(20, 40)], ended=None))[1]["not_recorded"] == []


def test_a_complete_recording_has_no_such_line(tmp_path):
    page, export = report(recording(tmp_path, [(0, 60)]))
    assert export["not_recorded"] == [] and "Not recorded:" not in shown(page)


def test_live_json_carries_the_lines_for_the_finished_row(tmp_path):
    export = report(recording(tmp_path, [(0, 30)]))[1]
    ld.write_live(tmp_path, export, IST)
    assert json.loads((tmp_path / "live.json").read_text(encoding="utf-8"))["not_recorded"] == ["Last reading 19:30."]


def test_a_person_seen_but_never_timed_does_not_stop_the_report(tmp_path):
    """25 Nov: the final report crashed on somebody without a first and last time."""
    raw = recording(tmp_path, [(0, 30)], ended=30)
    jl(raw / "tiles.jsonl", [{"ts": at(1), "status": "ok", "tiles": ["Cara Demo, Active speaker"]}])
    jl(raw / "chat.jsonl", [{"ts": at(2), "sender": "Dev Demo", "time": "19:02", "text": "hello"}])
    page, export = report(raw)
    assert "Cara Demo" in shown(page) and export["xlsx"]


def test_the_report_has_no_developer_text(tmp_path):
    page, export = report(recording(tmp_path, [(0, 30)], ended=30))
    for text in (page, export["email_html"]):
        assert "not tracked" not in text and "data/raw" not in text


def test_no_complete_read_means_no_count_not_zero(tmp_path):
    raw = recording(tmp_path, [])
    jl(raw / "panel.jsonl", [{"ts": at(1), "status": "ok", "items": PEOPLE, "expected": 81, "partial": True}])
    assert report(raw)[1]["here_now"] is None
