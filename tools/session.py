r"""One-command live-session runner: starts the raw recorder, chat recorder and live dashboard as
child processes, waits for --until / the STOP file / Ctrl+C, stops them, then writes the final report.

Usage (repo root):  .venv\Scripts\python tools\session.py --seminar "My Seminar" [--until 22:05] [--since HH:MM] [--email]
Stop early:         powershell -File tools\stop_session.ps1   (or Ctrl+C in this window)

Each run records into its own folder, <data>/raw/<date>-<HHMM>-<seminar>, described by its session.json.
--session-id records into an existing one. Without it, a run of the same seminar that was cut off less than
12 hours after it started, or that ended less than an hour ago, is continued. Exit code 3: a runner is already alive; 2: no such session.
--since defaults to the session's start; --until to 12 hours after this run starts. The PC is kept awake while this runs.
If this process is closed or killed, Windows ends everything it started (recorders, share link).

Children run in their own process group: Ctrl+C reaches only this
script, which asks them to stop through the STOP file and then ignores further Ctrl+C until the final
report is written. A child that dies is restarted (at most 3 times) and reported here.

Sharing (default on, --no-share to disable): the dashboard is also published through a free Cloudflare quick
tunnel (anyone with the link can see it), served on this PC from a free port or --share-port. The tunnel is started
only once that port is known to lead to this run's own page. After the final report the link switches to that report and stays
up for --share-after minutes after the session stopped; a new STOP file or Ctrl+C closes it early.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import http.client
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import session_store as store  # noqa: E402
from timeutil import IST, parse_since, parse_until, zone, zone_label  # noqa: E402

# Children get their own process group, so the console's Ctrl+C reaches only session.py, which then
# stops them cleanly through the STOP file (the chat recorder finishes its final pass).
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
CHILD_FLAGS = NEW_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_RESTARTS = 3
RESUME_WITHIN = timedelta(hours=12)
CARRY_ON_WITHIN = timedelta(minutes=60)  # after a normal end
SLEPT_AFTER = 90.0  # s between two looks of the runner's one-second loop: the PC was asleep
DEFAULT_LENGTH = timedelta(hours=12)
STARTING_FOR = timedelta(seconds=90)  # a session this new with no runner_pid yet is starting, not cut off
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002


def child_commands(args) -> list[tuple[str, list[str]]]:
    """(name, argv) for each long-running child process."""
    base = [args.python, "-u"]
    common = ["--until", args.until, "--stop-file", args.stop_file]
    folder = ["--session-dir", str(Path(args.raw) / args.session_id)]
    return [
        ("record_raw", base + [str(TOOLS / "record_raw.py")] + folder + common),
        ("record_chat", base + [str(TOOLS / "record_chat.py")] + folder + common + ["--interval", "1200"]),
        ("live_dashboard", base + [str(TOOLS / "live_dashboard.py"), "--loop", f"{args.loop:g}",
                                   "--session", args.session_id, "--since", args.since, "--raw", args.raw,
                                   "--seminar", args.seminar] + common),
    ]


def final_command(args) -> list[str]:
    cmd = [args.python, "-u", str(TOOLS / "live_dashboard.py"), "--final", "--session", args.session_id,
           "--since", args.since, "--raw", args.raw, "--config", args.config, "--seminar", args.seminar]
    if getattr(args, "email", False):
        cmd.append("--email")
    if getattr(args, "no_email", False):
        cmd.append("--no-email")
    if getattr(args, "to", None):
        cmd += ["--to", args.to]
    return cmd


SERVING_RE = re.compile(r"on http://127\.0\.0\.1:(\d+)")  # what serve_file.py prints


def _answers(port: int, marker: str) -> bool:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)  # no system proxy
    try:
        connection.request("GET", "/_marker")
        return connection.getresponse().read(200) == marker.encode()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def own_port(proc, log_path: Path, offset: int, marker: str, interrupted, timeout: float) -> int | None:
    """The port the page server started by this run printed, once it has answered there with the marker."""
    end = time.monotonic() + timeout
    while time.monotonic() < end and not interrupted.is_set() and proc.poll() is None:
        with log_path.open("rb") as f:
            f.seek(offset)
            found = SERVING_RE.search(f.read().decode("utf-8", "replace"))
        if found:
            port = int(found.group(1))
            return port if _answers(port, marker) else None
        time.sleep(0.1)
    return None


TUNNEL_URL_RE = re.compile(r"https://([a-z0-9][a-z0-9-]*)\.trycloudflare\.com", re.I)


def find_tunnel_url(text: str):
    """First quick-tunnel URL in cloudflared output (ignoring the api.trycloudflare.com endpoint), or None."""
    for m in TUNNEL_URL_RE.finditer(text):
        if m.group(1).lower() != "api":
            return m.group(0)
    return None


def share_deadline(stopped_at: datetime, minutes: float) -> datetime:
    return stopped_at + timedelta(minutes=minutes)


def resolve_cloudflared(explicit=None):
    """Path of the cloudflared executable, or None. Order: --cloudflared, PATH, %USERPROFILE%/tools-bin."""
    if explicit:
        return explicit
    found = shutil.which("cloudflared")
    if found:
        return found
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    cand = Path(home) / "tools-bin" / "cloudflared.exe"
    return str(cand) if cand.exists() else None


def newest_report(reports_dir):
    """Newest report-*.html in a dated reports dir (names embed the timestamp), or None."""
    files = sorted(p for p in Path(reports_dir).glob("report-*.html") if not p.name.endswith("-email.html"))
    return files[-1] if files else None


def child_options(cwd) -> dict:
    """Popen options for every child: no console window, run in the data folder (uiautomation writes its log
    to the current one), and print UTF-8 so any seminar or Zoom name can go to the log."""
    return {"cwd": str(cwd), "creationflags": CHILD_FLAGS, "env": {**os.environ, "PYTHONIOENCODING": "utf-8"}}


def _spawn(cmd, log_path, cwd):
    log = open(log_path, "a", encoding="utf-8")
    log.write(f"\n--- {datetime.now(IST):%Y-%m-%d %H:%M:%S} IST: {' '.join(cmd)}\n")
    log.flush()
    return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, **child_options(cwd)), log


class Share:
    """The dashboard server plus the cloudflared quick tunnel. start() never raises."""

    def __init__(self):
        self.procs = []  # (Popen, log)
        self.url = None
        self.pointer = None
        self.url_file = None

    def start(self, args, day_dir, log_dir, interrupted, timeout=60.0, say=print) -> bool:
        exe = resolve_cloudflared(args.cloudflared)
        if not exe:
            say("WARNING: cloudflared not found (PATH or %USERPROFILE%\\tools-bin); continuing without a share link")
            return False
        try:
            pointer = day_dir / "share_pointer.txt"
            self.set_target(pointer, day_dir / "dashboard.html")
            serve_log, marker = log_dir / "serve.log", secrets.token_urlsafe(16)
            served = serve_log.stat().st_size if serve_log.exists() else 0
            srv = _spawn([args.python, "-u", str(TOOLS / "serve_file.py"), "--pointer", str(pointer),
                          "--port", str(args.share_port), "--marker", marker], serve_log, Path(args.raw).parent)
            self.procs.append(srv)
            port = own_port(srv[0], serve_log, served, marker, interrupted, timeout)
            if port is None:
                why = (f"port {args.share_port} can't be used (another program may be using it)" if args.share_port
                       else "the page's own server didn't answer")
                say(f"WARNING: {why}; continuing without a share link (see {serve_log})")
                self.close()
                return False
            say(f"the shared page on this PC: http://127.0.0.1:{port}")
            cf_log = log_dir / "cloudflared.log"
            offset = cf_log.stat().st_size if cf_log.exists() else 0  # ignore URLs from earlier runs
            cf, _ = cfp = _spawn([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                                 cf_log, Path(args.raw).parent)
            self.procs.append(cfp)
            self.pointer = pointer
            end = time.monotonic() + timeout
            while time.monotonic() < end and not interrupted.is_set():
                if cf.poll() is not None:
                    break
                with cf_log.open("rb") as f:
                    f.seek(offset)
                    url = find_tunnel_url(f.read().decode("utf-8", "replace"))
                if url:
                    self.url = url
                    self.url_file = day_dir / "share_url.txt"
                    self.url_file.write_text(url + "\n", encoding="utf-8")
                    say(f"share link: {url}")
                    return True
                time.sleep(0.5)
            say(f"WARNING: no tunnel URL from cloudflared within {timeout:.0f} s; continuing without a share link"
                f" (see {cf_log})")
        except Exception as e:
            say(f"WARNING: share failed to start ({type(e).__name__}: {e}); continuing without a share link")
        self.close()
        return False

    @staticmethod
    def set_target(pointer, target) -> None:
        tmp = Path(str(pointer) + ".tmp")
        tmp.write_text(str(Path(target).resolve()), encoding="utf-8")
        os.replace(tmp, pointer)

    def lost(self, say=print) -> bool:
        """Close the share if its server or tunnel has ended: half a link leads nowhere, or, once the server's port
        is free, to whatever takes it."""
        if not any(proc.poll() is not None for proc, _ in self.procs):
            return False
        self.close()
        self.url = None
        say("WARNING: the shared page's server or tunnel ended; the share link is closed")
        return True

    def close(self) -> None:
        for proc, _ in self.procs:
            if proc.poll() is None:
                proc.terminate()
        for proc, log in self.procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
        self.procs = []
        if self.url_file:  # the link leads nowhere now
            try:
                self.url_file.unlink(missing_ok=True)
            except OSError:
                pass


def run_times(since, until, started: str, now: datetime) -> tuple[datetime, datetime]:
    """(report start, stop time). `now` is in the session's zone; `since` and `until` are the options or None.
    The report starts with the session; without `until`, this run of it ends 12 hours from now."""
    start = datetime.fromisoformat(started).astimezone(now.tzinfo)
    first = parse_since(since, start.date(), now.tzinfo) if since else start
    if first - start > timedelta(hours=12):  # "23:50" for a session that started just after midnight
        first -= timedelta(days=1)
    return first, parse_until(until, now) if until else now + DEFAULT_LENGTH


def readable_sessions(data: Path) -> list:
    """list_sessions, with its stand-ins for locked files loaded properly. OSError if one stays unreadable:
    it may be the session that is recording."""
    found = []
    for s in store.list_sessions(data):
        if s.state == "failed":
            try:
                s = store.load(data, s.id)
            except OSError as e:
                raise OSError(f"cannot read session {s.id}, which may be recording ({e})") from e
        if s:
            found.append(s)
    return found


def busy(sessions, session_id, now: datetime):
    """The session that stops this run from starting, or None: any with a live runner, or another one that is
    just starting."""
    for s in sessions:
        starting = (s.state == "recording" and s.runner_pid is None
                    and now - datetime.fromisoformat(s.launched or s.started) < STARTING_FOR)
        if store.runner_alive(s) or (starting and s.id != session_id):
            return s
    return None


def resumable(sessions, seminar: str, now: datetime):
    """The session to continue: this seminar's newest, if it was cut off less than 12 hours after it started, or
    ended (by Stop or its stop time) less than an hour ago. `sessions` is newest first. One whose report is being
    built says "finishing" and is left alone; a start that failed never had a runner."""
    slug = store.seminar_slug(seminar)
    newest = next((s for s in sessions if not s.legacy and store.seminar_slug(s.seminar) == slug), None)
    if not newest or store.runner_alive(newest):
        return None
    if newest.state == "recording":
        return newest if now - datetime.fromisoformat(newest.started) < RESUME_WITHIN else None
    if newest.state in ("done", "failed") and newest.runner_pid and newest.ended:
        return newest if now - datetime.fromisoformat(newest.ended) < CARRY_ON_WITHIN else None
    return None


def note_sleep(s, before: tuple, after: tuple) -> bool:
    """before and after = (time.time(), time.monotonic()) of two ticks. Both must have jumped: the clock alone
    also jumps when it is corrected. True when a sleep was written into the session."""
    if min(after[0] - before[0], after[1] - before[1]) <= SLEPT_AFTER:
        return False
    s.slept = (s.slept or []) + [[datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")
                                  for t in (before[0], after[0])]]
    return True


class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", wt.LARGE_INTEGER), ("PerJobUserTimeLimit", wt.LARGE_INTEGER),
                ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", ctypes.c_ulonglong * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def end_children_with_this_process(say=print):
    """Put this process in a Windows job that kills all its members when the job's last handle closes, which
    is when this process ends, however it ends. Everything it starts from now on is a member. Children have
    their own hidden consoles, so closing the runner's window would otherwise leave them recording and sharing.
    Returns the job handle (never close it) or None; never fatal."""
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [ctypes.c_void_p, wt.LPCWSTR], wt.HANDLE
        k.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        k.SetInformationJobObject.restype = wt.BOOL
        k.AssignProcessToJobObject.argtypes, k.AssignProcessToJobObject.restype = [wt.HANDLE, wt.HANDLE], wt.BOOL
        k.GetCurrentProcess.argtypes, k.GetCurrentProcess.restype = [], wt.HANDLE
        k.CloseHandle.argtypes, k.CloseHandle.restype = [wt.HANDLE], wt.BOOL
        job = k.CreateJobObjectW(None, None)  # not inheritable
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not (k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))  # 9: extended limits
                and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
            error = ctypes.WinError(ctypes.get_last_error())
            k.CloseHandle(job)
            raise error
        return job
    except (AttributeError, OSError) as e:  # AttributeError: not Windows
        say(f"WARNING: closing this window may leave the recorders and share link running ({e})")
        return None


def set_execution_state(flags: int) -> int:
    return ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))


def keep_awake(on: bool, say=print) -> None:
    """Stop the PC sleeping or blanking the screen (call from the main thread). Never fatal."""
    try:
        ok = set_execution_state(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0))
    except (AttributeError, OSError):  # not Windows
        ok = 0
    if not ok:
        say("WARNING: could not keep the PC awake; check its sleep settings")


def _save(data: Path, s) -> None:
    """A state change that can't be written must not stop the recording or the report."""
    try:
        store.save(data, s)
    except OSError as e:
        print(f"WARNING: could not update session.json ({type(e).__name__}: {e})")


class Child:
    """A supervised child process and its restart bookkeeping."""

    def __init__(self, name, cmd, log_path, proc=None, log=None):
        self.name, self.cmd, self.log_path, self.proc, self.log = name, cmd, log_path, proc, log
        self.restarts = 0
        self.retry_at = None
        self.gave_up = False


def supervise(children, start, now, max_restarts=MAX_RESTARTS, backoff=5.0, say=print) -> None:
    """One supervision tick. A child that exited is reported with its exit code and log path, then
    restarted after a backoff (at most `max_restarts` times). `start(child)` -> (proc, log)."""
    for c in children:
        if c.gave_up:
            continue
        if c.retry_at is not None:
            if now >= c.retry_at:
                c.proc, c.log = start(c)
                c.retry_at = None
                say(f"{c.name} restarted (pid {c.proc.pid}, restart {c.restarts}/{max_restarts})")
            continue
        rc = c.proc.poll()
        if rc is None:
            continue
        say(f"{c.name} exited unexpectedly (rc {rc}); see the tail of {c.log_path}")
        if c.log:
            c.log.close()
        if c.restarts >= max_restarts:
            c.gave_up = True
            say(f"{c.name}: giving up after {max_restarts} restarts")
        else:
            c.restarts += 1
            c.retry_at = now + backoff * c.restarts


def any_alive(children) -> bool:
    return any(not c.gave_up and (c.retry_at is not None or c.proc.poll() is None) for c in children)


def _stop_children(children, grace: float = 150.0, say=print) -> None:
    # children exit on their own at until/STOP and the chat recorder then does a final full
    # pass, so give them time to finish before terminating
    t0 = time.monotonic()
    end = t0 + grace
    next_say = t0 + 10
    for c in children:
        c.retry_at = None  # no restarts while stopping
    while time.monotonic() < end:
        running = [c.name for c in children if not c.gave_up and c.proc.poll() is None]
        if not running:
            break
        if time.monotonic() >= next_say:
            say(f"waiting for {', '.join(running)} to finish... {time.monotonic() - t0:.0f} s")
            next_say += 10
        time.sleep(0.5)
    for c in children:
        if not c.gave_up and c.proc.poll() is None:
            c.proc.terminate()
    deadline = time.monotonic() + 10
    for c in children:
        if c.gave_up or c.proc is None:
            continue
        try:
            c.proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            c.proc.kill()
        if c.log:
            c.log.close()


def _run(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--until", default=None,
                    help="HH:MM (tomorrow if already past) or ISO with offset (default: 12 hours after this run starts)")
    ap.add_argument("--since", default=None, help="report start HH:MM or ISO (default: the session's start)")
    ap.add_argument("--data", default=None, help="data folder: raw/, reports/, rosters/ (default: the repo's data)")
    ap.add_argument("--session-id", default=None, help="record into this existing session")
    ap.add_argument("--seminar", default=None, help="seminar name (picks <data>/rosters/<name>.csv)")
    ap.add_argument("--loop", type=float, default=60.0, help="dashboard refresh seconds")
    ap.add_argument("--stop-file", default=None, help="default: <data>/STOP")
    ap.add_argument("--email", action="store_true", help="email the final report")
    ap.add_argument("--no-email", action="store_true", help="never email the final report")
    ap.add_argument("--to", default=None, help="comma-separated recipients (overrides config)")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--share", dest="share", action="store_true", default=True,
                    help="publish the dashboard via a Cloudflare quick tunnel (default)")
    ap.add_argument("--no-share", dest="share", action="store_false", help="no server, no tunnel")
    ap.add_argument("--share-port", type=int, default=0, help="local port of the shared page (default: a free one)")
    ap.add_argument("--share-after", type=float, default=60.0, help="minutes the link stays up after the stop")
    ap.add_argument("--cloudflared", default=None,
                    help="path to cloudflared (default: PATH, then %%USERPROFILE%%\\tools-bin)")
    args = ap.parse_args(argv)
    if not args.session_id and not (args.seminar or "").strip():
        ap.error("--seminar is required (unless --session-id is given)")
    now = datetime.now(IST)
    try:  # a mistyped time must fail before a session folder is made
        run_times(args.since, args.until, now.isoformat(), now)
    except ValueError as e:
        ap.error(f"bad --since or --until: {e}")

    # children run in the data folder, so every path handed to them is absolute
    data = Path(args.data or store.data_root()).resolve()
    stop = Path(args.stop_file).resolve() if args.stop_file else data / "STOP"
    args.raw, args.stop_file, args.python = str(data / "raw"), str(stop), sys.executable
    args.config = str(Path(args.config).resolve())
    if args.cloudflared and Path(args.cloudflared).is_file():
        args.cloudflared = str(Path(args.cloudflared).resolve())

    # checked before anything is touched: the STOP file may belong to the other run
    try:
        sessions = readable_sessions(data)
    except OSError as e:
        print(f"not starting: {e}", file=sys.stderr)
        return 3
    other = busy(sessions, args.session_id, now)
    if other:
        print(f"already recording {other.seminar} (session {other.id}); stop it with tools\\stop_session.ps1",
              file=sys.stderr)
        return 3
    if args.session_id:
        try:
            session = store.load(data, args.session_id)
        except ValueError:
            session = None
        if session is None or session.legacy:  # an old date folder has no session.json to keep state in
            print(f"no session to record into: {args.session_id}", file=sys.stderr)
            return 2
        args.seminar = args.seminar or session.seminar
        if not args.seminar.strip():
            print(f"session {args.session_id} has no seminar name; give --seminar", file=sys.stderr)
            return 2
    else:
        session = resumable(sessions, args.seminar, now)
        if session is None or not store.raw_dir(data, session.id).is_dir():  # or deleted meanwhile
            session = store.create(data, args.seminar, now)

    session.until = args.until  # as typed: the page warns before it
    tz = zone(session.utc_offset_min)
    since, end = run_times(args.since, args.until, session.started, datetime.now(tz))
    args.session_id, args.since, args.until = session.id, since.isoformat(), end.isoformat()
    interrupted = threading.Event()
    # repeated Ctrl+C must never abort the shutdown or the final report
    signal.signal(signal.SIGINT, lambda *_: interrupted.set())

    # before the pid is saved: from then on a STOP file is a real request to stop this run
    if stop.exists():
        stop.unlink()
        print(f"removed stale {stop}")
    me = psutil.Process()
    session.runner_pid, session.runner_created = me.pid, me.create_time()
    session.state, session.ended = "recording", None
    session.launched = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.save(data, session)

    log_dir = store.raw_dir(data, session.id) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    print(f"session {session.id} -> {log_dir.parent}")

    keep_awake(True)
    share = Share()
    try:
        children: list[Child] = []
        for name, cmd in child_commands(args):
            log_path = log_dir / f"{name}.log"
            proc, log = _spawn(cmd, log_path, data)
            children.append(Child(name, cmd, log_path, proc, log))
            print(f"started {name} (pid {proc.pid}) -> {log_path}")
        return _session(args, data, session, end, stop, log_dir, children, interrupted, share)
    finally:
        share.close()
        keep_awake(False)


def _session(args, data, session, end, stop, log_dir, children, interrupted, share) -> int:
    reason = "until time reached"
    try:  # a runner that was killed leaves its dead link behind; no live one shares this folder
        (log_dir.parent / "share_url.txt").unlink(missing_ok=True)
    except OSError:
        pass
    if args.share:
        share.start(args, log_dir.parent, log_dir, interrupted)
    print(f"running until {end:%H:%M} {zone_label(end.tzinfo)}; stop with stop_session.ps1 or Ctrl+C")
    ticked, noted = (time.time(), time.monotonic()), set()
    while datetime.now(IST) < end:
        if interrupted.is_set():
            reason = "Ctrl+C"
            break
        if stop.exists():
            reason = "STOP file"
            break
        share.lost()
        supervise(children, lambda c: _spawn(c.cmd, c.log_path, Path(args.raw).parent), time.monotonic())
        for c in children:
            if c.gave_up and c.name not in noted:  # an earlier run's entry stays until this one has its own
                noted.add(c.name)
                session.gave_up = {**(session.gave_up or {}),
                                   c.name: datetime.now(timezone.utc).isoformat(timespec="seconds")}
                _save(data, session)
        if not any_alive(children):
            reason = "all children exited"
            break
        time.sleep(1.0)
        before, ticked = ticked, (time.time(), time.monotonic())
        if note_sleep(session, before, ticked):
            _save(data, session)
    print(f"stopping: {reason}")
    session.state, session.ended = "finishing", datetime.now(timezone.utc).isoformat(timespec="seconds")
    _save(data, session)
    if reason == "Ctrl+C":  # every child honours the STOP file; further Ctrl+C is ignored
        stop.parent.mkdir(parents=True, exist_ok=True)
        stop.write_text("stop requested by session.py Ctrl+C\n")
        print("stop requested; letting the recorders finish (further Ctrl+C is ignored)")
    _stop_children(children)
    stopped_at = datetime.now(IST)
    # the STOP file that ended the session is consumed; a NEW one now closes the share
    try:
        stop.unlink()
    except OSError:
        pass

    print("writing final report (live_dashboard.py --final)")
    rc = 1
    try:
        with open(log_dir / "final.log", "a", encoding="utf-8") as log:
            rc = subprocess.run(final_command(args), stdout=log, stderr=subprocess.STDOUT,
                                **child_options(data)).returncode
    except Exception as e:
        print(f"final report could not run: {type(e).__name__}: {e}")
    if rc != 0:
        print(f"final report failed (exit {rc}); see {log_dir / 'final.log'}")
    session.state = "done" if rc == 0 else "failed"
    _save(data, session)
    if share.url:
        print(f"share link: {share.url}")
        interrupted.clear()  # Ctrl+C during the final report was ignored; a new one now closes the share
        _hold_share(args, share, log_dir, stop, interrupted, stopped_at)
    return 0


def _hold_share(args, share, log_dir, stop, interrupted, stopped_at) -> None:
    report = newest_report(Path(args.raw).parent / "reports" / log_dir.parent.name)
    if report:
        share.set_target(share.pointer, report)
    deadline = share_deadline(stopped_at, args.share_after)
    print(f"share link stays up until {deadline:%H:%M} IST (run stop_session.ps1 or Ctrl+C to close it early)")
    while datetime.now(IST) < deadline:
        if share.lost():
            break
        if interrupted.is_set():
            print("Ctrl+C: closing share")
            break
        if stop.exists():
            print("STOP file: closing share")
            stop.unlink(missing_ok=True)
            break
        time.sleep(1.0)
    share.close()
    print("share link closed")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a seminar name the console can't show must not crash the run
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return _run(argv)
    except KeyboardInterrupt:  # only possible before the handler is installed
        print("stopped by Ctrl+C")
        return 0


if __name__ == "__main__":
    end_children_with_this_process()  # here only: a caller of main() must not be put in the job
    raise SystemExit(main())
