import importlib.util
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
spec = importlib.util.spec_from_file_location("tools_zoom_check", TOOLS / "zoom_check.py")
zc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zc)

OK = {"status": "ok", "items": ["Asha Demo,(Me), Computer audio muted"]}
NO_LIST = {"status": "no_list", "items": []}
COLLAPSED = {"status": "panel_collapsed", "items": []}


@pytest.mark.parametrize("running, titles, minimised, panel, state", [
    (False, [], False, None, "no_zoom"),
    (True, ["Zoom Meeting"], True, None, "minimised"),
    (True, ["Zoom Meeting"], True, OK, "minimised"),
    (True, ["Zoom Meeting"], False, OK, "ready"),
    (True, ["Participants (3)"], False, OK, "ready"),
    (True, ["Zoom Workplace", "Zoom Meeting"], False, NO_LIST, "panel_closed"),
    (True, ["Zoom Webinar"], False, None, "panel_closed"),
    (True, ["Zoom Meeting"], False, COLLAPSED, "panel_closed"),
    (True, ["Zoom"], False, NO_LIST, "no_meeting"),
    (True, ["Zoom Workplace", ""], False, NO_LIST, "no_meeting"),
    (True, [], False, None, "no_meeting"),
    (True, ["Reunión de Zoom"], False, NO_LIST, "language"),
])
def test_classify(running, titles, minimised, panel, state):
    assert zc.classify(running, titles, minimised, panel) == state
    assert state in zc.MESSAGES


class FakeReader:
    """Each read blocks until the test hands it the next result (or an exception)."""

    def __init__(self):
        self.started = threading.Semaphore(0)
        self.results = threading.Semaphore(0)
        self.queue = []
        self.calls = 0

    def give(self, result):
        self.queue.append(result)
        self.results.release()

    def __call__(self):
        self.calls += 1
        self.started.release()
        assert self.results.acquire(timeout=5)
        result = self.queue.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_checker_survives_errors_and_pauses():
    read = FakeReader()
    check = zc.Checker(read=read, interval=0.01)
    assert check.latest() == {"state": "no_zoom", "message": zc.MESSAGES["no_zoom"]}
    check.start()
    try:
        assert read.started.acquire(timeout=5)
        assert check.latest()["state"] == "no_zoom"          # returns while the first read is blocked
        read.give((True, ["Zoom Meeting"], False, OK))
        assert read.started.acquire(timeout=5)               # second read begun, so the first is stored
        assert check.latest() == {"state": "ready", "message": "Zoom is ready."}

        read.give(OSError("UI Automation failed"))
        assert read.started.acquire(timeout=5)
        assert check.latest()["state"] == "ready"            # an error keeps the previous result

        pausing = threading.Thread(target=check.pause, args=(True,), daemon=True)
        pausing.start()
        pausing.join(timeout=0.1)
        assert pausing.is_alive()                            # pause waits for the read in progress
        read.give((True, ["Zoom"], False, None))
        pausing.join(timeout=5)
        assert not pausing.is_alive()
        calls = read.calls
        assert not read.started.acquire(timeout=0.1)         # no reads while paused
        assert read.calls == calls
        assert check.latest()["state"] == "no_meeting"

        check.pause(False)
        assert read.started.acquire(timeout=5)
    finally:
        stopping = threading.Thread(target=check.stop, daemon=True)
        stopping.start()
        assert check._stop.wait(timeout=5)                   # stop first, so no further read can begin
        read.give((False, [], False, None))
        stopping.join(timeout=5)
    assert not any(t.name == "zoom-check" and t.is_alive() for t in threading.enumerate())


def window(title, handle=1):
    return SimpleNamespace(Name=title, NativeWindowHandle=handle)


@pytest.mark.parametrize("processes, windows, iconic, panel, expected", [
    (["other.exe"], [], False, OK, (False, [], False, None)),
    (["Zoom.exe"], [], False, NO_LIST, (True, [], False, NO_LIST)),                       # in the tray
    (["Zoom.exe"], [window("Zoom Meeting")], True, OK, (True, ["Zoom Meeting"], True, None)),
    (["Zoom.exe"], [window("Zoom Workplace")], True, NO_LIST, (True, ["Zoom Workplace"], False, NO_LIST)),
    (["Zoom.exe"], [window("Zoom Workplace")], False, {"status": "ok", "items": []},
     (True, ["Zoom Workplace"], False, None)),                                            # some empty list
    (["Zoom.exe"], [window("Zoom Meeting")], False, OK, (True, ["Zoom Meeting"], False, OK)),
])
def test_read_zoom(monkeypatch, processes, windows, iconic, panel, expected):
    def read_panel(found, scroll):
        assert found == windows and scroll is False          # the check never scrolls the list
        return panel

    monkeypatch.setattr(zc.psutil, "process_iter",
                        lambda attrs: [SimpleNamespace(info={"name": n}) for n in processes])
    monkeypatch.setattr(zc, "zoom_windows", lambda: windows)
    monkeypatch.setattr(zc, "read_panel", read_panel)
    monkeypatch.setattr(zc.auto, "IsIconic", lambda handle: iconic)
    assert zc.read_zoom() == expected
