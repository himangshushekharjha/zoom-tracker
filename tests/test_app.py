"""app.py, what the icon runs: one copy at a time. No Zoom, browser window or message box."""
import json
import sys
import threading
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import app  # noqa: E402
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
        return client


@pytest.fixture(autouse=True)
def cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # main() moves to the data folder; this moves back


def test_second_launch_reuses_the_first(tmp_path):
    first = Launch(tmp_path / "data").start()
    try:
        saved = json.loads((first.root / "app.json").read_text(encoding="utf-8"))
        url = f"http://127.0.0.1:{saved['port']}/?t={saved['token']}"
        assert first.opened == [url] and len(saved["token"]) >= 40 and first.checker.running
        second = Launch(first.root, mutex=first.options["mutex"])
        assert second.run() == 0 and second.opened == [url] and not second.shown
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
        (root / "app.json").write_text(json.dumps({"port": 9, "token": "made-up"}), encoding="utf-8")
        launch = Launch(root, mutex=name)
        assert launch.run() == 1 and not launch.opened and "already running" in launch.shown[0]
    finally:
        app._release(held)
