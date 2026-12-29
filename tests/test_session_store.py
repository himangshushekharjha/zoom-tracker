import importlib.util
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import session_store as ss  # noqa: E402
from session_store import (Session, create, data_root, delete, list_sessions, load, raw_dir,  # noqa: E402
                           read_settings, report_dir, runner_alive, save, seminar_slug, write_settings)
from timeutil import IST, zone  # noqa: E402

NOW = datetime(2026, 1, 7, 19, 0, tzinfo=IST)


def _legacy(root, sid, title=None, ts="2026-01-05T13:30:00.000+00:00"):
    d = root / "raw" / sid
    d.mkdir(parents=True)
    (d / "panel.jsonl").write_text('not json\n' + json.dumps({"ts": ts}) + "\n", encoding="utf-8")
    if title is not None:
        r = root / "reports" / sid
        r.mkdir(parents=True)
        (r / "report.html").write_text(f"<!doctype html><head><title>{title}</title>", encoding="utf-8")


def test_slug_keeps_todays_value_for_latin_names():
    assert seminar_slug("My Seminar") == "my-seminar"
    assert seminar_slug(" Other Seminar 2! ") == "other-seminar-2"
    assert seminar_slug("Café") == "caf"  # accents only: existing class-list files must still be found
    assert seminar_slug("Cafe\u0301 Talk") == "cafe-talk"


def test_slug_never_collides_or_breaks_on_windows():
    a, b = seminar_slug("योग"), seminar_slug("ध्यान")
    assert a and b and a != b
    assert not a.startswith("-") and len(a) == 8
    assert seminar_slug("My Seminar") == "my-seminar" and seminar_slug("CON") == "con-seminar"
    assert seminar_slug("Com1") == "com1-seminar" and seminar_slug("console") == "console"
    assert seminar_slug("योग 2") != seminar_slug("ध्यान 2")
    assert seminar_slug("योग 2").startswith("2-")
    assert seminar_slug("தமிழ் Talk") != seminar_slug("Talk")
    assert seminar_slug("") and seminar_slug("!!!") != seminar_slug("???")
    assert seminar_slug("ABC योग") == seminar_slug("abc योग")


def test_live_dashboard_reexports_the_slug():
    spec = importlib.util.spec_from_file_location("tools_live_dashboard_store", TOOLS / "live_dashboard.py")
    ld = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ld)
    assert ld.seminar_slug is seminar_slug


def test_data_root_depends_on_the_installed_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "REPO", tmp_path / "app")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    (tmp_path / "app").mkdir()
    assert data_root() == tmp_path / "app" / "data"
    (tmp_path / "app" / "installed.marker").write_text("")
    assert data_root() == tmp_path / "local" / "ZoomTrackerData"


def test_create_save_load_round_trip(tmp_path):
    s = create(tmp_path, "My Seminar", NOW)
    assert s == Session(id="2026-01-07-1900-my-seminar", seminar="My Seminar", utc_offset_min=330,
                        started="2026-01-07T13:30:00+00:00")
    assert raw_dir(tmp_path, s.id) == tmp_path / "raw" / s.id and raw_dir(tmp_path, s.id).is_dir()
    assert report_dir(tmp_path, s.id) == tmp_path / "reports" / s.id
    assert load(tmp_path, s.id) == s
    s.state, s.ended, s.runner_pid, s.runner_created = "done", "2026-01-07T14:30:00+00:00", 42, 1.5
    save(tmp_path, s)
    assert load(tmp_path, s.id) == s
    assert [p.name for p in raw_dir(tmp_path, s.id).iterdir()] == ["session.json"]  # no temp files left
    assert load(tmp_path, "2026-01-07-1900-missing") is None


def test_create_uses_the_zone_of_now(tmp_path):
    s = create(tmp_path, "S", datetime(2026, 1, 7, 23, 30, tzinfo=zone(-210)))
    assert s.id == "2026-01-07-2330-s" and s.utc_offset_min == -210
    assert s.started == "2026-01-08T03:00:00+00:00"


def test_same_minute_sessions_get_two_folders(tmp_path):
    a, b = create(tmp_path, "S", NOW), create(tmp_path, "S", NOW)
    assert a.id == "2026-01-07-1900-s" and b.id == "2026-01-07-1900-s-2"
    assert create(tmp_path, "S", NOW).id == "2026-01-07-1900-s-3"


def test_racing_creates_never_share_a_folder(tmp_path):
    ids, gate = [], threading.Barrier(8)

    def go():
        gate.wait()
        ids.append(create(tmp_path, "S", NOW).id)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(ids)) == 8


def test_save_retries_while_the_file_is_held_open(tmp_path, monkeypatch):
    s = create(tmp_path, "S", NOW)
    real, fails = os.replace, [PermissionError(), PermissionError()]

    def flaky(src, dst):
        if fails:
            raise fails.pop()
        real(src, dst)

    monkeypatch.setattr(ss.os, "replace", flaky)
    s.state = "done"
    save(tmp_path, s)
    assert load(tmp_path, s.id).state == "done" and not fails


def test_failed_save_keeps_the_old_file_and_no_temp(tmp_path, monkeypatch):
    s = create(tmp_path, "S", NOW)

    def broken(src, dst):
        raise OSError("disk")

    monkeypatch.setattr(ss.os, "replace", broken)
    s.state = "done"
    with pytest.raises(OSError):
        save(tmp_path, s)
    assert load(tmp_path, s.id).state == "recording"
    assert [p.name for p in raw_dir(tmp_path, s.id).iterdir()] == ["session.json"]


@pytest.mark.parametrize("bad", ["..", "2026-01-07/../../x", "C:\\x", "", "2026-01-07\n", "2026-01-07A",
                                 "2026-01-07\\..", "\u0968\u0966\u0968\u096c-01-07"])
def test_ids_cannot_escape(tmp_path, bad):
    for fn in (delete, load, raw_dir, report_dir):
        with pytest.raises(ValueError):
            fn(tmp_path, bad)


def test_legacy_folder_is_listed_with_name_from_report(tmp_path):
    _legacy(tmp_path, "2026-01-05", title="Old &amp; One · Seminar report 2026-01-05")
    [s] = list_sessions(tmp_path)
    assert (s.id, s.seminar, s.utc_offset_min, s.state, s.legacy) == ("2026-01-05", "Old & One", 330, "done", True)
    assert s.started == "2026-01-05T13:30:00+00:00"
    assert load(tmp_path, s.id) == s
    assert not (tmp_path / "raw" / s.id / "session.json").exists()


def test_legacy_folder_without_report_or_records(tmp_path):
    (tmp_path / "raw" / "2026-01-05").mkdir(parents=True)
    [s] = list_sessions(tmp_path)
    assert s.seminar == "" and s.started.startswith("2026-01-0") and s.state == "done"


def test_legacy_start_is_the_earliest_first_record(tmp_path):
    _legacy(tmp_path, "2026-01-05")
    (tmp_path / "raw" / "2026-01-05" / "chat.jsonl").write_text(
        json.dumps({"ts": "2026-01-05T13:00:00+00:00"}) + "\n", encoding="utf-8")
    assert load(tmp_path, "2026-01-05").started == "2026-01-05T13:00:00+00:00"


def test_saving_a_legacy_session_writes_nothing(tmp_path):
    _legacy(tmp_path, "2026-01-05")
    save(tmp_path, load(tmp_path, "2026-01-05"))
    assert not (tmp_path / "raw" / "2026-01-05" / "session.json").exists()


def test_other_folders_are_not_listed(tmp_path):
    assert list_sessions(tmp_path) == []
    for name in ("old-backup", "2026-01-07-1900-half-made"):  # the second: create() has not saved yet
        (tmp_path / "raw" / name).mkdir(parents=True)
    (tmp_path / "raw" / "2026-01-06").write_text("a file")
    assert list_sessions(tmp_path) == []
    assert load(tmp_path, "2026-01-07-1900-half-made") is None


def test_list_is_newest_first(tmp_path):
    old = create(tmp_path, "B", datetime(2026, 1, 6, 9, 0, tzinfo=IST))
    _legacy(tmp_path, "2026-01-05")
    new = create(tmp_path, "A", NOW)
    assert [s.id for s in list_sessions(tmp_path)] == [new.id, old.id, "2026-01-05"]


@pytest.mark.parametrize("text", ["{ half", "[]", "{}", '{"seminar": "S", "utc_offset_min": 330, "started": "x"}'])
def test_corrupt_session_json_does_not_break_the_list(tmp_path, text):
    good = create(tmp_path, "Good", NOW)
    bad = tmp_path / "raw" / "2026-01-08-1000-bad"
    bad.mkdir()
    (bad / "session.json").write_text(text, encoding="utf-8")
    got = {s.id: s for s in list_sessions(tmp_path)}
    assert got[good.id].state == "recording"
    assert got["2026-01-08-1000-bad"].state == "failed"


def test_unknown_keys_are_ignored_and_the_folder_names_the_session(tmp_path):
    s = create(tmp_path, "S", NOW)
    p = raw_dir(tmp_path, s.id) / "session.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    d.update(id="..", later_field=1)
    p.write_text(json.dumps(d), encoding="utf-8")
    assert load(tmp_path, s.id) == s


def test_runner_alive_needs_matching_create_time():
    psutil = pytest.importorskip("psutil")
    mine = psutil.Process().create_time()
    s = Session(id="2026-01-07", seminar="", utc_offset_min=330, started=datetime.now(timezone.utc).isoformat(),
                runner_pid=os.getpid(), runner_created=mine)
    assert runner_alive(s)
    s.runner_created = mine - 100
    assert not runner_alive(s)
    s.runner_pid, s.runner_created = None, None
    assert not runner_alive(s)


def test_delete_removes_raw_and_reports(tmp_path):
    s = create(tmp_path, "S", NOW)
    report_dir(tmp_path, s.id).mkdir(parents=True)
    (report_dir(tmp_path, s.id) / "report.html").write_text("x")
    keep = create(tmp_path, "S", NOW)
    delete(tmp_path, s.id)
    assert not raw_dir(tmp_path, s.id).exists() and not report_dir(tmp_path, s.id).exists()
    assert raw_dir(tmp_path, keep.id).exists()
    delete(tmp_path, s.id)  # already gone: fine


def test_delete_refuses_a_running_session(tmp_path):
    psutil = pytest.importorskip("psutil")
    s = create(tmp_path, "S", NOW)
    s.runner_pid, s.runner_created = os.getpid(), psutil.Process().create_time()
    save(tmp_path, s)
    with pytest.raises(RuntimeError):
        delete(tmp_path, s.id)
    assert raw_dir(tmp_path, s.id).exists()


def test_settings_round_trip(tmp_path):
    root = tmp_path / "data"
    assert read_settings(root) == {}
    write_settings(root, {"name": "योग", "minutes": 5})
    assert read_settings(root) == {"name": "योग", "minutes": 5}
    (root / "settings.json").write_text("[1", encoding="utf-8")
    assert read_settings(root) == {}


def test_polling_a_session_while_it_is_saved_never_sees_it_broken(tmp_path):
    s = create(tmp_path, "S", NOW)
    stop, seen = threading.Event(), []

    def poll():
        while not stop.is_set():
            got = load(tmp_path, s.id)
            seen.append(got.state if got else None)

    reader = threading.Thread(target=poll)
    reader.start()
    try:
        for _ in range(300):
            save(tmp_path, s)
    finally:
        stop.set()
        reader.join()
    assert seen and set(seen) == {"recording"}


def test_reads_retry_while_the_file_is_being_replaced(tmp_path, monkeypatch):
    s = create(tmp_path, "S", NOW)
    write_settings(tmp_path, {"minutes": 5})
    real, fails = Path.read_text, []

    def flaky(self, *args, **kwargs):
        if fails:
            raise fails.pop()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", flaky)
    fails[:] = [PermissionError(), PermissionError()]
    assert load(tmp_path, s.id) == s
    fails[:] = [PermissionError(), PermissionError()]
    assert read_settings(tmp_path) == {"minutes": 5}


def test_damaged_session_of_a_live_runner_cannot_be_deleted(tmp_path):
    psutil = pytest.importorskip("psutil")
    s = create(tmp_path, "S", NOW)
    s.runner_pid, s.runner_created, s.started = os.getpid(), psutil.Process().create_time(), "garbled"
    save(tmp_path, s)
    assert load(tmp_path, s.id).state == "failed"
    with pytest.raises(RuntimeError):
        delete(tmp_path, s.id)
    assert raw_dir(tmp_path, s.id).exists()


def _lock(monkeypatch):
    """Every read now fails the way a file held by another program does."""
    def locked(self, *args, **kwargs):
        raise PermissionError(13, "locked")

    monkeypatch.setattr(ss, "_TRIES", 2)
    monkeypatch.setattr(Path, "read_text", locked)


def _age(folder, seconds):
    then = time.time() - seconds
    for p in folder.iterdir():
        os.utime(p, (then, then))


def test_delete_refuses_when_session_json_cannot_be_read(tmp_path, monkeypatch):
    s = create(tmp_path, "S", NOW)
    _age(raw_dir(tmp_path, s.id), 3600)
    _lock(monkeypatch)
    with pytest.raises(PermissionError):
        load(tmp_path, s.id)  # a caller must not get a blank session it might save back
    assert [(x.id, x.state) for x in list_sessions(tmp_path)] == [(s.id, "failed")]  # still listed
    with pytest.raises(RuntimeError):
        delete(tmp_path, s.id)
    assert (raw_dir(tmp_path, s.id) / "session.json").exists()


@pytest.mark.parametrize("text", ["{ half", "[]", "{}"])
def test_damaged_session_is_deletable_only_once_its_files_are_quiet(tmp_path, text):
    s = create(tmp_path, "S", NOW)
    folder = raw_dir(tmp_path, s.id)
    (folder / "session.json").write_text(text, encoding="utf-8")
    (folder / "panel.jsonl").write_text("{}\n", encoding="utf-8")
    _age(folder, 3600)
    os.utime(folder / "panel.jsonl")  # a recorder may still be writing
    with pytest.raises(RuntimeError):
        delete(tmp_path, s.id)
    assert folder.exists()
    _age(folder, 11 * 60)
    delete(tmp_path, s.id)
    assert not folder.exists()


def test_locked_settings_raise_instead_of_reading_as_empty(tmp_path, monkeypatch):
    write_settings(tmp_path, {"minutes": 5})
    _lock(monkeypatch)
    with pytest.raises(PermissionError):
        read_settings(tmp_path)


@pytest.mark.parametrize("a, b", [("\uff21\uff22 2", "\uff23\uff24 2"), ("Batch \u0967", "Batch \u0968"),
                                  ("Room \u2460", "Room \u2461")])
def test_dropped_letters_or_digits_keep_names_apart(a, b):
    assert seminar_slug(a) != seminar_slug(b)


@pytest.mark.parametrize("name, slug", [("Crème Brûlée 2", "cr-me-br-l-e-2"), ("Ångström", "ngstr-m"),
                                        ("Cafe\u0301", "cafe"), ("Q&A: part 1 \u2014 now!", "q-a-part-1-now")])
def test_accents_and_punctuation_alone_keep_todays_slug(name, slug):
    assert seminar_slug(name) == slug


def test_long_names_are_capped_and_stay_distinct(tmp_path):
    a, b = seminar_slug("a" * 200), seminar_slug("a" * 199 + "b")
    assert len(a) <= 60 and len(b) <= 60 and a != b
    assert seminar_slug("a" * 60) == "a" * 60
    assert "--" not in seminar_slug("a" * 50 + " " + "b" * 50)
    assert len(seminar_slug("योग " + "a" * 200)) <= 60
    assert raw_dir(tmp_path, create(tmp_path, "a" * 200, NOW).id).is_dir()


def test_create_removes_the_folder_if_the_first_save_fails(tmp_path, monkeypatch):
    def broken(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(ss.os, "replace", broken)
    with pytest.raises(OSError, match="disk full"):
        create(tmp_path, "S", NOW)
    assert list((tmp_path / "raw").iterdir()) == []


@pytest.mark.parametrize("sid,record", [("2026-01-07-1500-demo-seminar", True), ("2026-01-07", False)])
def test_a_partly_failed_delete_stays_listed_and_can_be_repeated(tmp_path, monkeypatch, sid, record):
    """The second case is an old date folder, which has no session.json."""
    monkeypatch.setattr(ss, "_TRIES", 2)
    folder = raw_dir(tmp_path, sid)
    (folder / "logs").mkdir(parents=True)
    for name in ("panel.jsonl", "tiles.jsonl", "logs/runner.log"):
        (folder / name).write_text("", encoding="utf-8")
    if record:
        ss.save(tmp_path, Session(id=sid, seminar="Demo Seminar", utc_offset_min=330,
                                  started="2026-01-07T09:30:00+00:00", state="done"))
    with (folder / "tiles.jsonl").open("rb"):                # as another program would
        with pytest.raises(PermissionError):
            delete(tmp_path, sid)
        assert [s.id for s in list_sessions(tmp_path)] == [sid]
        assert load(tmp_path, sid).seminar == ("Demo Seminar" if record else "")
    delete(tmp_path, sid)
    assert not folder.exists() and list_sessions(tmp_path) == []


def test_delete_waits_out_a_brief_lock(tmp_path):
    s = create(tmp_path, "Demo Seminar", datetime.now(timezone.utc))
    path = raw_dir(tmp_path, s.id) / "tiles.jsonl"
    path.write_text("", encoding="utf-8")
    held = path.open("rb")
    release = threading.Timer(0.2, held.close)
    release.start()
    try:
        delete(tmp_path, s.id)
    finally:
        release.join()
    assert not raw_dir(tmp_path, s.id).exists()


# values of the wrong type or shape, in a file that is otherwise whole
WRONG = [("seminar", 5), ("seminar", None), ("utc_offset_min", "330"), ("utc_offset_min", True),
         ("started", 5), ("started", "2026-01-07T19:00:00"), ("started", None), ("ended", 5), ("ended", "soon"),
         ("state", "paused"), ("state", ["done"]), ("runner_pid", "12"), ("runner_pid", -1),
         ("runner_created", "x"), ("until", 22), ("launched", 5), ("launched", "soon"),
         ("launched", "2026-01-07T19:00:00"), ("gave_up", ["record_raw"]), ("gave_up", {"record_raw": 5}),
         ("slept", 5), ("slept", [["2026-01-07T13:30:00+00:00"]]), ("slept", [[1, 2]])]


@pytest.mark.parametrize("field, value", WRONG)
def test_a_wrong_value_makes_a_session_damaged_and_leaves_its_file_alone(tmp_path, field, value):
    good = create(tmp_path, "Good", NOW)
    bad = create(tmp_path, "Bad", NOW)
    path = raw_dir(tmp_path, bad.id) / "session.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), field: value}), encoding="utf-8")
    before = path.read_bytes()
    got = {s.id: s for s in list_sessions(tmp_path)}
    assert got[good.id] == good
    assert got[bad.id] == load(tmp_path, bad.id) and got[bad.id].state == "failed"
    assert path.read_bytes() == before


def test_what_a_runner_writes_is_not_damaged(tmp_path):
    s = create(tmp_path, "S", NOW)
    at = "2026-01-07T13:30:00+00:00"
    s.state, s.ended, s.runner_pid, s.runner_created = "done", at, 1234, 1767792600.25
    s.until, s.launched, s.gave_up, s.slept = "22:00", at, {"record_chat": at}, [[at, at]]
    save(tmp_path, s)
    assert load(tmp_path, s.id) == s
