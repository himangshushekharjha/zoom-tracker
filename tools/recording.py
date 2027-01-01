"""Start, stop and watch a recording for the local web page.

The runner (session.py) is a process of its own: it goes on when the server closes, and a new Recorder finds it
again through session.json. `root` is the data folder.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import session  # noqa: E402
import session_store as store  # noqa: E402
from rawnames import good_read, meeting_only, meeting_rows, parse_rooms, read_times  # noqa: E402
from session_store import Session  # noqa: E402
from timeutil import parse_until, zone  # noqa: E402

START_TIMEOUT = 60.0       # s for the runner to show its pid; a slow PC takes tens of seconds
ALERT_AFTER = 120.0        # s without a good read of the Participants list
ROOMS_STALE_AFTER = 120.0  # s
CHAT_AFTER = 300.0         # s with the chat closed
NUMBERS_OLD_AFTER = 180.0  # s without a new live.json
STOPS_SOON = 300.0         # s before the stop time
LIVE_STATES = ("recording", "finishing")
STOPPED = "Recording has stopped. Press Stop, then Start again."
LIST_CLOSED = "Not recording: the Participants list can't be seen. Open it in Zoom and scroll it to the top."
UNREADABLE = "Not recording: Zoom can't be read. Check that Zoom is open and not minimised."
BREAKOUT_TIP = "Breakout rooms seem to be open. In Zoom, open Breakout Rooms and expand every room."
SLOW = "Zoom is slow to read. Still trying."
MINIMISED = "Not recording: Zoom is minimised. Bring its window back; it can sit behind other windows."
ENDED = "The meeting seems to have ended. Press Stop to get your report."
HIDDEN = "Zoom's list is open but hides people. Clear its search box and open the 'Joined' section."
HALF_READ = ("Zoom shows {} people but only {} can be read. Clear its search box, or make the Participants window "
             "taller.")
LIST_GAVE_UP = "Names stopped being recorded at {}. Press Stop, then Start again."
CHAT_STOPPED = "Chat stopped recording at {}."
CHAT_GAVE_UP = "Chat stopped recording at {}. Everything else is still recorded."
CHAT_CLOSED = "Chat is not being recorded. Open Chat in Zoom."
ROOMS_CLOSED = ("Some breakout rooms are closed up. In the Breakout Rooms window, click the arrow next to each room.")
OLD_NUMBERS = "Numbers are from {}. Recording goes on."


class Busy(RuntimeError):
    """Something is already recording (or building this report)."""


# ---- reading the recordings -------------------------------------------------------------------------

class _Tail:
    """What has been seen in a .jsonl that only grows; each look reads just the new whole lines."""

    def __init__(self, since: datetime | None = None):
        self.since = since     # when this run began: the people counts are its own
        self.offset = 0
        self.newest = None     # (time, record)
        self.before = None     # the one before it
        self.last_good = None  # (end of the read, record): the whole list was read
        self.count = 0         # people in the latest "ok" read
        self.highest = 0

    def take(self, line: bytes) -> None:
        try:
            record = json.loads(line)
            at = datetime.fromisoformat(record["ts"])
            if at.utcoffset() is None:
                return
        except (ValueError, KeyError, TypeError):
            return
        self.before, self.newest = self.newest, (at, record)
        if record.get("status") == "ok" and (self.since is None or at >= self.since):
            if good_read(record):
                self.last_good = (read_times(record)[1], record)
            expected, items = record.get("expected"), record.get("items")
            # the header count: a read that missed rows must not look like people leaving
            rows, joined, _ = meeting_rows(items or [])  # not the waiting room
            if joined is not None:
                expected = joined
            if isinstance(expected, int) or rows:  # not an empty list of some other window
                self.count = expected if isinstance(expected, int) else len(rows)
            self.highest = max(self.highest, self.count)


_tails: dict[tuple, _Tail] = {}
_tails_lock = threading.Lock()


def _tail(path: Path, since: datetime | None = None) -> _Tail:
    with _tails_lock:
        tail = _tails.get((path, since)) or _Tail(since)
        try:
            with path.open("rb") as f:
                if f.seek(0, 2) < tail.offset:  # not the file that was read before
                    tail = _Tail(since)
                f.seek(tail.offset)
                new = f.read()
        except FileNotFoundError:
            return _Tail()
        whole = new[:new.rfind(b"\n") + 1]  # a line still being written is left for next time
        for line in whole.splitlines():
            tail.take(line)
        tail.offset += len(whole)
        _tails[path, since] = tail
        return tail


def _this_run(gave_up: dict | None, started: datetime) -> dict:
    """The parts that gave up since `started`: what an earlier run of a session lost says nothing about now."""
    return {part: at for part, at in (gave_up or {}).items() if datetime.fromisoformat(at) >= started}


def health(session_dir: Path, started: datetime, now: datetime, tz=timezone.utc, gave_up=None) -> dict:
    """{"last_good", "alert", "tip"} from the recorder's files: at most one message, the most serious. An alert
    means names are not being recorded. Whether the runner lives is the caller's check. started = when this run
    of the recording began; gave_up = {part: when} from session.json."""
    panel = _tail(session_dir / "panel.jsonl", started)
    good = _tail(session_dir / "panel.jsonl").last_good
    gave_up = _this_run(gave_up, started)
    alert = tip = None
    if "record_raw" in gave_up:  # its last reading says nothing about now
        alert = LIST_GAVE_UP.format(_hhmm(gave_up["record_raw"], tz))
    elif (now - max(good[0] if good else started, started)).total_seconds() > ALERT_AFTER:
        alert = _why_not_read(panel, started)
        if not alert:  # slow: what can be fixed still gets said
            stopped = gave_up.get("record_chat")  # "everything else is recorded" would be untrue now
            tip = _to_fix(session_dir, started, now, gave_up) or (
                f"{CHAT_STOPPED.format(_hhmm(stopped, tz))} {SLOW}" if stopped else SLOW)
    if not alert and not tip:
        tip = _other_problem(session_dir, panel, started, now, tz, gave_up)
    return {"last_good": good[1]["ts"] if good else None, "alert": alert, "tip": tip}


def _hhmm(when, tz) -> str:
    if isinstance(when, str):
        when = datetime.fromisoformat(when)
    return f"{when.astimezone(tz):%H:%M}"


def _why_not_read(panel: _Tail, started: datetime) -> str | None:
    """The reason, after two minutes without the list. Only when the last two reads both failed: one failed read
    is normal, and on a slow PC the next one may take a minute."""
    last = [r for r in (panel.before, panel.newest) if r and r[0] >= started]
    if len(last) < 2 or any(good_read(record) for _, record in last):
        return None
    record = last[-1][1]
    status = record.get("status")
    if record.get("zoom") == "ended":
        return ENDED
    if record.get("zoom") == "minimised":
        return MINIMISED
    if status == "no_list":
        return LIST_CLOSED
    if status == "panel_collapsed":
        return HIDDEN
    record = meeting_only(record)
    if status == "ok" and isinstance(record.get("expected"), int):
        return HALF_READ.format(record["expected"], len(record.get("items") or []))
    return UNREADABLE


def _to_fix(session_dir: Path, started: datetime, now: datetime, gave_up: dict) -> str | None:
    """Breakout rooms closed up, then chat closed: what the user can put right."""
    rooms = _tail(session_dir / "rooms.jsonl")
    fresh = rooms.newest and (now - rooms.newest[0]).total_seconds() <= ROOMS_STALE_AFTER
    if fresh and rooms.before and _closed_up(rooms.newest[1]) and _closed_up(rooms.before[1]):
        return ROOMS_CLOSED
    if "record_chat" in gave_up:
        return None
    chat = _json(session_dir / "chat_state.json")
    try:
        if datetime.fromisoformat(chat["checked"]) >= started:
            closed = max(datetime.fromisoformat(chat["closed_since"]), started)
            if (now - closed).total_seconds() >= CHAT_AFTER:
                return CHAT_CLOSED
    except (KeyError, TypeError, ValueError):
        pass
    return None


def _other_problem(session_dir: Path, panel: _Tail, started: datetime, now: datetime, tz, gave_up: dict):
    """The message while the list is read well, or None."""
    if said := _to_fix(session_dir, started, now, gave_up):
        return said
    try:
        updated = datetime.fromisoformat(_json(session_dir / "live.json")["updated"])
        # numbers from before a break get the same few minutes to be replaced
        if (now - max(updated, started)).total_seconds() > NUMBERS_OLD_AFTER:
            return OLD_NUMBERS.format(_hhmm(updated, tz))
    except (KeyError, TypeError, ValueError):
        pass
    if panel.count < panel.highest / 2:
        rooms = _tail(session_dir / "rooms.jsonl").newest
        if (not rooms or (now - rooms[0]).total_seconds() > ROOMS_STALE_AFTER
                or rooms[1].get("status") == "window_closed"):
            return BREAKOUT_TIP
    if "record_chat" in gave_up:
        return CHAT_GAVE_UP.format(_hhmm(gave_up["record_chat"], tz))
    return None


def _closed_up(record: dict) -> bool:
    """A room with people in it and none of their names: it is not expanded."""
    if record.get("status") != "ok":
        return False
    found = parse_rooms(record.get("nodes")) or record.get("rooms") or []
    return any(room["count"] and not room["members"] for room in found)


def _json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _stops_soon(until: str | None, began: datetime, now: datetime) -> str | None:
    """"Stops at 21:30." in the last five minutes before the stop time. began is in the session's zone."""
    try:
        end = parse_until(until, began) if until else None
    except ValueError:
        return None
    if end and 0 < (end - now).total_seconds() <= STOPS_SOON:
        return f"Stops at {end.astimezone(began.tzinfo):%H:%M}."
    return None


def gave_up_lines(gave_up: dict | None, tz, rest_recorded: bool = True) -> list:
    """What a finished recording says about the parts that gave up. The live page part loses nothing."""
    gave_up, said = gave_up or {}, []
    if "record_raw" in gave_up:
        said.append(f"The Participants list stopped recording at {_hhmm(gave_up['record_raw'], tz)}.")
    if "record_chat" in gave_up:
        rest = " Everything else was recorded." if rest_recorded and not said else ""
        said.append(f"Chat stopped recording at {_hhmm(gave_up['record_chat'], tz)}.{rest}")
    return said


def last_read(session_dir: Path) -> datetime | None:
    """When the Participants list was last looked at, well or not."""
    newest = _tail(session_dir / "panel.jsonl").newest
    return newest[0] if newest else None


def live_json(root: Path, sid: str, state: str) -> Path:
    """The live.json to read: a finished session's is beside its report."""
    path = store.report_dir(root, sid) / "live.json"
    if state != "done" or not path.exists():
        path = store.raw_dir(root, sid) / "live.json"
    return path


def _counts(root: Path, sid: str, state: str) -> dict:
    """here_now, joined and not_joined from live.json. With a class list, joined and not_joined are the
    dashboard's counts of the people on it; without one, joined counts Zoom names and not_joined is unknown."""
    try:
        live = json.loads(live_json(root, sid, state).read_text(encoding="utf-8"))
        here = live["here_now"]
        names = sum(1 for p in live["zoom_people"] if p["joined"])
    except (OSError, ValueError, KeyError, TypeError):
        return {"here_now": None, "joined": None, "not_joined": None}
    try:
        joined, total = live["listed"]["joined"], live["listed"]["total"]
        return {"here_now": here, "joined": joined, "not_joined": total - joined}
    except (KeyError, TypeError):  # no class list, or written before the counts were
        return {"here_now": here, "joined": names, "not_joined": None}


# ---- the recorder -----------------------------------------------------------------------------------

def _running(s: Session, now: datetime) -> bool:
    """Its runner is alive, or it is just starting."""
    return session.busy([s], None, now) is not None


def _last_line(path: Path, start: int) -> str:
    """The last thing written from byte `start` on."""
    try:
        lines = path.read_bytes()[start:].decode("utf-8", "replace").split("\n")
    except OSError:
        return ""
    # "--- ..." heads each run in a log
    return next((x.strip() for x in reversed(lines) if x.strip() and not x.startswith("--- ")), "")


class Recorder:
    def __init__(self, root: Path, python: str = sys.executable, runner: Path = TOOLS / "session.py"):
        self.root, self.python, self.runner = Path(root).resolve(), python, Path(runner).resolve()
        self._lock = threading.Lock()
        self._procs = []        # runners and report builds this object started
        self._building = set()  # session ids whose report is being built

    def _keep(self, proc) -> None:
        self._procs = [p for p in self._procs if p.poll() is None] + [proc]

    def _load(self, sid: str) -> Session:
        s = store.load(self.root, sid)
        if s is None:
            raise ValueError(f"no such session: {sid}")
        return s

    def _current(self, s: Session, now: datetime) -> tuple[Session, bool]:
        """(session, running). A runner can finish between reading session.json and looking for its process,
        so one that seems gone is read again."""
        if s.state in LIVE_STATES and not _running(s, now):
            s = self._load(s.id)
        return s, _running(s, now)

    def start(self, seminar: str, until: str | None) -> Session:
        """Record. A recording of this seminar that was cut off, or ended within the hour, is carried on, so that it
        gets one report."""
        if not seminar.strip():
            raise ValueError("a seminar name is needed")
        now = datetime.now().astimezone()  # the PC's own zone
        if until:
            parse_until(until, now)        # ValueError for a time that can't be read
        with self._lock:
            try:
                sessions = session.readable_sessions(self.root)
            except OSError as e:
                raise Busy(str(e)) from e
            other = session.busy(sessions, None, now)
            if other:
                raise Busy(f"already recording {other.seminar}")
            last = session.resumable(sessions, seminar, now)
            if last and last.id not in self._building and store.raw_dir(self.root, last.id).is_dir():
                return self._carry_on(last, until, now)
            s = store.create(self.root, seminar, now)
            s.until = until
            store.save(self.root, s)
            return self._launch(s)

    def _carry_on(self, s: Session, until: str | None, now: datetime) -> Session:
        before = replace(s)
        s.state, s.ended, s.until = "recording", None, until
        s.runner_pid = s.runner_created = None  # the dead one's: the new runner is waited for
        s.launched = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        store.save(self.root, s)
        return self._launch(s, before)

    def _launch(self, s: Session, before: Session | None = None) -> Session:
        """`before`: the session as it was, to put back if this one carried on can't be started."""
        folder = store.raw_dir(self.root, s.id)
        log_path = folder / "logs" / "runner.log"
        log_path.parent.mkdir(exist_ok=True)
        command = [self.python, "-u", str(self.runner), "--data", str(self.root), "--session-id", s.id,
                   "--no-share", "--no-email"]
        if s.until:
            command += ["--until", s.until]
        logged = log_path.stat().st_size if log_path.exists() else 0
        proc, problem = None, ""
        try:
            with open(log_path, "a", encoding="utf-8") as log:
                proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                        **session.child_options(self.root))
        except OSError as e:
            problem = str(e)
        deadline = time.monotonic() + START_TIMEOUT
        while proc:
            exited = proc.poll() is not None  # looked at first: a quick runner may have saved its pid and gone
            try:
                claimed = self._load(s.id)
            except OSError:
                claimed = None
            if claimed and claimed.runner_pid:
                self._keep(proc)
                return claimed
            if exited or time.monotonic() > deadline:
                break
            time.sleep(0.05)
        if proc:  # ended before it is called failed, so that it cannot start recording later
            proc.kill()
            proc.wait(timeout=10)
        if before:
            s = before  # still cut off: it keeps its recording and "Finish the report"
        else:
            s = self._load(s.id)
            s.state, s.ended = "failed", datetime.now(timezone.utc).isoformat(timespec="seconds")
        session._save(self.root, s)
        said = problem or _last_line(log_path, logged) or "the recorder did not start"
        raise (Busy if proc and proc.returncode == 3 else RuntimeError)(said)

    def stop(self, sid: str) -> None:
        """Ask the recording to stop, if `sid` is it. There is one stop file, <data>/STOP, for the page's sessions,
        the command line's and tools\\stop_session.ps1: only one recording runs at a time."""
        deadline = time.monotonic() + START_TIMEOUT
        try:
            s = self._load(sid)
            # a runner removes a left-over STOP before it saves its pid: one written earlier would be lost
            while s.state == "recording" and s.runner_pid is None and _running(s, datetime.now(timezone.utc)):
                if time.monotonic() > deadline:
                    raise RuntimeError("the recording is still starting; press Stop again")
                time.sleep(0.05)
                s = self._load(sid)
            if s.state != "recording" or not store.runner_alive(s):
                return
        except OSError:  # unreadable: failing to stop is worse than a stray STOP file
            pass
        (self.root / "STOP").write_text("stop requested\n", encoding="utf-8")

    def building(self, sid: str | None = None) -> bool:
        """Is this session's report (any report, without `sid`) being built by finish()?"""
        return sid in self._building if sid else bool(self._building)  # no lock: start() holds it for seconds

    def active(self) -> Session | None:
        """The session being recorded or finished. OSError if a session cannot be read: it may be that one."""
        now = datetime.now(timezone.utc)
        for s in session.readable_sessions(self.root):
            try:
                s, running = self._current(s, now)
            except ValueError:  # deleted since it was listed
                continue
            if running and s.state in LIVE_STATES:
                return s
        return None

    def interrupted(self) -> list[Session]:
        """Sessions cut off before their report was built, newest first. OSError as for active()."""
        now = datetime.now(timezone.utc)
        found = []
        for s in session.readable_sessions(self.root):
            if s.legacy or s.id in self._building:
                continue
            try:
                s, running = self._current(s, now)
            except ValueError:  # deleted since it was listed
                continue
            if not running and s.state in LIVE_STATES:
                found.append(s)
        return found

    def finish(self, sid: str, seminar: str | None = None) -> None:
        """Build the report in the background. The session then says "done" or "failed"."""
        with self._lock:
            if sid in self._building:
                raise Busy("this report is already being built")
            s = self._load(sid)
            if s.state in LIVE_STATES and _running(s, datetime.now(timezone.utc)):
                raise Busy(f"still recording {s.seminar}")
            name = (seminar or s.seminar).strip()
            if not name:
                raise ValueError("a seminar name is needed")
            logs = store.raw_dir(self.root, sid) / "logs"
            logs.mkdir(exist_ok=True)
            with open(logs / "final.log", "a", encoding="utf-8") as log:
                proc = subprocess.Popen(
                    [self.python, "-u", str(self.runner.with_name("live_dashboard.py")), "--final",
                     "--session", sid, "--raw", str(self.root / "raw"), "--no-email", "--seminar", name],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    **session.child_options(self.root))
            self._keep(proc)
            self._building.add(sid)
            # on disk, so that the command line doesn't carry it on meanwhile. A live runner (one still sharing its
            # link) stops that by itself, and its state is its own to write.
            if not store.runner_alive(s):
                s.state = "finishing"
                session._save(self.root, s)
        threading.Thread(target=self._built, args=(sid, name, proc), daemon=True).start()

    def _built(self, sid: str, seminar: str, proc) -> None:
        code = proc.wait()
        with self._lock:
            try:
                s = self._load(sid)
                if not store.runner_alive(s) or s.state not in LIVE_STATES:  # not resumed from the command line
                    last = _tail(store.raw_dir(self.root, sid) / "panel.jsonl").newest
                    s.state = "done" if code == 0 else "failed"
                    s.seminar, s.ended = seminar, s.ended or (last[1]["ts"] if last else s.started)
                    session._save(self.root, s)
            except (OSError, ValueError) as e:  # it stays as it was, so it can be finished again
                print(f"WARNING: could not update session {sid} ({type(e).__name__}: {e})")
            finally:
                self._building.discard(sid)

    def status(self, sid: str, now: datetime) -> dict:
        building = sid in self._building  # looked at before the load: the state is saved before this clears
        s, running = self._current(self._load(sid), now)
        folder = store.raw_dir(self.root, sid)
        started = datetime.fromisoformat(s.started)
        run_began = datetime.fromisoformat(s.launched or s.started)
        tz = zone(s.utc_offset_min)
        watched = health(folder, run_began, now, tz, s.gave_up)
        alert = tip = stops = None
        if not building and s.state in LIVE_STATES:
            if not running:
                alert = STOPPED
            elif s.state == "recording":  # no reads are due while finishing
                alert, tip = watched["alert"], watched["tip"]
                stops = _stops_soon(s.until, run_began.astimezone(tz), now)
        if s.ended:
            end = datetime.fromisoformat(s.ended)
        else:
            last = _tail(folder / "panel.jsonl").newest
            end = last[0] if not running and last else now
        state = "finishing" if building else s.state
        # the runner is stopping, so the chat's last reading may still be under way: it needs the meeting
        newest = _tail(folder / "panel.jsonl", run_began).newest
        keep_open = bool(state == "finishing" and not building and running
                         and "record_chat" not in _this_run(s.gave_up, run_began)
                         and not (newest and newest[1].get("zoom") == "ended"))
        if state == "recording" and s.runner_pid is None and running:
            state = "starting"
        return {"id": s.id, "seminar": s.seminar, "state": state,
                "elapsed_s": max(0, int((end - started).total_seconds())), **_counts(self.root, sid, state),
                "last_good": watched["last_good"], "alert": alert, "tip": tip, "stops": stops, "until": s.until,
                "keep_open": keep_open}
