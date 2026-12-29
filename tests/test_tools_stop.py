import importlib.util
import os
import shutil
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def load(name):
    spec = importlib.util.spec_from_file_location(f"tools_{name}", TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("name", ["record_raw", "record_chat", "live_dashboard"])
def test_stop_requested(name, tmp_path):
    mod = load(name)
    stop = tmp_path / "STOP"
    assert mod.stop_requested(stop) is False
    stop.write_text("")
    assert mod.stop_requested(str(stop)) is True


def test_child_commands():
    s = load("session")
    args = Namespace(seminar="Demo Seminar", until="22:05", since="19:40", stop_file="data/STOP", python="py.exe",
                     raw="data/raw", loop=60.0, session_id="2026-01-07-1940-demo-seminar")
    cmds = s.child_commands(args)
    assert [n for n, _ in cmds] == ["record_raw", "record_chat", "live_dashboard"]
    by = dict(cmds)
    for c in by.values():
        assert c[:2] == ["py.exe", "-u"]
        assert c[c.index("--until") + 1] == "22:05"
        assert c[c.index("--stop-file") + 1] == "data/STOP"
    assert by["record_raw"][2].endswith("record_raw.py")
    d = by["live_dashboard"]
    assert d[d.index("--loop") + 1] == "60"
    assert d[d.index("--since") + 1] == "19:40"


def test_final_command_email():
    s = load("session")
    args = Namespace(seminar="Demo Seminar", until="22:05", since="19:40", stop_file="x", python="py.exe", raw="data/raw",
                     session_id="2026-01-07-1940-demo-seminar", loop=60.0, email=True, config="config.toml")
    cmd = s.final_command(args)
    assert "--final" in cmd and "--email" in cmd and cmd[cmd.index("--since") + 1] == "19:40"
    assert cmd[cmd.index("--config") + 1] == "config.toml"
    args.email = False
    cmd = s.final_command(args)
    assert "--email" not in cmd and "--no-email" not in cmd and "--to" not in cmd
    assert cmd[cmd.index("--config") + 1] == "config.toml"
    args.no_email, args.to = True, "a@x.com,b@y.com"
    cmd = s.final_command(args)
    assert "--no-email" in cmd and cmd[cmd.index("--to") + 1] == "a@x.com,b@y.com"


# ---- session.py: supervision --------------------------------------------------------------

class FakeProc:
    _n = 0

    def __init__(self, rc=None):
        FakeProc._n += 1
        self.rc, self.pid = rc, FakeProc._n

    def poll(self):
        return self.rc


def test_supervise_restarts_crashed_child_at_most_three_times(tmp_path):
    session = load("session")
    child = session.Child("record_raw", ["x"], tmp_path / "record_raw.log", FakeProc(rc=1))
    said, started = [], []

    def start(c):
        started.append(c.name)
        return FakeProc(rc=1), None   # every restart crashes again

    t = 0.0
    for _ in range(40):
        session.supervise([child], start, t, backoff=5.0, say=said.append)
        t += 5.0
    assert started == ["record_raw"] * 3 and child.gave_up
    assert any("exited unexpectedly (rc 1)" in m and "record_raw.log" in m for m in said)
    assert any("giving up" in m for m in said)
    assert not session.any_alive([child])


def test_supervise_leaves_healthy_child_alone(tmp_path):
    session = load("session")
    child = session.Child("record_chat", ["x"], tmp_path / "c.log", FakeProc(rc=None))
    said = []
    session.supervise([child], lambda c: (_ for _ in ()).throw(AssertionError), 0.0, say=said.append)
    assert said == [] and session.any_alive([child])


def test_children_get_their_own_process_group():
    import subprocess
    session = load("session")
    assert session.NEW_GROUP == getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell script")
@pytest.mark.parametrize("installed", [False, True])
def test_stop_session_script_writes_where_the_session_looks(tmp_path, installed):
    program = tmp_path / "program"
    (program / "tools").mkdir(parents=True)
    script = shutil.copy(TOOLS / "stop_session.ps1", program / "tools")
    if installed:
        (program / "installed.marker").write_text("")
    local = tmp_path / "local"
    ran = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
                         env={**os.environ, "LOCALAPPDATA": str(local)}, capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stderr
    data, other = local / "ZoomTrackerData", program / "data"
    if not installed:
        data, other = other, data
    assert (data / "STOP").is_file() and not other.exists()
