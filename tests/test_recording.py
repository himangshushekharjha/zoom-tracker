"""recording.py: the page starts, stops and watches the real session.py. Its children are stand-ins: no Zoom,
no network."""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import recording  # noqa: E402
import session  # noqa: E402
import session_store as store  # noqa: E402

NOW = datetime(2026, 1, 7, 15, 0, tzinfo=timezone.utc)
STOPPED = "Recording has stopped. Press Stop, then Start again."
STILL_TRYING = "Zoom is slow to read. Still trying."
HIDDEN = "Zoom's list is open but hides people. Clear its search box and open the 'Joined' section."
CLOSED = "Not recording: the Participants list can't be seen. Open it in Zoom and scroll it to the top."
UNREADABLE = "Not recording: Zoom can't be read. Check that Zoom is open and not minimised."
ROOMS_TIP = "Breakout rooms seem to be open. In Zoom, open Breakout Rooms and expand every room."

WAIT = """
import json, sys, time
from datetime import datetime, timezone
from pathlib import Path

def arg(name):
    return sys.argv[sys.argv.index(name) + 1]

def wait_for_stop():
    deadline = time.monotonic() + 60
    while not Path(arg("--stop-file")).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
"""
RECORD_RAW = """
with open(Path(arg("--session-dir")) / "panel.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "status": "ok", "items": ["Ann Demo"],
                        "expected": 1}) + "\\n")
wait_for_stop()
"""
RECORD_CHAT = """
wait_for_stop()
"""
# final_rc: its exit code; hold: the final report waits while this file exists
DASHBOARD = """
if "--final" not in sys.argv:
    wait_for_stop()
    raise SystemExit
data = Path(arg("--raw")).parent
with open(data / "finals.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
deadline = time.monotonic() + 60
while (data / "hold").exists() and time.monotonic() < deadline:
    time.sleep(0.05)
raise SystemExit(int((data / "final_rc").read_text()) if (data / "final_rc").exists() else 0)
"""


@pytest.fixture
def tools(tmp_path):
    """The real runner beside stand-in children."""
    folder = tmp_path / "tools"
    folder.mkdir()
    for name in ("session", "session_store", "timeutil"):
        shutil.copy(TOOLS / f"{name}.py", folder)
    for name, body in (("record_raw", RECORD_RAW), ("record_chat", RECORD_CHAT), ("live_dashboard", DASHBOARD)):
        (folder / f"{name}.py").write_text(WAIT + textwrap.dedent(body), encoding="utf-8")
    return folder


@pytest.fixture
def data(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    return root


@pytest.fixture
def recorders(tools, data):
    made = []

    def make(runner=None):
        made.append(recording.Recorder(data, runner=runner or tools / "session.py"))
        return made[-1]

    yield make
    (data / "hold").unlink(missing_ok=True)
    for s in store.list_sessions(data):  # only runners these tests started ("alive" ones borrow this process)
        if s.runner_pid != os.getpid() and store.runner_alive(s):
            try:
                psutil.Process(s.runner_pid).kill()
            except psutil.NoSuchProcess:
                pass
    for rec in made:
        for proc in rec._procs:
            proc.kill()
            proc.wait(timeout=10)


def wait_until(condition, seconds=30):
    end = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < end, "timed out"
        time.sleep(0.05)
    return found


def state(data, sid):
    return store.load(data, sid).state


def finals(data):
    path = data / "finals.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def make_session(data, *, age=timedelta(hours=1), state="recording", runner="dead", seminar="Demo Seminar"):
    """A session.json as a runner would have left it. "alive" borrows this test process."""
    s = store.create(data, seminar, datetime.now().astimezone() - age)
    s.state = state
    if runner:
        me = psutil.Process()
        s.runner_pid = me.pid
        s.runner_created = me.create_time() - (0 if runner == "alive" else 1000)
    store.save(data, s)
    return s


def jl(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def read_at(ago, status="ok", count=1, now=NOW):
    return {"ts": (now - timedelta(seconds=ago)).isoformat(), "status": status,
            "items": [f"Person {i}" for i in range(count)], "expected": count}


# ---- starting and stopping (real processes) ---------------------------------------------------------

def test_double_start_gives_one_recording(data, recorders):
    rec = recorders()
    got = []

    def start():
        try:
            got.append(rec.start("Demo Seminar", None))
        except recording.Busy as e:
            got.append(e)

    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(type(x).__name__ for x in got) == ["Busy", "Session"]
    assert len(store.list_sessions(data)) == 1


def test_stop_finishes_and_builds(data, recorders):
    rec = recorders()
    until = f"{datetime.now() + timedelta(hours=2):%H:%M}"
    s = rec.start("Demo Seminar", until)
    assert s.runner_pid and rec.active().id == s.id and rec.interrupted() == []
    assert s.utc_offset_min == datetime.now().astimezone().utcoffset() // timedelta(minutes=1)
    wait_until(lambda: rec.status(s.id, datetime.now(timezone.utc))["last_good"])
    status = rec.status(s.id, datetime.now(timezone.utc))
    assert set(status) == {"id", "seminar", "state", "elapsed_s", "here_now", "joined", "not_joined", "last_good",
                           "alert", "tip", "stops", "until",
                           "keep_open"}
    assert (status["id"], status["seminar"], status["state"], status["until"]) == (
        s.id, "Demo Seminar", "recording", until)
    assert status["here_now"] is None and status["joined"] is None and status["alert"] is None
    with pytest.raises(recording.Busy):
        rec.finish(s.id)                                   # it is still recording
    rec.stop(s.id)
    wait_until(lambda: state(data, s.id) == "done")
    argv = finals(data)[0]
    assert argv[argv.index("--session") + 1] == s.id and "--no-email" in argv
    assert rec.active() is None and rec.interrupted() == []
    assert rec.status(s.id, datetime.now(timezone.utc))["until"] == until


def test_new_recorder_finds_a_running_session(tools, data, recorders):
    """The server closes: its own process ends, the recording goes on, the next server finds it."""
    code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import recording; "
            "print(recording.Recorder(Path(sys.argv[2]), runner=Path(sys.argv[3])).start('Demo Seminar', None).id)")
    server = subprocess.run([sys.executable, "-c", code, str(TOOLS), str(data), str(tools / "session.py")],
                            capture_output=True, text=True, timeout=30)
    assert server.returncode == 0, server.stderr
    sid = server.stdout.strip()
    rec = recorders()
    time.sleep(1.0)
    assert rec.active().id == sid and rec.interrupted() == []
    with pytest.raises(recording.Busy):
        rec.start("Other Seminar", None)
    rec.stop(sid)
    wait_until(lambda: state(data, sid) == "done")


def test_the_meeting_is_to_be_kept_open_only_while_the_last_chat_can_still_be_read(data, recorders):
    """The chat's last reading starts after Stop: the page asks for Zoom to stay while the runner finishes."""
    rec = recorders()
    now = datetime.now(timezone.utc)
    s = make_session(data, state="finishing", runner="alive")

    def keep_open():
        return rec.status(s.id, now)["keep_open"]

    assert keep_open()
    panel = store.raw_dir(data, s.id) / "panel.jsonl"
    jl(panel, [read_at(5, now=now) | {"zoom": "minimised"}])
    assert keep_open()                                     # the meeting goes on
    with panel.open("a", encoding="utf-8") as f:           # the recorder only ever adds lines
        f.write(json.dumps(read_at(4, "no_window", now=now) | {"zoom": "ended"}) + "\n")
    assert not keep_open()
    panel.unlink()
    s.gave_up = {"record_chat": now.isoformat()}
    store.save(data, s)
    assert not keep_open()                                 # no chat reading is coming
    s.launched = (now - timedelta(minutes=5)).isoformat()  # carried on since: this run has its own chat recorder
    s.gave_up = {"record_chat": (now - timedelta(minutes=30)).isoformat()}
    store.save(data, s)
    assert keep_open()
    s.gave_up = {"record_chat": (now - timedelta(minutes=1)).isoformat()}
    store.save(data, s)
    assert not keep_open()
    s.gave_up, s.state = None, "recording"
    store.save(data, s)
    assert not keep_open()
    rec._building.add(s.id)                                # "Finish the report" reads nothing from Zoom
    assert not keep_open()


def test_killed_runner_is_interrupted_and_can_be_finished(data, recorders):
    rec = recorders()
    s = rec.start("Demo Seminar", None)
    wait_until(lambda: rec.status(s.id, datetime.now(timezone.utc))["last_good"])
    runner = psutil.Process(s.runner_pid)
    runner.kill()
    runner.wait(timeout=10)
    assert rec.active() is None and [x.id for x in rec.interrupted()] == [s.id]
    assert rec.status(s.id, datetime.now(timezone.utc))["alert"] == STOPPED   # at once, not after 120 s

    (data / "final_rc").write_text("1")
    rec.finish(s.id)
    wait_until(lambda: state(data, s.id) == "failed")
    (data / "final_rc").unlink()

    (data / "hold").touch()
    rec.finish(s.id)                                       # a failed one can be tried again
    building = rec.status(s.id, datetime.now(timezone.utc))
    assert (building["state"], building["alert"]) == ("finishing", None)
    assert rec.interrupted() == []
    with pytest.raises(recording.Busy):
        rec.finish(s.id)
    (data / "hold").unlink()
    wait_until(lambda: state(data, s.id) == "done" and rec.status(s.id, NOW)["state"] == "done")
    assert rec.interrupted() == [] and store.load(data, s.id).ended
    argv = finals(data)[-1]
    assert "--no-email" in argv and argv[argv.index("--seminar") + 1] == "Demo Seminar"


def test_an_interrupted_session_is_finished_without_being_marked_first(data, recorders):
    rec = recorders()
    s = make_session(data)
    jl(store.raw_dir(data, s.id) / "panel.jsonl", [read_at(30)])
    assert [x.id for x in rec.interrupted()] == [s.id]
    rec.finish(s.id)
    wait_until(lambda: state(data, s.id) == "done")
    assert rec.interrupted() == []
    assert store.load(data, s.id).ended == read_at(30)["ts"]


def test_finish_needs_a_seminar_name(data, recorders):
    (data / "raw" / "2026-01-07").mkdir(parents=True)     # an old recording with no name
    rec = recorders()
    with pytest.raises(ValueError):
        rec.finish("2026-01-07")
    with pytest.raises(ValueError):
        rec.finish("2026-01-07-1500-none")
    rec.finish("2026-01-07", "Demo Seminar")
    wait_until(lambda: finals(data))
    assert finals(data)[0][-1] == "Demo Seminar"


@pytest.mark.parametrize("body,said", [("print('no Zoom here')\nraise SystemExit(1)", "no Zoom here"),
                                       ("raise SystemExit(0)", "did not start")])
def test_runner_that_dies_at_once_is_reported(tmp_path, data, recorders, body, said):
    (tmp_path / "runner.py").write_text(body, encoding="utf-8")
    rec = recorders(tmp_path / "runner.py")
    with pytest.raises(RuntimeError, match=said):
        rec.start("Demo Seminar", None)
    assert [s.state for s in store.list_sessions(data)] == ["failed"]
    assert rec.active() is None and rec.interrupted() == []


def test_a_runner_that_hangs_is_ended_and_marked_failed(tmp_path, data, recorders, monkeypatch):
    (tmp_path / "runner.py").write_text(
        "import os, time\nfrom pathlib import Path\nPath('pid').write_text(str(os.getpid()))\ntime.sleep(60)\n",
        encoding="utf-8")
    monkeypatch.setattr(recording, "START_TIMEOUT", 2.0)
    with pytest.raises(RuntimeError):
        recorders(tmp_path / "runner.py").start("Demo Seminar", None)
    pid = int((data / "pid").read_text())                  # it ran in the data folder
    wait_until(lambda: not psutil.pid_exists(pid), 10)     # it can't start recording later
    assert [s.state for s in store.list_sessions(data)] == ["failed"]


@pytest.mark.parametrize("seminar,until", [(" ", None), ("Demo Seminar", "25:00"), ("Demo Seminar", "soon")])
def test_bad_start_makes_no_session(data, recorders, seminar, until):
    with pytest.raises(ValueError):
        recorders().start(seminar, until)
    assert store.list_sessions(data) == []


@pytest.mark.parametrize("state,runner,age", [("done", "alive", timedelta(hours=1)),       # holding a share link
                                              ("recording", None, timedelta(seconds=5))])  # starting
def test_start_is_busy_while_another_runner_is_alive(data, recorders, state, runner, age):
    make_session(data, state=state, runner=runner, age=age)
    with pytest.raises(recording.Busy):
        recorders().start("Other Seminar", None)
    assert len(store.list_sessions(data)) == 1


def test_a_session_that_is_starting_is_active_not_interrupted(data, recorders):
    s = make_session(data, runner=None, age=timedelta(seconds=5))
    rec = recorders()
    assert rec.active().id == s.id and rec.interrupted() == []
    assert rec.status(s.id, datetime.now(timezone.utc))["alert"] is None


def test_status_says_starting_until_the_runner_shows_its_pid(data, recorders):
    s = make_session(data, runner=None, age=timedelta(seconds=5))
    rec = recorders()
    assert rec.status(s.id, datetime.now(timezone.utc))["state"] == "starting"
    assert state(data, s.id) == "recording"  # only what is reported changes
    other = make_session(data, runner="alive")
    assert rec.status(other.id, datetime.now(timezone.utc))["state"] == "recording"


def test_an_unreadable_session_is_not_taken_as_idle(data, recorders, monkeypatch):
    s = make_session(data, runner="alive")
    real = Path.read_text

    def locked(self, *a, **kw):
        if self.name == "session.json" and self.parent.name == s.id:
            raise PermissionError("locked")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", locked)
    rec = recorders()
    for call in (rec.active, rec.interrupted):
        with pytest.raises(OSError):
            call()
    with pytest.raises(recording.Busy):
        rec.start("Other Seminar", None)


# ---- what the page shows ------------------------------------------------------------------------------

@pytest.mark.parametrize("age,alert", [(119, False), (121, True)])
def test_alert_after_two_minutes(tmp_path, age, alert):
    jl(tmp_path / "panel.jsonl", [read_at(age), read_at(2, "no_list"), read_at(1, "no_list")])
    got = recording.health(tmp_path, NOW - timedelta(hours=1), NOW)
    assert got["last_good"] == read_at(age)["ts"]
    assert got["alert"] == (CLOSED if alert else None)


@pytest.mark.parametrize("records,alert", [
    ([read_at(300), read_at(9, "panel_collapsed"), read_at(5, "panel_collapsed")], HIDDEN),
    ([read_at(300), read_at(9, "error"), read_at(5, "error")], UNREADABLE),
    ([read_at(300), read_at(9, "something new"), read_at(5, "something new")], UNREADABLE),
])
def test_alert_says_what_is_wrong(tmp_path, records, alert):
    jl(tmp_path / "panel.jsonl", records)
    assert recording.health(tmp_path, NOW - timedelta(hours=1), NOW)["alert"] == alert


def test_the_two_minutes_count_from_the_start_too(tmp_path):
    assert recording.health(tmp_path, NOW - timedelta(seconds=119), NOW)["tip"] is None
    assert recording.health(tmp_path, NOW - timedelta(seconds=121), NOW)["tip"] == STILL_TRYING


def test_truncated_last_line_is_ignored(tmp_path):
    path = tmp_path / "panel.jsonl"
    jl(path, [read_at(20)])
    whole = json.dumps(read_at(10)) + "\n"
    with path.open("a", encoding="utf-8") as f:
        f.write("not json\n[1]\n" + whole[:30])
    started = NOW - timedelta(hours=1)
    assert recording.health(tmp_path, started, NOW)["last_good"] == read_at(20)["ts"]
    with path.open("a", encoding="utf-8") as f:
        f.write(whole[30:])                                  # the rest of the line arrives
    assert recording.health(tmp_path, started, NOW)["last_good"] == read_at(10)["ts"]
    jl(path, [read_at(40)])                                  # a file that got shorter is read again
    assert recording.health(tmp_path, started, NOW)["last_good"] == read_at(40)["ts"]


@pytest.mark.parametrize("latest,rooms,tip", [
    (19, None, ROOMS_TIP),
    (19, [{"ts": read_at(121)["ts"], "status": "ok"}], ROOMS_TIP),
    (19, [{"ts": read_at(5)["ts"], "status": "window_closed"}], ROOMS_TIP),
    (19, [{"ts": read_at(5)["ts"], "status": "ok"}], None),
    (20, None, None),                                        # half is not under half
])
def test_breakout_tip(tmp_path, latest, rooms, tip):
    jl(tmp_path / "panel.jsonl", [read_at(60, count=40), read_at(5, count=latest)])
    if rooms is not None:
        jl(tmp_path / "rooms.jsonl", rooms)
    assert recording.health(tmp_path, NOW - timedelta(hours=1), NOW)["tip"] == tip


@pytest.mark.parametrize("listed,joined,not_joined", [
    ({"joined": 1, "total": 3}, 1, 2),
    (None, 3, None),                                         # no class list: the Zoom names that joined
    ("absent", 3, None),                                     # an older live.json
    ({"joined": 1}, 3, None),
])
def test_counts_come_from_live_json(data, recorders, listed, joined, not_joined):
    s = make_session(data, runner="alive")
    rec = recorders()

    def counts():
        got = rec.status(s.id, datetime.now(timezone.utc))
        return got["here_now"], got["joined"], got["not_joined"]

    assert counts() == (None, None, None)
    live = {"here_now": 3, "zoom_people": [{"name": n, "joined": j, "kind": "participant"}
                                           for n, j in (("Asha", True), ("Ben", True), ("Cy", True), ("Di", False))]}
    if listed != "absent":
        live["listed"] = listed
    (store.raw_dir(data, s.id) / "live.json").write_text(json.dumps(live), encoding="utf-8")
    assert counts() == (3, joined, not_joined)


# ---- Stop, and sessions started from the command line -------------------------------------------------

@pytest.fixture
def command_line(tools, data, recorders):
    """Start session.py as a person would: its STOP file is <data>/STOP."""
    started = []

    def start(seminar="Terminal Seminar", script="session.py"):
        with open(data / "terminal.log", "a") as log:
            proc = subprocess.Popen([sys.executable, str(tools / script), "--data", str(data), "--seminar",
                                     seminar, "--no-share", "--no-email"], stdout=log, stderr=subprocess.STDOUT)
        started.append(proc)

        def claimed():
            return next((s for s in store.list_sessions(data) if s.seminar == seminar and s.runner_pid), None)

        return wait_until(claimed)

    yield start
    for proc in started:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


def still_recording(rec, data, sid):
    time.sleep(2.5)                                          # the runner looks for STOP every second
    return state(data, sid) == "recording" and rec.active().id == sid


def test_stop_ends_a_command_line_session(data, recorders, command_line):
    rec = recorders()
    s = command_line()
    assert rec.active().id == s.id
    rec.stop(s.id)
    wait_until(lambda: state(data, s.id) == "done")


def test_the_stop_script_stops_a_page_session(data, recorders):
    s = recorders().start("Demo Seminar", None)
    (data / "STOP").write_text("stop requested")             # what tools\\stop_session.ps1 does
    wait_until(lambda: state(data, s.id) == "done")


@pytest.mark.parametrize("later", ["page", "command line"])
def test_a_left_over_stop_does_not_stop_the_next_session(data, recorders, command_line, later):
    rec = recorders()
    (data / "STOP").write_text("left over")
    s = rec.start("Next Seminar", None) if later == "page" else command_line()
    assert still_recording(rec, data, s.id)


def test_stop_on_an_old_session_leaves_the_running_one_alone(data, recorders, command_line):
    rec = recorders()
    old = [make_session(data, state=x) for x in ("done", "failed", "finishing", "recording")]  # their runners are gone
    s = command_line()
    for o in old:
        rec.stop(o.id)
    assert not (data / "STOP").exists()
    assert still_recording(rec, data, s.id)


# The real runner, held for a while where a session exists but has no runner_pid yet.
SLOW = """
import sys, time
import session

create = session.store.create

def slow_create(*args):
    made = create(*args)
    time.sleep(2)
    return made

session.store.create = slow_create
session.end_children_with_this_process()
if "--session-id" in sys.argv:
    time.sleep(2)
raise SystemExit(session.main())
"""


@pytest.mark.parametrize("by", ["page", "command line"])
def test_stop_while_a_session_is_starting_is_not_lost(tools, data, recorders, command_line, by):
    (tools / "slow.py").write_text(SLOW, encoding="utf-8")
    rec = recorders(tools / "slow.py" if by == "page" else None)
    starting = threading.Thread(target=(lambda: rec.start("Demo Seminar", None)) if by == "page"
                                else (lambda: command_line("Demo Seminar", "slow.py")))
    starting.start()
    s = wait_until(rec.active)
    assert s.runner_pid is None
    rec.stop(s.id)
    starting.join(timeout=30)
    wait_until(lambda: state(data, s.id) == "done", 15)


def test_stop_says_so_when_a_start_gets_nowhere(data, recorders, monkeypatch):
    s = make_session(data, runner=None, age=timedelta(seconds=1))
    monkeypatch.setattr(recording, "START_TIMEOUT", 0.2)
    with pytest.raises(RuntimeError, match="still starting"):
        recorders().stop(s.id)


def test_stop_is_written_when_the_session_cannot_be_read(data, recorders, monkeypatch):
    s = make_session(data, runner="alive")
    real = Path.read_text

    def locked(self, *a, **kw):
        if self.name == "session.json":
            raise PermissionError("locked")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", locked)
    recorders().stop(s.id)
    assert (data / "STOP").exists()


def test_the_pages_stop_time_reaches_the_runner(tmp_path, data, recorders):
    (tmp_path / "runner.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\nraise SystemExit(1)\n",
                                        encoding="utf-8")
    with pytest.raises(RuntimeError) as failed:              # the error is the runner's last line
        recorders(tmp_path / "runner.py").start("Demo Seminar", "23:45")
    argv = json.loads(str(failed.value))
    assert argv[argv.index("--until") + 1] == "23:45"


@pytest.mark.parametrize("state_,in_report,here", [("done", True, 7), ("done", False, 3), ("failed", True, 3)])
def test_a_finished_session_shows_the_reports_counts(data, recorders, state_, in_report, here):
    s = make_session(data, state=state_)
    live = {"here_now": 3, "zoom_people": [], "listed": {"joined": 1, "total": 2}}
    (store.raw_dir(data, s.id) / "live.json").write_text(json.dumps(live), encoding="utf-8")
    if in_report:
        store.report_dir(data, s.id).mkdir(parents=True)
        (store.report_dir(data, s.id) / "live.json").write_text(json.dumps(dict(live, here_now=7)), encoding="utf-8")
    assert recorders().status(s.id, datetime.now(timezone.utc))["here_now"] == here


# ---- carrying on a recording that was cut off ----------------------------------------------------------

def cut_off(data, *, age=timedelta(hours=1), until="09:00", **kwargs):
    """A recording whose runner died, with one reading from before."""
    s = make_session(data, age=age, **kwargs)
    s.until = until
    store.save(data, s)
    jl(store.raw_dir(data, s.id) / "panel.jsonl", [read_at(600, now=datetime.now(timezone.utc))])
    return s


def readings(data, sid):
    return (store.raw_dir(data, sid) / "panel.jsonl").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("hours_ahead", [None, 2])
def test_start_carries_on_a_recording_that_was_cut_off(data, recorders, hours_ahead):
    old = cut_off(data)
    until = f"{datetime.now() + timedelta(hours=hours_ahead):%H:%M}" if hours_ahead else None
    rec = recorders()
    s = rec.start("demo  seminar" if hours_ahead else "Demo Seminar", until)
    assert (s.id, s.started, s.until) == (old.id, old.started, until)  # the new stop time, or none
    assert s.runner_pid not in (None, old.runner_pid) and s.state == "recording"
    assert [x.id for x in store.list_sessions(data)] == [old.id] and rec.interrupted() == []
    wait_until(lambda: len(readings(data, s.id)) == 2)                 # before and after, in one folder
    status = rec.status(s.id, datetime.now(timezone.utc))
    assert status["state"] == "recording" and status["alert"] is None and status["elapsed_s"] >= 3600
    rec.stop(s.id)
    wait_until(lambda: state(data, s.id) == "done")


@pytest.mark.parametrize("seminar, kwargs", [
    ("Other Seminar", {}),
    ("Demo Seminar", {"state": "done"}),
    ("Demo Seminar", {"age": timedelta(hours=13)}),
])
def test_start_makes_a_new_session_when_there_is_nothing_to_carry_on(data, recorders, seminar, kwargs):
    old = cut_off(data, **kwargs)
    s = recorders().start(seminar, None)
    assert s.id != old.id and len(store.list_sessions(data)) == 2 and len(readings(data, old.id)) == 1


def test_start_does_not_carry_on_a_session_whose_report_is_being_built(data, recorders):
    old = cut_off(data)
    (data / "hold").touch()
    rec = recorders()
    rec.finish(old.id)
    assert rec.start("Demo Seminar", None).id != old.id


def test_carrying_on_without_a_stop_time_records_12_more_hours(data, recorders):
    """A morning recording carried on in the evening must not end 12 hours after the morning."""
    old = cut_off(data, age=timedelta(hours=9, minutes=30))
    log = store.raw_dir(data, old.id) / "logs" / "runner.log"
    tz = timezone(timedelta(minutes=old.utc_offset_min))
    before = datetime.now(tz)
    recorders().start("Demo Seminar", None)
    said = wait_until(lambda: log.exists() and re.search(r"running until (\d\d:\d\d)", log.read_text("utf-8")))
    assert said[1] in {f"{t + timedelta(hours=12):%H:%M}" for t in (before, datetime.now(tz))}


@pytest.mark.parametrize("act", ["stop", "finish"])
def test_a_carried_on_session_is_starting_until_the_new_runner_shows_its_pid(tools, data, recorders, act):
    (tools / "slow.py").write_text(SLOW, encoding="utf-8")
    old = cut_off(data)
    rec = recorders(tools / "slow.py")
    starting = threading.Thread(target=lambda: rec.start("Demo Seminar", None))
    starting.start()
    s = wait_until(lambda: (found := store.load(data, old.id)).runner_pid is None and found)
    assert rec.active().id == old.id and rec.interrupted() == []
    status = rec.status(old.id, datetime.now(timezone.utc))
    assert status["state"] == "starting" and status["alert"] is None
    if act == "finish":
        with pytest.raises(recording.Busy):
            rec.finish(old.id)
        rec.stop(s.id)
    else:
        assert starting.is_alive() and store.load(data, old.id).runner_pid is None
        rec.stop(s.id)                                                 # pressed during the start: it waits
    starting.join(timeout=30)
    wait_until(lambda: state(data, old.id) == "done", 15)
    assert len(store.list_sessions(data)) == 1


@pytest.mark.parametrize("script, said", [
    ("print('no Zoom here')\nraise SystemExit(1)", "no Zoom here"),
    ("raise SystemExit(1)", "the recorder did not start"),       # not a line left in the log from before
    ("import sys\nprint('already recording X')\nsys.exit(3)", "already recording X"),
])
def test_a_failed_carry_on_leaves_the_recording_as_it_was(tools, data, recorders, tmp_path, script, said):
    old = cut_off(data, until="09:00")
    logs = store.raw_dir(data, old.id) / "logs"
    logs.mkdir()
    (logs / "runner.log").write_text("running until 09:00\n", encoding="utf-8")
    (tmp_path / "broken.py").write_text(script, encoding="utf-8")
    rec = recorders(tmp_path / "broken.py")
    with pytest.raises(RuntimeError, match=said):
        rec.start("Demo Seminar", "21:30")
    s = store.load(data, old.id)
    assert (s.state, s.until, s.runner_pid) == ("recording", "09:00", old.runner_pid)
    assert [x.id for x in rec.interrupted()] == [old.id] and rec.active() is None
    assert len(readings(data, old.id)) == 1
    rec.runner = tools / "session.py"
    rec.finish(old.id)                                                 # "Finish the report" still works
    wait_until(lambda: state(data, old.id) == "done")


def test_a_slow_pc_gets_a_minute_to_start_and_counts_as_starting_all_along():
    assert recording.START_TIMEOUT == 60
    assert session.STARTING_FOR > timedelta(seconds=recording.START_TIMEOUT)


# ---- Start again within an hour of the end ------------------------------------------------------------

def ended_session(data, ago):
    s = make_session(data, state="done")
    s.ended = (datetime.now(timezone.utc) - ago).isoformat(timespec="seconds")
    s.gave_up = {"record_chat": s.ended}
    store.save(data, s)
    jl(store.raw_dir(data, s.id) / "panel.jsonl", [read_at(600, now=datetime.now(timezone.utc))])
    return s


def test_start_carries_on_a_session_that_has_just_ended(data, recorders):
    old = ended_session(data, timedelta(minutes=10))
    rec = recorders()
    s = rec.start("Demo Seminar", None)
    assert (s.id, s.started, s.ended, s.gave_up) == (old.id, old.started, None, old.gave_up)
    wait_until(lambda: len(readings(data, s.id)) == 2)
    rec.stop(s.id)
    wait_until(lambda: state(data, s.id) == "done")
    assert len(finals(data)) == 1 and len(store.list_sessions(data)) == 1


def test_a_session_whose_report_is_being_built_is_marked_and_not_carried_on(data, recorders):
    """The mark is in session.json, so the command line sees it too."""
    old = ended_session(data, timedelta(minutes=10))
    (data / "hold").touch()
    rec = recorders()
    rec.finish(old.id)
    assert state(data, old.id) == "finishing"
    assert session.resumable(store.list_sessions(data), "Demo Seminar", datetime.now(timezone.utc)) is None
    assert rec.start("Demo Seminar", None).id != old.id


def test_a_session_deleted_meanwhile_gives_a_new_one(data, recorders, monkeypatch):
    old = ended_session(data, timedelta(minutes=10))
    listed = session.readable_sessions(data)
    store.delete(data, old.id)
    monkeypatch.setattr(recording.session, "readable_sessions", lambda root: listed)
    s = recorders().start("Demo Seminar", None)
    assert store.load(data, s.id).state == "recording" and s.started != old.started


def test_rebuilding_while_the_runner_still_shares_its_link_ends_as_done(data, recorders):
    s = make_session(data, state="done", runner="alive")
    rec = recorders()
    rec.finish(s.id)
    wait_until(lambda: not rec.building())
    assert state(data, s.id) == "done"
