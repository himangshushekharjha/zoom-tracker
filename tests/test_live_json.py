"""live.json: the live numbers and guest list the local web page reads."""
import importlib.util
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_live_json", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

DATE = "2026-11-04"
T0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)
HEAD = "group,communicator,name,role,aliases,listed\n"
GUEST = "Meera Pillai / Ann"


def jl(path, recs):
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


@pytest.fixture
def data(tmp_path):
    raw = tmp_path / "raw" / DATE
    raw.mkdir(parents=True)
    all_in = ["Ann, Video on", "Bob, Video off", GUEST + ", Video off"]
    reads = [all_in] * 3 + [["Ann, Video on", GUEST + ", Video off"]] * 3  # Bob leaves
    jl(raw / "panel.jsonl", [{"ts": (T0 + timedelta(seconds=30 * i)).isoformat(), "status": "ok", "items": items,
                              "expected": len(items)} for i, items in enumerate(reads)])
    (tmp_path / "roster.csv").write_text(HEAD + "1,Cara,Ann,member,,yes\n", encoding="utf-8")
    return tmp_path


def run(data, *extra):
    return ld.main(["--raw", str(data / "raw"), "--date", DATE, "--since", "19:40", "--seminar", "Demo Seminar",
                    "--roster", str(data / "roster.csv"), "--stop-file", str(data / "STOP"), *extra])


def read(folder):
    return json.loads((folder / "live.json").read_text(encoding="utf-8"))


def kinds(live):
    return {p["name"]: (p["joined"], p["kind"]) for p in live["zoom_people"]}


def two_refreshes(data, monkeypatch, between):
    """Run the live loop for two refreshes, calling between() after the first; live.json after each."""
    seen = []

    def sleep(_):
        seen.append(read(data / "raw" / DATE))
        if len(seen) == 1:
            between()
        else:
            (data / "STOP").touch()

    monkeypatch.setattr(ld.time, "sleep", sleep)
    until = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    # the STOP file is checked before sleeping, so one more refresh runs after the second sleep
    assert run(data, "--loop", "1", "--until", until) == 0
    return seen


def test_live_json_lists_people_and_reloads_class_list(data, monkeypatch, capsys):
    roster = data / "roster.csv"
    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    first, second = two_refreshes(data, monkeypatch, lambda: roster.write_text(
        HEAD + "1,Ann,Ann,communicator,,yes\n", encoding="utf-8"))
    assert set(first) == {"updated", "here_now", "zoom_people", "listed", "built", "not_recorded"}
    assert first["listed"] == {"joined": 1, "total": 1}
    assert datetime.fromisoformat(first["updated"]) >= before
    assert first["here_now"] == 2
    assert kinds(first) == {"Ann": (True, "participant"), "Bob": (True, "participant"), GUEST: (True, "participant")}
    assert kinds(second)["Ann"] == (True, "communicator")
    assert capsys.readouterr().out.count("roster:") == 1  # said once, not on every refresh


def test_live_loop_keeps_the_last_class_list_when_it_cannot_be_read(data, monkeypatch):
    roster = data / "roster.csv"
    roster.write_text(HEAD + "1,Ann,Ann,communicator,,yes\n", encoding="utf-8")
    panel = data / "raw" / DATE / "panel.jsonl"

    def between():  # a half-saved class list, and a newcomer that shows the page still refreshes
        roster.write_bytes(HEAD.encode() + b"1,Ann,\x81\x00\n")  # neither UTF-8 nor cp1252
        with panel.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": (T0 + timedelta(seconds=180)).isoformat(), "status": "ok",
                                "items": ["Ann, Video on", "Zed, Video on"], "expected": 2}) + "\n")

    first, second = two_refreshes(data, monkeypatch, between)
    assert kinds(second)["Ann"] == (True, "communicator")
    assert "Zed" not in kinds(first) and kinds(second)["Zed"] == (True, "participant")


def locked_live_json(monkeypatch):
    real = os.replace

    def replace(src, dst):
        if Path(dst).name == "live.json":
            raise PermissionError("a reader holds the file")
        real(src, dst)

    monkeypatch.setattr(ld.store.os, "replace", replace)


def test_locked_live_json_does_not_stop_the_live_page(data, monkeypatch, capsys):
    locked_live_json(monkeypatch)
    assert run(data) == 0
    raw = data / "raw" / DATE
    assert (raw / "dashboard.html").exists() and not (raw / "live.json").exists()
    assert not list(raw.glob("*.tmp"))
    assert "live.json not written" in capsys.readouterr().err


def test_final_report_writes_live_json_in_the_report_folder(data):
    assert run(data, "--final", "--no-email") == 0
    live = read(data / "reports" / DATE)
    assert live["here_now"] == 2 and len(live["zoom_people"]) == 3
    assert live["listed"] == {"joined": 1, "total": 1}
    assert not (data / "raw" / DATE / "live.json").exists()


def test_locked_live_json_does_not_stop_the_final_report(data, monkeypatch):
    locked_live_json(monkeypatch)
    assert run(data, "--final", "--no-email") == 0
    out = data / "reports" / DATE
    assert (out / "events.csv").exists() and not (out / "live.json").exists()


@pytest.mark.parametrize("extra, page", [((), "raw/{}/dashboard.html"),
                                         (("--final", "--no-email"), "reports/{}/report.html")])
def test_session_runs_use_the_sessions_time_zone(tmp_path, extra, page):
    sid = ld.store.create(tmp_path, "Demo Seminar", T0.astimezone(ld.zone(60))).id
    jl(tmp_path / "raw" / sid / "panel.jsonl",
       [{"ts": (T0 + timedelta(seconds=30 * i)).isoformat(), "status": "ok", "items": ["Ann, Video on"], "expected": 1}
        for i in range(3)])
    assert ld.main(["--raw", str(tmp_path / "raw"), "--session", sid, "--stop-file", str(tmp_path / "STOP"), *extra]) == 0
    html = (tmp_path / page.format(sid)).read_text(encoding="utf-8")
    text = " ".join(re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style).*?</(script|style)>", " ", html, flags=re.S)).split())
    assert "UTC+01:00" in text and not re.search(r"\bIST\b", text)
    assert "15:15" in text and sid not in text


def test_live_json_says_when_each_name_was_last_seen(data):
    assert run(data) == 0
    seen = {p["name"]: datetime.fromisoformat(p["last"]) for p in read(data / "raw" / DATE)["zoom_people"]}
    assert seen["Bob"] < seen["Ann"]


def test_zoom_kind_says_what_zoom_shows_whatever_the_class_list_says(data):
    (data / "roster.csv").write_text(HEAD + "1,Cara,Ann,staff,,yes\n", encoding="utf-8")
    assert run(data) == 0
    seen = {p["name"]: (p["kind"], p["zoom_kind"]) for p in read(data / "raw" / DATE)["zoom_people"]}
    assert seen["Ann"] == ("host", "participant")


def test_a_final_report_reads_an_ansi_class_list(data):
    (data / "roster.csv").write_bytes((HEAD + "1,Cara,Ann,member,José,yes\n").encode("cp1252"))
    assert run(data, "--final", "--no-email") == 0
    assert read(data / "reports" / DATE)["listed"] == {"joined": 1, "total": 1}
