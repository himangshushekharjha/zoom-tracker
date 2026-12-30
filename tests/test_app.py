"""app.py, what the icon runs: one copy at a time. No Zoom, browser window or message box."""
import json
import subprocess
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import psutil
import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import app  # noqa: E402
import session_store as store  # noqa: E402
from test_recording import wait_until  # noqa: E402
from test_web_app import Client, StandInChecker  # noqa: E402


class Checker(StandInChecker):
    running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False


class Launch:
    """main() with everything that would show on screen stood in."""

    def __init__(self, root, **options):
        self.root, self.opened, self.shown, self.checker = root, [], [], Checker()
        self.options = {"mutex": f"Local\\ZoomTrackerTest-{uuid.uuid4().hex}", "make_checker": lambda: self.checker,
                        "open_browser": lambda url: self.opened.append(url) or True,
                        "message_box": self.shown.append, **options}
        self.code = None

    def run(self):
        return app.main(self.root, **self.options)

    def start(self):
        self.thread = threading.Thread(target=lambda: setattr(self, "code", self.run()), daemon=True)
        self.thread.start()
        wait_until(lambda: self.opened or self.shown, 10)
        return self

    def client(self):
        parts = urlsplit(self.opened[0])
        client = Client.__new__(Client)
        client.port, client.host = parts.port, parts.netloc
        client.cookie = f"zt{parts.port}={parts.query[2:]}"
        client.base = parts.path
        return client


@pytest.fixture(autouse=True)
def cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # main() moves to the data folder; this moves back


def test_second_launch_reuses_the_first(tmp_path):
    first = Launch(tmp_path / "data").start()
    try:
        saved = json.loads((first.root / "app.json").read_text(encoding="utf-8"))
        url = f"http://127.0.0.1:{saved['port']}{saved['path']}?t={saved['token']}"
        assert len(saved["path"]) >= 24
        assert first.opened == [url] and len(saved["token"]) >= 40 and first.checker.running
        second = Launch(first.root, mutex=first.options["mutex"])
        assert second.run() == 0 and second.opened == [url] and not second.shown
        parts = urlsplit(second.opened[0])
        link = first.client().send_to("GET", f"{parts.path}?{parts.query}", headers={})
        assert link.status == 302 and first.client().get("/").status == 200  # the second click's page works
        assert not second.checker.running and first.thread.is_alive()
    finally:
        assert first.client().post("/api/quit").status == 200
        first.thread.join(timeout=10)
    assert first.code == 0 and not first.checker.running and not (first.root / "app.json").exists()


def test_exits_when_nobody_asks_for_anything(tmp_path):
    launch = Launch(tmp_path / "data", idle_limit=0.3, tick=0.05).start()
    launch.thread.join(timeout=10)
    assert launch.code == 0 and not (launch.root / "app.json").exists()


def test_a_recording_keeps_it_open(tmp_path, monkeypatch):
    monkeypatch.setattr("web_app.App.busy", lambda self: True)
    launch = Launch(tmp_path / "data", idle_limit=0.1, tick=0.05).start()
    launch.thread.join(timeout=1)
    assert launch.thread.is_alive()
    assert launch.client().post("/api/quit").status == 200
    launch.thread.join(timeout=10)


def test_a_start_that_fails_shows_why(tmp_path):
    def broken():
        raise RuntimeError("no UI Automation here")

    launch = Launch(tmp_path / "data", make_checker=broken)
    assert launch.run() == 1 and not launch.opened
    assert len(launch.shown) == 1 and "no UI Automation here" in launch.shown[0]
    assert not (launch.root / "app.json").exists()
    launch.options["make_checker"] = lambda: launch.checker  # the failed copy no longer holds the mutex
    launch.options["idle_limit"] = 0
    assert launch.run() == 0 and len(launch.opened) == 1


def test_a_copy_that_does_not_answer_gets_no_token(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "JOIN_FOR", 0.5)
    name = f"Local\\ZoomTrackerTest-{uuid.uuid4().hex}"
    held = app._claim(name)
    try:
        root = tmp_path / "data"
        root.mkdir()
        (root / "app.json").write_text(json.dumps({"port": 9, "token": "made-up", "path": "/made-up/"}), encoding="utf-8")
        launch = Launch(root, mutex=name)
        assert launch.run() == 1 and not launch.opened and "already running" in launch.shown[0]
    finally:
        app._release(held)


# ---- --quit: what the installer and uninstaller run before they touch the program ---------------------

def quit_for_setup(root, launch=None, **options):
    mutex = launch.options["mutex"] if launch else f"Local\\ZoomTrackerTest-{uuid.uuid4().hex}"
    return app.close_for_setup(root, mutex=mutex, **{"wait": 5.0, **options})


def test_setup_may_go_on_when_nothing_runs_and_makes_no_data_folder(tmp_path):
    assert quit_for_setup(tmp_path / "data") == 0
    assert not (tmp_path / "data").exists()


def test_setup_closes_an_idle_app(tmp_path):
    launch = Launch(tmp_path / "data").start()
    assert quit_for_setup(launch.root, launch) == 0
    launch.thread.join(timeout=10)
    assert launch.code == 0 and not launch.thread.is_alive()


def test_setup_waits_while_recording_even_with_the_app_closed(tmp_path):
    root = tmp_path / "data"
    s = store.create(root, "Demo Seminar", datetime.now().astimezone())
    me = psutil.Process()
    s.runner_pid, s.runner_created = me.pid, me.create_time()  # this process stands in for the runner
    store.save(root, s)
    assert quit_for_setup(root) == app.SETUP_RECORDING


def test_setup_leaves_the_app_open_while_it_builds_a_report(tmp_path, monkeypatch):
    monkeypatch.setattr("recording.Recorder.building", lambda self, sid=None: True)
    launch = Launch(tmp_path / "data").start()
    try:
        assert quit_for_setup(launch.root, launch) == app.SETUP_RECORDING
        assert launch.thread.is_alive()
    finally:
        monkeypatch.undo()
        assert launch.client().post("/api/quit").status == 200
        launch.thread.join(timeout=10)


def test_setup_stops_for_an_app_that_does_not_answer(tmp_path):
    mutex = f"Local\\ZoomTrackerTest-{uuid.uuid4().hex}"
    held = app._claim(mutex)
    try:
        assert app.close_for_setup(tmp_path, mutex=mutex, wait=0.3) == app.SETUP_NOT_CLOSED
    finally:
        app._release(held)


def test_setup_waits_for_processes_of_the_installed_python(tmp_path):
    program = Path(psutil.Process().exe()).parent  # as if this test's python were the installed one
    real = psutil.Process().exe()  # not a venv's python.exe, which only starts another
    child = subprocess.Popen([real, "-c", "import time; time.sleep(30)"])
    try:
        assert quit_for_setup(tmp_path, program=program, wait=0.5) == app.SETUP_NOT_CLOSED
    finally:
        child.kill()
        child.wait()


def recording_session(root, **changes):
    """A session with this process standing in for its runner."""
    s = store.create(root, "Demo Seminar", datetime.now().astimezone())
    me = psutil.Process()
    s.runner_pid, s.runner_created = me.pid, me.create_time()
    for name, value in changes.items():
        setattr(s, name, value)
    store.save(root, s)
    return s


@pytest.mark.parametrize("state", ["done", "failed"])
def test_setup_waits_for_a_runner_that_still_lives_after_its_recording(tmp_path, state):
    recording_session(tmp_path, state=state, ended=datetime.now().astimezone().isoformat())  # e.g. sharing a link
    assert quit_for_setup(tmp_path) == app.SETUP_RECORDING


@pytest.mark.parametrize("also_recording", [False, True])
def test_setup_reads_past_a_damaged_session(tmp_path, also_recording):
    if also_recording:
        recording_session(tmp_path)
    recording_session(tmp_path, runner_pid=None, runner_created=None, launched=5)  # not a time
    assert quit_for_setup(tmp_path) == (app.SETUP_RECORDING if also_recording else 0)


def test_setup_takes_a_check_that_fails_as_recording(tmp_path, monkeypatch):
    def broken(*args):
        raise TypeError("something nobody thought of")
    monkeypatch.setattr("session.busy", broken)
    assert quit_for_setup(tmp_path) == app.SETUP_RECORDING


def test_setup_still_sees_the_live_runner_of_a_damaged_session(tmp_path):
    recording_session(tmp_path, launched=5)  # its runner can still be told
    assert quit_for_setup(tmp_path) == app.SETUP_RECORDING


def test_setup_waits_for_a_runner_whose_session_no_longer_says_who_it_is(tmp_path):
    recording_session(tmp_path, runner_pid="garbled")
    real = psutil.Process().exe()
    child = subprocess.Popen([real, "-c", "import time; time.sleep(30)"])  # the runner, still going
    try:
        assert quit_for_setup(tmp_path, program=Path(real).parent, wait=0.5) == app.SETUP_NOT_CLOSED
    finally:
        child.kill()
        child.wait()


def test_setup_stops_when_the_running_copy_cannot_be_looked_for(tmp_path, monkeypatch):
    def denied(name):
        raise PermissionError(5, "Access is denied")  # the app was started as administrator
    monkeypatch.setattr(app, "_claim", denied)
    assert quit_for_setup(tmp_path) == app.SETUP_NOT_CLOSED
