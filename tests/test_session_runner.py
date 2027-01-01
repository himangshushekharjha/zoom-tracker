"""session.py runs one session folder per run. The children here are stand-ins: no Zoom, no network."""
import json
import shutil
import signal
import subprocess
import sys
import threading
import textwrap
import time
from argparse import Namespace
from datetime import datetime, timedelta
from pathlib import Path

import psutil
import pytest

from tests.test_tools_stop import load

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import session_store as store  # noqa: E402
from timeutil import IST  # noqa: E402

# Stand-ins note what session.json said while they ran, then wait like the real children do.
COMMON = """
import json, os, sys, time
from pathlib import Path

def arg(name):
    return sys.argv[sys.argv.index(name) + 1]

def note(folder, who):
    state = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    (folder / f"seen_{who}.json").write_text(json.dumps(
        {"session": state, "argv": sys.argv[1:], "cwd": os.getcwd()}), encoding="utf-8")

def wait_for_stop():
    deadline = time.monotonic() + 30
    while not Path(arg("--stop-file")).exists() and time.monotonic() < deadline:
        time.sleep(0.1)
"""
RECORD_RAW = """
folder = Path(arg("--session-dir"))
note(folder, "raw")
with open(folder / "panel.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"ts": "2026-01-07T10:00:00+00:00", "seminar": folder.name}) + "\\n")
print("\\u0924 recording", flush=True)
Path(arg("--stop-file")).write_text("done")
"""
RECORD_CHAT = """
wait_for_stop()
"""
DASHBOARD = """
folder = Path(arg("--raw")) / arg("--session")
if "--final" in sys.argv:
    note(folder, "final")
    raise SystemExit(int((Path(arg("--raw")).parent / "final_rc").read_text()) if
                     (Path(arg("--raw")).parent / "final_rc").exists() else 0)
wait_for_stop()
"""


@pytest.fixture
def runner(tmp_path, monkeypatch):
    s = load("session")
    stand_ins = tmp_path / "stand_ins"
    stand_ins.mkdir()
    for name, body in (("record_raw", RECORD_RAW), ("record_chat", RECORD_CHAT), ("live_dashboard", DASHBOARD)):
        (stand_ins / f"{name}.py").write_text(textwrap.dedent(COMMON) + textwrap.dedent(body), encoding="utf-8")
    monkeypatch.setattr(s, "TOOLS", stand_ins)
    monkeypatch.chdir(tmp_path)
    previous = signal.getsignal(signal.SIGINT)
    yield s
    signal.signal(signal.SIGINT, previous)


def run(s, data, *extra):
    return s.main(["--data", str(data), "--no-share", "--no-email", *extra])


def seen(data, sid, who):
    return json.loads((store.raw_dir(data, sid) / f"seen_{who}.json").read_text(encoding="utf-8"))


def only_session(data):
    sessions = store.list_sessions(data)
    assert len(sessions) == 1
    return sessions[0]


def make(data, seminar, *, age=timedelta(hours=1), state="recording", runner_state="dead"):
    """A session.json as an earlier run would have left it."""
    s = store.create(data, seminar, datetime.now(IST) - age)
    s.state = state
    if runner_state:
        me = psutil.Process()
        s.runner_pid = me.pid
        s.runner_created = me.create_time() - (0 if runner_state == "alive" else 1000)
    store.save(data, s)
    return s


def exited(data):
    """The runner ran inside pytest, which is still alive: make its sessions look like the process ended."""
    for s in store.list_sessions(data):
        s.runner_created -= 1000
        store.save(data, s)


def test_two_seminars_same_day_do_not_mix(runner, tmp_path):
    data = tmp_path / "data"
    assert run(runner, data, "--seminar", "Demo One") == 0
    exited(data)
    assert run(runner, data, "--seminar", "Demo Two") == 0
    folders = sorted(p.name for p in (data / "raw").iterdir())
    assert len(folders) == 2
    for folder in folders:
        lines = (data / "raw" / folder / "panel.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["seminar"] for line in lines] == [folder]


def test_states_go_recording_finishing_done(runner, tmp_path):
    data = tmp_path / "data"
    assert run(runner, Path("data"), "--seminar", "Demo Seminar") == 0  # a relative --data
    s = only_session(data)
    during, final = seen(data, s.id, "raw"), seen(data, s.id, "final")
    assert (during["session"]["state"], during["session"]["ended"]) == ("recording", None)
    assert during["session"]["runner_pid"] and during["session"]["runner_created"]
    assert final["session"]["state"] == "finishing" and final["session"]["ended"]
    assert (s.state, s.seminar, s.utc_offset_min) == ("done", "Demo Seminar", 330)
    assert Path(during["cwd"]) == data.resolve()
    argv = during["argv"]
    assert argv[argv.index("--stop-file") + 1] == str(data.resolve() / "STOP")
    assert Path(argv[argv.index("--session-dir") + 1]) == store.raw_dir(data.resolve(), s.id)
    assert "recording" in (store.raw_dir(data, s.id) / "logs" / "record_raw.log").read_text(encoding="utf-8")
    assert not (data / "STOP").exists()


def test_failed_final_report_sets_failed(runner, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "final_rc").write_text("1")
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    assert only_session(data).state == "failed"


def test_session_id_needs_no_seminar_and_reuses_the_folder(runner, tmp_path):
    data = tmp_path / "data"
    s = make(data, "Demo Seminar", runner_state=None, age=timedelta(0))  # as the page will create it
    assert run(runner, data, "--session-id", s.id) == 0
    done = only_session(data)
    assert (done.id, done.state) == (s.id, "done")
    argv = seen(data, s.id, "final")["argv"]
    assert argv[argv.index("--seminar") + 1] == "Demo Seminar"
    assert argv[argv.index("--since") + 1] == datetime.fromisoformat(s.started).astimezone(IST).isoformat()


@pytest.mark.parametrize("sid", ["2026-01-07-1000-nothing", "../x", "2026-01-07"])
def test_unknown_or_old_session_id_is_refused(runner, tmp_path, capsys, sid):
    data = tmp_path / "data"
    (data / "raw" / "2026-01-07").mkdir(parents=True)  # an old date folder has no session.json to update
    assert run(runner, data, "--session-id", sid) == 2
    assert sid in capsys.readouterr().err


def test_seminar_or_session_id_is_required(runner, tmp_path):
    with pytest.raises(SystemExit):
        run(runner, tmp_path / "data")


def test_default_until_is_twelve_hours_after_the_start(runner, tmp_path):
    data = tmp_path / "data"
    before = datetime.now(IST)
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    argv = seen(data, only_session(data).id, "raw")["argv"]
    until = datetime.fromisoformat(argv[argv.index("--until") + 1])
    assert timedelta(hours=12) - timedelta(seconds=2) <= until - before <= timedelta(hours=12, seconds=30)


def test_run_times():
    s = load("session")
    now = datetime(2026, 1, 7, 23, 0, tzinfo=IST)
    since, until = s.run_times(None, "00:30", "2026-01-07T17:30:00+00:00", now)
    assert until == datetime(2026, 1, 8, 0, 30, tzinfo=IST)            # past midnight
    assert since.isoformat() == "2026-01-07T23:00:00+05:30"            # the start, in the session's zone
    since, until = s.run_times("22:45", None, "2026-01-07T17:30:00+00:00", now)
    assert since == datetime(2026, 1, 7, 22, 45, tzinfo=IST)
    since, until = s.run_times(None, None, "2026-01-07T14:30:00+00:00", now)  # started 20:00, 3 hours ago
    assert since == datetime(2026, 1, 7, 20, 0, tzinfo=IST)            # the report starts at the first start
    assert until == datetime(2026, 1, 8, 11, 0, tzinfo=IST)            # 12 hours of this run, from now
    after = datetime(2026, 1, 8, 0, 10, tzinfo=IST)                    # resumed just after midnight
    since, _ = s.run_times("23:50", None, "2026-01-07T18:35:00+00:00", after)  # started 00:05
    assert since == datetime(2026, 1, 7, 23, 50, tzinfo=IST)


def test_resume_only_when_runner_is_dead_same_seminar_and_recent(tmp_path):
    session = load("session")
    now = datetime.now(IST)

    def pick(data, seminar="Demo Seminar"):
        found = session.resumable(store.list_sessions(data), seminar, now)
        return found.id if found else None

    a = tmp_path / "a"
    s = make(a, "Demo Seminar")
    assert pick(a) == s.id and pick(a, "demo seminar") == s.id and pick(a, "Other Seminar") is None
    for name, kwargs in (("b", {"runner_state": "alive"}), ("c", {"age": timedelta(hours=12, minutes=1)}),
                         ("d", {"state": "done"}), ("e", {"state": "finishing"})):
        make(tmp_path / name, "Demo Seminar", **kwargs)
        assert pick(tmp_path / name) is None, name
    make(tmp_path / "f", "Demo Seminar", age=timedelta(hours=2))        # an older cut-off run...
    make(tmp_path / "f", "Demo Seminar", state="done")                  # ...behind a finished one
    assert pick(tmp_path / "f") is None


def test_a_cut_off_session_is_continued(runner, tmp_path):
    data = tmp_path / "data"
    s = make(data, "Demo Seminar")
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    done = only_session(data)
    assert (done.id, done.state, done.started) == (s.id, "done", s.started)


@pytest.mark.parametrize("state,runner_state,age", [
    ("recording", "alive", timedelta(hours=1)),
    ("finishing", "alive", timedelta(hours=1)),
    ("done", "alive", timedelta(hours=1)),            # still holding its share link
    ("recording", None, timedelta(seconds=5)),        # starting: no pid yet
])
def test_refuses_while_another_runner_is_alive(runner, tmp_path, capsys, state, runner_state, age):
    data = tmp_path / "data"
    make(data, "Other Seminar", state=state, runner_state=runner_state, age=age)
    (data / "STOP").write_text("meant for the other run")
    assert run(runner, data, "--seminar", "Demo Seminar") == 3
    assert "already recording Other Seminar" in capsys.readouterr().err
    assert len(list((data / "raw").iterdir())) == 1 and (data / "STOP").exists()


def test_refuses_to_start_a_session_that_is_already_running(runner, tmp_path):
    data = tmp_path / "data"
    s = make(data, "Demo Seminar", runner_state="alive")
    assert run(runner, data, "--session-id", s.id) == 3


def test_a_start_that_never_got_a_pid_does_not_block(runner, tmp_path):
    data = tmp_path / "data"
    old = make(data, "Demo Seminar", runner_state=None, age=timedelta(seconds=91))
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    assert only_session(data).id == old.id             # over 90 s: cut off, so it is continued


def test_locked_session_file_is_not_taken_as_idle(runner, tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    s = make(data, "Other Seminar", runner_state="alive")
    real = Path.read_text

    def locked(self, *a, **kw):
        if self.name == "session.json" and self.parent.name == s.id:
            raise PermissionError("locked")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", locked)
    assert run(runner, data, "--seminar", "Demo Seminar") == 3
    assert s.id in capsys.readouterr().err
    assert len(list((data / "raw").iterdir())) == 1


def test_pc_is_kept_awake_while_running(runner, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(runner, "set_execution_state", lambda flags: calls.append(flags) or 1)
    assert run(runner, tmp_path / "data", "--seminar", "Demo Seminar") == 0
    assert calls == [0x80000003, 0x80000000]


def test_keep_awake_failure_is_logged_not_fatal(runner, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(runner, "set_execution_state", lambda flags: 0)
    assert run(runner, tmp_path / "data", "--seminar", "Demo Seminar") == 0
    assert "could not keep the PC awake" in capsys.readouterr().out
    assert only_session(tmp_path / "data").state == "done"


def test_a_stale_stop_is_gone_before_the_runner_shows_its_pid(runner, tmp_path, monkeypatch):
    """Whoever sees the pid may press Stop at once: that STOP file must not be removed as stale."""
    data = tmp_path / "data"
    data.mkdir()
    (data / "STOP").write_text("left over")
    stop_when_claimed, real = [], runner.store.save

    def save(root, s):
        if s.runner_pid and not stop_when_claimed:
            stop_when_claimed.append((data / "STOP").exists())
        real(root, s)

    monkeypatch.setattr(runner.store, "save", save)
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    assert stop_when_claimed == [False]


def test_children_have_no_console_window():
    import subprocess
    s = load("session")
    assert s.CHILD_FLAGS == s.NEW_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_child_commands_use_session_dir_and_iso_until():
    s = load("session")
    args = Namespace(seminar="Demo Seminar", session_id="2026-01-07-2300-demo-seminar", raw="data/raw",
                     since="2026-01-07T23:00:00+05:30", until="2026-01-08T00:30:00+05:30", stop_file="x",
                     python="py", loop=60.0, config="config.toml")
    by = dict(s.child_commands(args))
    for name in ("record_raw", "record_chat"):
        cmd = by[name]
        assert Path(cmd[cmd.index("--session-dir") + 1]) == Path("data/raw/2026-01-07-2300-demo-seminar")
    live = by["live_dashboard"]
    assert live[live.index("--session") + 1] == args.session_id
    for cmd in by.values():
        assert datetime.fromisoformat(cmd[cmd.index("--until") + 1]).utcoffset() is not None
    final = s.final_command(args)
    assert final[final.index("--session") + 1] == args.session_id
    assert final[final.index("--since") + 1] == args.since


# ---- live_dashboard.py: which folder it opens ---------------------------------------------------

ld = load("live_dashboard")
ITEMS = ["Ann Demo, Video off, Audio muted", "Bob Demo, Video on, Audio muted"]


def record(data, sid, ts="2026-01-07T10:00:00+00:00"):
    (store.raw_dir(data, sid) / "panel.jsonl").write_text(
        json.dumps({"ts": ts, "status": "ok", "items": ITEMS, "expected": 2}) + "\n", encoding="utf-8")


def final(data, *extra):
    return ld.main(["--final", "--raw", str(data / "raw"), "--no-email", "--config", str(data / "none.toml"), *extra])


def people(data, sid):
    return (data / "reports" / sid / "people.csv").read_text(encoding="utf-8-sig")


def test_date_with_two_sessions_lists_ids(tmp_path, capsys):
    data = tmp_path / "data"
    now = datetime(2026, 1, 7, 15, 0, tzinfo=IST)
    ids = [store.create(data, name, now).id for name in ("Demo One", "Demo Two")]
    assert final(data, "--date", "2026-01-07", "--seminar", "Demo One") == 2
    err = capsys.readouterr().err
    assert all(i in err for i in ids)
    assert not (data / "reports").exists()


def test_date_opens_the_only_session_of_that_day(tmp_path, capsys):
    data = tmp_path / "data"
    sid = store.create(data, "Demo Seminar", datetime(2026, 1, 7, 15, 0, tzinfo=IST)).id
    record(data, sid)
    (data / "rosters").mkdir()
    (data / "rosters" / "demo-seminar.csv").write_text(
        "group,communicator,name,role,aliases,listed\n,,Cy Demo,member,,yes\n", encoding="utf-8")
    assert final(data, "--date", "2026-01-07") == 0                     # seminar and since come from the session
    assert "Ann Demo" in people(data, sid)
    assert str(data / "rosters" / "demo-seminar.csv") in capsys.readouterr().out


def test_old_date_folder_still_opens(tmp_path):
    data = tmp_path / "data"
    (data / "raw" / "2026-01-07").mkdir(parents=True)
    record(data, "2026-01-07", ts="2026-01-07T14:30:00+00:00")           # 20:00 IST, after the 19:40 default
    store.create(data, "Demo Seminar", datetime(2026, 1, 7, 21, 0, tzinfo=IST))
    assert final(data, "--date", "2026-01-07", "--seminar", "Demo Seminar") == 0
    assert "Ann Demo" in people(data, "2026-01-07")


def test_session_option_takes_iso_times_past_midnight(tmp_path):
    data = tmp_path / "data"
    sid = store.create(data, "Demo Seminar", datetime(2026, 1, 7, 23, 0, tzinfo=IST)).id
    record(data, sid, ts="2026-01-07T19:00:00+00:00")                    # 00:30 the next day
    assert final(data, "--session", sid, "--since", "2026-01-07T23:00:00+05:30") == 0
    assert "Ann Demo" in people(data, sid)


def test_unknown_session_is_refused(tmp_path, capsys):
    assert final(tmp_path / "data", "--session", "2026-01-07-1500-none", "--seminar", "Demo Seminar") == 2
    assert "2026-01-07-1500-none" in capsys.readouterr().err


@pytest.mark.parametrize("until,rounds", [("00:30", 2), ("2000-01-01T00:00:00+00:00", 1)])
def test_live_loop_until_may_be_past_midnight(tmp_path, monkeypatch, until, rounds):
    data = tmp_path / "data"
    sid = store.create(data, "Demo Seminar", datetime.now(IST)).id
    built = []
    monkeypatch.setattr(ld, "build", lambda *a, **kw: built.append(a) or "page")
    stop = data / "STOP"
    monkeypatch.setattr(ld.time, "sleep", lambda s: stop.write_text("x"))
    start = (datetime.now(IST) + timedelta(minutes=-1)).isoformat()
    if until == "00:30":
        until = f"{datetime.now(IST) - timedelta(minutes=5):%H:%M}"      # earlier than since: means tomorrow
    assert ld.main(["--raw", str(data / "raw"), "--session", sid, "--since", start, "--until", until,
                    "--loop", "1", "--stop-file", str(stop)]) == 0
    assert len(built) == rounds


# ---- the runner dies: nothing it started may stay behind (real processes) -----------------------

# Each stand-in notes its own pid and its parent's (the venv launcher), then waits for STOP.
LINGER = """
import os, sys, time
from pathlib import Path

name, data = Path(sys.argv[0]).stem, Path.cwd()
(data / "pids").mkdir(exist_ok=True)
(data / "pids" / f"{name}.{os.getpid()}.tmp").write_text(f"{os.getpid()} {os.getppid()}")
os.replace(data / "pids" / f"{name}.{os.getpid()}.tmp", data / "pids" / f"{name}.{os.getpid()}")
if name == "tunnel":
    print("https://made-up-demo.trycloudflare.com", flush=True)
if name == "serve_file":  # the runner starts the tunnel only once its page server has answered with its marker
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Marker(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(sys.argv[sys.argv.index("--marker") + 1].encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Marker)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"serving on http://127.0.0.1:{server.server_port}", flush=True)
end = time.monotonic() + 60
while time.monotonic() < end and ("--final" not in sys.argv and not (data / "STOP").exists()):
    time.sleep(0.1)
"""
EVERY_CHILD = ["live_dashboard", "record_chat", "record_raw", "serve_file", "tunnel"]


def wait_until(condition, seconds=30):
    end = time.monotonic() + seconds
    while not (found := condition()):
        assert time.monotonic() < end, "timed out"
        time.sleep(0.1)
    return found


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_killing_the_runner_ends_every_child(tmp_path):
    tools, data = tmp_path / "tools", tmp_path / "data"
    tools.mkdir()
    data.mkdir()
    for name in ("session", "session_store", "timeutil"):
        shutil.copy(TOOLS / f"{name}.py", tools)
    for name in ("record_raw", "record_chat", "live_dashboard", "serve_file"):
        (tools / f"{name}.py").write_text(LINGER, encoding="utf-8")
    (data / "tunnel").write_text(LINGER, encoding="utf-8")  # "cloudflared" is Python running ./tunnel
    command = [sys.executable, str(tools / "session.py"), "--data", str(data), "--seminar", "Demo Seminar",
               "--no-email", "--cloudflared", sys.executable, "--share-after", "0",
               "--config", str(tmp_path / "none.toml")]
    started, tracked = [], []

    def start():
        with open(tmp_path / f"runner{len(started)}.log", "w") as log:
            started.append(subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT))

    def children(known=()):
        """{name: [processes]} for stand-ins not seen before, once all five have reported."""
        files = [p for p in (data / "pids").glob("*") if p.suffix != ".tmp" and p.name not in known]
        if sorted(p.stem for p in files) != EVERY_CHILD:
            return None
        found = {}
        for p in files:
            found[p.stem] = [psutil.Process(int(pid)) for pid in p.read_text().split()]  # itself and its launcher
            tracked.extend(found[p.stem])
        return found

    try:
        start()
        first = wait_until(children)
        sid = only_session(data).id
        wait_until(lambda: (store.raw_dir(data, sid) / "share_url.txt").exists())
        runner_process = psutil.Process(only_session(data).runner_pid)
        tracked.append(runner_process)
        seen_files = [p.name for p in (data / "pids").iterdir()]

        runner_process.kill()  # only the runner
        _, alive = psutil.wait_procs([p for procs in first.values() for p in procs], timeout=10)
        assert not alive, [p.cmdline() for p in alive]

        start()  # the same seminar again: the folder is continued, with one set of children
        second = wait_until(lambda: children(seen_files))
        assert only_session(data).id == sid
        assert all(procs[0].is_running() for procs in second.values())
        (data / "STOP").write_text("stop")
        assert started[1].wait(timeout=60) == 0             # a normal end keeps its exit code
        assert only_session(data).state == "done"
        assert not (store.raw_dir(data, sid) / "share_url.txt").exists()  # a closed link is not left to be sent
    finally:
        for p in tracked:  # only processes this test started
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
        for proc in started:
            if proc.poll() is None:
                proc.kill()


def test_no_job_object_is_a_warning_not_an_error(monkeypatch):
    s = load("session")
    said = []

    def refuse(*a, **kw):
        raise OSError("refused")

    monkeypatch.setattr(s.ctypes, "WinDLL", refuse, raising=False)
    assert s.end_children_with_this_process(say=said.append) is None
    assert said and said[0].startswith("WARNING")


# carrying on after a normal end --------------------------------------------------------------------

def ended(data, seminar, ago, state="done", **kwargs):
    s = make(data, seminar, state=state, age=timedelta(hours=3), **kwargs)
    s.ended = (datetime.now(IST) - ago).isoformat(timespec="seconds")
    store.save(data, s)
    return s


@pytest.mark.parametrize("state,ago,runner_state,carried", [
    ("done", timedelta(minutes=59), "dead", True),
    ("done", timedelta(minutes=61), "dead", False),
    ("failed", timedelta(minutes=5), "dead", True),     # its report failed
    ("failed", timedelta(minutes=5), None, False),      # it never started
    ("finishing", timedelta(minutes=5), "dead", False),  # its report is being built
])
def test_start_within_an_hour_of_the_end_carries_on(tmp_path, state, ago, runner_state, carried):
    session = load("session")
    s = ended(tmp_path, "Demo Seminar", ago, state, runner_state=runner_state)
    found = session.resumable(store.list_sessions(tmp_path), "demo seminar", datetime.now(IST))
    assert (found.id if found else None) == (s.id if carried else None)


def test_the_command_line_carries_on_a_session_that_has_just_ended(runner, tmp_path):
    data = tmp_path / "data"
    s = ended(data, "Demo Seminar", timedelta(minutes=10))
    s.gave_up = {"record_chat": s.ended}
    store.save(data, s)
    assert run(runner, data, "--seminar", "Demo Seminar", "--until", "23:59") == 0
    done = only_session(data)
    assert (done.id, done.started, done.state) == (s.id, s.started, "done")
    during = seen(data, s.id, "raw")["session"]
    assert during["ended"] is None and during["gave_up"] == s.gave_up and during["until"] == "23:59"
    assert during["launched"] > s.ended[:10]


# a part that gave up, and a sleeping PC ------------------------------------------------------------

def test_a_part_that_keeps_dying_is_written_into_the_session(runner, tmp_path, monkeypatch):
    data = tmp_path / "data"
    (runner.TOOLS / "record_chat.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    raw = runner.TOOLS / "record_raw.py"
    body = raw.read_text(encoding="utf-8").replace('Path(arg("--stop-file")).write_text("done")', """
for _ in range(300):
    if json.loads((folder / "session.json").read_text(encoding="utf-8")).get("gave_up"):
        break
    time.sleep(0.1)
Path(arg("--stop-file")).write_text("done")""")
    raw.write_text(body, encoding="utf-8")
    real = runner.supervise
    monkeypatch.setattr(runner, "supervise", lambda *a, **k: real(*a, **{**k, "backoff": 0.0}))
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    s = only_session(data)
    assert set(s.gave_up) == {"record_chat"} and s.state == "done"
    assert datetime.fromisoformat(s.gave_up["record_chat"]) > datetime.fromisoformat(s.started)


@pytest.mark.parametrize("wall,steady,asleep", [
    (1.0, 1.0, False),
    (1920.0, 1920.0, True),
    (1920.0, 1.0, False),       # the clock was changed, the PC didn't sleep
])
def test_the_runner_knows_when_the_pc_slept(wall, steady, asleep):
    session = load("session")
    s = store.Session(id="2026-01-07-1900-demo", seminar="Demo", utc_offset_min=330, started="2026-01-07T13:30:00+00:00")
    assert session.note_sleep(s, (1_000_000.0, 50.0), (1_000_000.0 + wall, 50.0 + steady)) is asleep
    if asleep:
        a, b = (datetime.fromisoformat(x) for x in s.slept[0])
        assert (b - a).total_seconds() == wall
    else:
        assert s.slept is None


# ---- a share process that ends takes the whole link with it ------------------------------------------------

def shared(s, share, folder):
    """Give `share` one process that has already ended, as if the page's server or the tunnel had died."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=30)
    share.procs = [(proc, open(folder / "share.log", "a", encoding="utf-8"))]
    share.url, share.pointer = "https://made-up-demo.trycloudflare.com", folder / "share_pointer.txt"


def test_a_share_process_that_ends_while_recording_closes_the_share(runner, tmp_path, monkeypatch, capsys):
    data = tmp_path / "data"
    (runner.TOOLS / "record_raw.py").write_text(textwrap.dedent(COMMON) + "wait_for_stop()\n", encoding="utf-8")
    closed = []

    class Share(runner.Share):
        def start(self, args, day_dir, log_dir, interrupted, **kw):
            shared(runner, self, tmp_path)
            return True

        def close(self):
            if self.procs:
                closed.append(True)
                (data / "STOP").write_text("test")  # ends this run
            super().close()

    monkeypatch.setattr(runner, "Share", Share)
    assert runner.main(["--data", str(data), "--no-email", "--share-after", "0", "--seminar", "Demo Seminar"]) == 0
    out = capsys.readouterr().out
    assert closed == [True] and "the share link is closed" in out
    assert "made-up-demo" not in out and "stays up" not in out  # nobody is sent to a link that leads nowhere


def test_a_share_process_that_ends_after_the_recording_closes_the_share(tmp_path, monkeypatch, capsys):
    s = load("session")
    share, interrupted = s.Share(), threading.Event()
    shared(s, share, tmp_path)
    monkeypatch.setattr(s.time, "sleep", lambda seconds: interrupted.set())  # else it holds for an hour
    args = Namespace(raw=str(tmp_path / "raw"), share_after=60.0)
    s._hold_share(args, share, tmp_path / "logs", tmp_path / "STOP", interrupted, datetime.now(IST))
    out = capsys.readouterr().out
    assert "the share link is closed" in out and "Ctrl+C: closing share" not in out and not share.procs


def test_a_run_that_does_not_share_clears_a_link_left_in_its_folder(runner, tmp_path):
    (runner.TOOLS / "record_raw.py").write_text(
        textwrap.dedent(COMMON) + 'Path(arg("--stop-file")).write_text("x")\n', encoding="utf-8")
    data = tmp_path / "data"
    assert run(runner, data, "--seminar", "Demo Seminar") == 0
    s = only_session(data)
    s.runner_created -= 1000  # that runner was this test process: it now counts as gone
    store.save(data, s)
    left = store.raw_dir(data, s.id) / "share_url.txt"
    left.write_text("https://made-up-demo.trycloudflare.com\n")  # as a killed runner leaves it
    assert run(runner, data, "--seminar", "Demo Seminar") == 0  # carries the same folder on
    assert not left.exists()
