"""The local server behind the web page. 127.0.0.1 only; `root` is the data folder.

The machine holds real people's names and any website open in the browser can try to reach this port, so every
request passes one gate (Handler._handle) before it is routed, and no path from a request reaches the file system.
The page and everything it asks for sit under a folder made up at each start (App.base).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets
import socketserver
import sys
import threading
import time
import traceback
import unicodedata
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import parse_qs

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import attendance  # noqa: E402
import class_list  # noqa: E402
import recording  # noqa: E402
import session  # noqa: E402
import roster as rostermod  # noqa: E402
import session_store as store  # noqa: E402
from timeutil import zone  # noqa: E402

MAX_BODY = 8 * 1024 * 1024
MAX_SEMINAR = 100
MAX_ZOOM_NAME = 300
UNREAD_CHOICES = ("Your saved choices can't be read, so they aren't used. A new choice starts afresh and keeps the old "
                  "file beside the class list.")
WATCH_EVERY = 2.0  # s between looks at whether the Zoom check must pause
JUST_STOPPED = timedelta(hours=1)  # how long a recording that stopped by itself is worth carrying on
PAGE_FILES = {"/": ("index.html", "text/html"), "/app.css": ("app.css", "text/css"),
              "/app.js": ("app.js", "text/javascript")}
PAGE_CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
# the report's scripts attach their own handlers, so handlers written into the HTML can be refused
REPORT_CSP = ("default-src 'none'; script-src 'unsafe-inline'; script-src-attr 'none'; style-src 'unsafe-inline'; "
              "img-src data: blob:; base-uri 'none'; form-action 'none'")
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_SID = r"\d{4}-\d{2}-\d{2}[a-z0-9-]{0,100}"
_CLOCK_RE = re.compile(r"([01]?\d|2[0-3]):[0-5]\d", re.ASCII)
_REPORT_RE = re.compile(rf"/report/({_SID})/(html|xlsx|live|email)", re.ASCII)
NOT_LET_IN = "Open Zoom Tracker from its icon."
WENT_WRONG = "Something went wrong. Details are in the log."
TRY_AGAIN = "Zoom Tracker is busy saving. Trying again."


class Refused(Exception):
    """An answer with an error status; the message is shown to the user."""

    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status, self.body = status, {"error": message, **extra}


# ---- what a request may contain -----------------------------------------------------------------------

def _text(body: dict, key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str):
        raise Refused(400, f"'{key}' is missing.")
    return value


def _seminar(value) -> str:
    """A seminar name fit for a file, a log and a command line."""
    name = " ".join(value.split()) if isinstance(value, str) else ""
    if not name:
        raise Refused(400, "Type the seminar name.")
    if len(name) > MAX_SEMINAR:
        raise Refused(400, f"The seminar name is longer than {MAX_SEMINAR} characters.")
    if name.startswith("-") or any(unicodedata.category(c) in ("Cc", "Cs") for c in name):
        raise Refused(400, "The seminar name can't start with '-' or contain control characters.")
    return name


def _id(body: dict) -> str:
    sid = _text(body, "id")
    if not re.fullmatch(_SID, sid, re.ASCII):
        raise Refused(400, "That recording doesn't exist.")
    return sid


def _session(app: "App", sid: str):
    try:
        s = store.load(app.root, sid)
    except OSError:
        raise Refused(503, TRY_AGAIN, retry=True) from None
    if s is None:
        raise Refused(400, "That recording doesn't exist.")
    return s


def _zoom_name(value) -> str:
    """A name as Zoom showed it. It is kept as it is: choices are looked up by it."""
    if not (isinstance(value, str) and value.strip() and len(value) <= MAX_ZOOM_NAME
            and not any(unicodedata.category(c) in ("Cc", "Cs") for c in value)):
        raise Refused(400, "That name can't be used.")
    return value


# ---- what the page is told ----------------------------------------------------------------------------

def _summary(s, state: str) -> dict:
    local = datetime.fromisoformat(s.started).astimezone(zone(s.utc_offset_min))
    return {"id": s.id, "seminar": s.seminar, "date": f"{local:%Y-%m-%d}", "time": f"{local:%H:%M}", "state": state}


def _settings_names(settings: dict) -> dict:
    names = settings.get("names")
    return names if isinstance(names, dict) else {}


def _seminar_names(app: "App", sessions: list) -> list:
    """Names from the recordings, newest first, then class lists never recorded. A list's file name is only its
    slug, so the name typed when it was saved is kept in settings.json."""
    found = {}
    for s in sessions:
        if s.seminar.strip():
            found.setdefault(store.seminar_slug(s.seminar), s.seminar)
    typed = _settings_names(store.read_settings(app.root))
    for path in sorted((app.root / "rosters").glob("*.csv")):
        if not path.name.endswith(".bak.csv") and path.stem not in found:
            name = typed.get(path.stem)
            found[path.stem] = name if isinstance(name, str) else path.stem
    return list(found.values())


def _active_status(app) -> dict | None:
    active = app.recorder.active()
    if not active:
        return None
    try:
        return app.recorder.status(active.id, datetime.now(timezone.utc))
    except ValueError:
        if store.load(app.root, active.id):
            raise
        return None  # deleted since it was found


def _failed_start(root: Path, s) -> bool:
    """Nothing was recorded: there is nothing to build, open or show."""
    return s.state == "failed" and not (store.raw_dir(root, s.id) / "panel.jsonl").exists()


def _stopped_by_itself(app, interrupted: list, sessions: list):
    """The last recording, if it was cut off a short while ago without Stop (which would have left it "finishing")."""
    newest = next((s for s in sessions if not _failed_start(app.root, s)), None)
    if not newest or newest.state != "recording" or newest.id not in {s.id for s in interrupted}:
        return None
    last = recording.last_read(store.raw_dir(app.root, newest.id)) or datetime.fromisoformat(newest.started)
    return newest if datetime.now(timezone.utc) - last < JUST_STOPPED else None


def _carries_on(app, sessions: list, seminar: str) -> bool:
    found = session.resumable(sessions, seminar, datetime.now(timezone.utc))
    return bool(found) and not app.recorder.building(found.id)


def _notes(app, s) -> list:
    """What wasn't recorded (worked out when the report was built) and what gave up."""
    path = store.report_dir(app.root, s.id) / "live.json"
    try:
        stamp = _stamp(path)
        kept = app.notes.get(s.id)  # the page asks every few seconds
        if not kept or kept[0] != stamp:
            lines = []
            if stamp:
                live = json.loads(store._retry(lambda: path.read_text(encoding="utf-8")))
                lines = [str(x) for x in live.get("not_recorded") or []]
            app.notes[s.id] = kept = stamp, lines
        lines = kept[1]
    except (OSError, ValueError, AttributeError, TypeError):
        lines = []
    return lines + recording.gave_up_lines(s.gave_up, zone(s.utc_offset_min), rest_recorded=not lines)


def get_state(app, query, body):
    try:
        active = _active_status(app)
        sessions = session.readable_sessions(app.root)
        interrupted = app.recorder.interrupted()
        stopped = None if active else _stopped_by_itself(app, interrupted, sessions)
        # the name box is filled from this: the alert's "carry on" must start the recording it is about
        named = stopped or next((s for s in sessions if s.seminar.strip()), None)
        asked = " ".join(query.get("seminar", [""])[0].split())[:MAX_SEMINAR]
        return {
            # the name that was asked about, if Start would carry that seminar on
            "carries": asked if asked and not active and _carries_on(app, sessions, asked) else None,
            "zoom": app.checker.latest(),
            "active": active,
            "stopped": stopped is not None,
            "seminars": _seminar_names(app, sessions),
            "last_seminar": named.seminar if named else None,
        }
    except OSError:  # a session.json is briefly locked: not the same as "not recording"
        raise Refused(503, TRY_AGAIN, retry=True) from None


def get_sessions(app, query, body):
    try:
        sessions = session.readable_sessions(app.root)
        interrupted = {s.id for s in app.recorder.interrupted()}
    except OSError:
        raise Refused(503, TRY_AGAIN, retry=True) from None
    found = []
    for s in sessions:
        if not store.raw_dir(app.root, s.id).exists():  # deleted since it was listed
            continue
        state = "finishing" if app.recorder.building(s.id) else "interrupted" if s.id in interrupted else s.state
        if state == "failed" and _failed_start(app.root, s):
            continue
        files = {kind: _report_file(app.root, s.id, kind) is not None for kind in ("html", "xlsx", "live", "email")}
        notes = [] if state in recording.LIVE_STATES else _notes(app, s)
        found.append({**_summary(s, state), "files": files, "notes": notes})
    return {"sessions": found}


def _report_file(root: Path, sid: str, kind: str) -> Path | None:
    reports = store.report_dir(root, sid)
    if kind == "live":
        path = store.raw_dir(root, sid) / "dashboard.html"
        return path if path.is_file() else None
    if kind == "html":
        latest = reports / "report.html"  # rewritten by every build
        if latest.is_file():
            return latest
    found = []
    email = kind == "email"
    for p in reports.glob("report-*-email.html" if email else f"report-*.{kind}"):
        if email or not p.name.endswith("-email.html"):
            try:
                # the email copy goes by the date in its name ("-final" sorts after a time): files get touched
                found.append((0 if email else p.stat().st_mtime, p.name, p))
            except FileNotFoundError:  # deleted since it was listed
                pass
    return max(found)[2] if found else None


# ---- class lists --------------------------------------------------------------------------------------

def get_class_list(app, query, body):
    seminar = _seminar(query.get("seminar", [""])[0])
    return {"seminar": seminar, "rows": class_list.read(app.root, seminar)}


def post_preview(app, query, body):
    if "data_b64" in body:
        try:
            data = base64.b64decode(_text(body, "data_b64"), validate=True)
        except ValueError:
            raise Refused(400, "The file didn't arrive whole. Choose it again.") from None
        parsed = class_list.parse_file(_text(body, "filename"), data)
    else:
        parsed = class_list.parse_text(_text(body, "text"))
    return {"rows": parsed.rows, "columns": sorted(parsed.columns), "duplicates": parsed.duplicates,
            "skipped": parsed.skipped}


def post_class_list(app, query, body):
    seminar = _seminar(body.get("seminar"))
    rows, columns = body.get("rows"), body.get("columns")
    if not (isinstance(rows, list) and len(rows) <= class_list.MAX_ROWS and all(isinstance(r, dict) for r in rows)):
        raise Refused(400, f"'rows' must be a list of up to {class_list.MAX_ROWS} people.")
    if not (isinstance(columns, list) and all(c in class_list.COLUMNS for c in columns)):
        raise Refused(400, "'columns' is not a list of class-list columns.")
    saved = class_list.save(app.root, seminar, rows, set(columns))
    with app.lock:
        try:  # only the name to show: the list itself is saved
            settings = store.read_settings(app.root)
            settings["names"] = {**_settings_names(settings), store.seminar_slug(seminar): seminar}
            store.write_settings(app.root, settings)
        except OSError:
            pass
    return {"saved": saved, "seminar": seminar}


# ---- attendance ---------------------------------------------------------------------------------------

def _stamp(path: Path):
    """What changes when the file does; None without one."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    return info.st_mtime_ns, info.st_size


def get_attendance(app, query, body):
    s = _session(app, _id({"id": query.get("id", [""])[0]}))
    state = "finishing" if app.recorder.building(s.id) else s.state
    try:
        path = recording.live_json(app.root, s.id, state)
        files = [path]
        if s.seminar.strip():
            files += [app.root / "rosters" / f"{store.seminar_slug(s.seminar)}.csv",
                      attendance.choices_path(app.root, s.seminar)]
        # looked at before reading: a change made meanwhile is seen next time
        key = (str(path), s.seminar, *map(_stamp, files))
    except OSError:
        raise Refused(503, TRY_AGAIN, retry=True) from None
    def answered(answer):
        # the finished report was built with other numbers than these: offer to build it again
        stale = answer["outdated"] and state == "done" and _report_file(app.root, s.id, "html") is not None
        return {**answer, "state": state, "outdated": stale}

    kept = app.attendance.get(s.id)  # the page asks every few seconds, and a big seminar takes a while
    if kept and kept[0] == key:
        return answered(kept[1])
    try:
        live = json.loads(store._retry(lambda: path.read_text(encoding="utf-8")))
        zoom = live["zoom_people"]
        if not isinstance(zoom, list):
            raise ValueError("not a list")
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return {"available": False, "state": state}
    except OSError:
        raise Refused(503, TRY_AGAIN, retry=True) from None
    warning = ""
    roster, choices = None, attendance.no_choices()
    try:
        if s.seminar.strip():  # an old unnamed recording has no class list and no choices
            roster = rostermod.load_roster(app.root / "rosters" / f"{store.seminar_slug(s.seminar)}.csv")
            choices = attendance.read_choices(app.root, s.seminar)
    except attendance.Damaged:
        warning = UNREAD_CHOICES
    except OSError:
        raise Refused(503, TRY_AGAIN, retry=True) from None
    found = attendance.summarise(zoom, roster, choices)
    local = datetime.fromisoformat(s.started).astimezone(zone(s.utc_offset_min))
    shown = asdict(found)
    del shown["who"]  # the report's own business
    answer = {"available": True, **shown, "warning": warning, "outdated": live.get("built") != attendance.counted(found),
              "check": attendance.to_check(len(attendance.notes(found))),
            "roster": sorted(roster.people, key=str.casefold) if roster else [],
            "choices": attendance.applied(choices, zoom, roster),
            "text": attendance.whatsapp_text(found, s.seminar or "Seminar", f"{local.day} {local:%b %Y}")}
    app.attendance[s.id] = key, answer
    return answered(answer)


def post_choice(app, query, body):
    seminar = _seminar(body.get("seminar"))
    name, action, person = _zoom_name(body.get("name")), body.get("action"), body.get("person")
    if action not in attendance.ACTIONS:
        raise Refused(400, "That choice isn't known.")
    if person is not None:
        person = _zoom_name(person)
    try:
        attendance.choose(app.root, seminar, name, action, person)
    except OSError:
        raise Refused(503, "Couldn't save your choice. Close the class list if it is open, and try again.",
                      retry=True) from None
    return {"ok": True}


# ---- recording ----------------------------------------------------------------------------------------

def post_start(app, query, body):
    seminar = _seminar(body.get("seminar"))
    until = body.get("until") or None
    if until is not None and not (isinstance(until, str) and _CLOCK_RE.fullmatch(until)):
        raise Refused(400, "Give the stop time as HH:MM.")
    with app.lock:
        app.pause_checker(True)  # before the recorders, so that only one of them reads Zoom
        try:
            return {"id": app.recorder.start(seminar, until).id}
        except recording.Busy:
            raise
        except (ValueError, RuntimeError) as e:
            raise Refused(409, str(e)) from None
        finally:
            app.sync_checker()


def post_stop(app, query, body):
    sid = _id(body)
    try:
        _session(app, sid)
    except Refused as e:
        if e.status != 503:  # unreadable for now: stop it all the same, as Recorder.stop does
            raise
    try:
        app.recorder.stop(sid)
    except RuntimeError as e:  # still starting
        raise Refused(409, str(e)) from None
    return {"ok": True}


def post_rebuild(app, query, body):
    s = _session(app, _id(body))
    seminar = body.get("seminar") or None
    if seminar is not None:
        seminar = _seminar(seminar)
    with app.lock:
        try:
            app.recorder.finish(s.id, seminar)
        except ValueError as e:
            raise Refused(400, str(e)) from None
    return {"ok": True}


def post_delete(app, query, body):
    with app.lock:
        s = _session(app, _id(body))
        if app.recorder.building(s.id):
            raise Refused(409, "Its report is being built. Wait for it to finish.")
        may_record = Refused(409, "This may still be recording, so it can't be deleted. Press Stop, or try again "
                                  "in 10 minutes.")
        # store.delete sees only a live runner: not one still starting, nor an old run without session.json
        if (session.busy([s], None, datetime.now(timezone.utc))
                or (s.legacy and store.raw_changed_recently(app.root, s.id))):
            raise may_record
        try:
            store.delete(app.root, s.id)
        except RuntimeError:
            raise may_record from None
        except OSError:
            raise Refused(409, "Couldn't delete everything. Close the report if it is open in Excel or another "
                               "program, and try again.") from None
    return {"ok": True}


def post_open_data(app, query, body):
    app.open_folder(app.root)
    return {"ok": True}


def post_quit(app, query, body):
    with app.lock:
        try:
            recording_now = app.recorder.active() is not None
        except OSError:
            raise Refused(503, TRY_AGAIN, retry=True) from None
        if recording_now:
            raise Refused(409, "A recording is running. Press Stop first.")
        if app.recorder.building():
            raise Refused(409, "A report is being built. Wait for it to finish.")
    return {"ok": True}


ROUTES = {
    ("GET", "/api/state"): get_state,
    ("GET", "/api/sessions"): get_sessions,
    ("GET", "/api/class-list"): get_class_list,
    ("POST", "/api/class-list/preview"): post_preview,
    ("POST", "/api/class-list"): post_class_list,
    ("GET", "/api/session/attendance"): get_attendance,
    ("POST", "/api/choice"): post_choice,
    ("POST", "/api/start"): post_start,
    ("POST", "/api/stop"): post_stop,
    ("POST", "/api/session/rebuild"): post_rebuild,
    ("POST", "/api/session/delete"): post_delete,
    ("POST", "/api/open-data"): post_open_data,
    ("POST", "/api/quit"): post_quit,
}


# ---- the server ---------------------------------------------------------------------------------------

def _make_log(root: Path) -> logging.Logger:
    (root / "logs").mkdir(parents=True, exist_ok=True)
    log = logging.Logger("zoom-tracker")  # not registered: it goes with the server
    handler = RotatingFileHandler(root / "logs" / "app.log", maxBytes=1024 * 1024, backupCount=1, encoding="utf-8",
                                  delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(handler)
    return log


class Handler(BaseHTTPRequestHandler):
    timeout = 10  # s: a client that stalls is dropped
    server: "App"
    csp = PAGE_CSP
    unread = 0  # body bytes still in the socket

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self) -> None:
        path, _, query = self.path.partition("?")
        route = "?"  # for the log: never the path, which can hold the token or a seminar's name
        length = self.headers.get("Content-Length", "")
        length = int(length) if re.fullmatch(r"\d{1,12}", length, re.ASCII) else None
        self.unread = length or 0  # drained at the end, whoever refuses
        try:
            app = self.server
            if self.headers.get_all("Host") != [app.host]:
                raise Refused(403, NOT_LET_IN)
            if self.command == "GET" and path == "/ping":
                return self._json(200, {"app": "zoom-tracker"})
            if not path.startswith(app.base):  # the same words as for a wrong cookie: no hint that there is more
                raise Refused(403, NOT_LET_IN)
            path = path[len(app.base) - 1:]  # "/api/state": what the routes are written as
            query = parse_qs(query)
            if self.command == "GET" and path == "/" and self._is_token(query.get("t", [""])[0]):
                return self._send(302, b"", "text/plain", {
                    "Location": app.base,
                    "Set-Cookie": f"{app.cookie}={app.token}; HttpOnly; SameSite=Strict; Path={app.base}"})
            if not self._has_cookie():
                raise Refused(403, NOT_LET_IN)
            body = self._body(length) if self.command == "POST" else {}
            app.last_request = time.monotonic()
            if self.command == "GET" and path in PAGE_FILES:
                route = path
                name, kind = PAGE_FILES[path]
                return self._file(app.web / name, kind)
            if self.command == "GET" and (report := _REPORT_RE.fullmatch(path)):
                route = "/report"
                return self._report(*report.groups())
            handler = ROUTES.get((self.command, path))
            if not handler:
                raise Refused(404, "Not found.")
            route = path
            self._json(200, handler(app, query, body))
            if handler is post_quit:  # answered with 200, so nothing is recording
                self.wfile.flush()
                app.shutdown()
        except Refused as e:
            self._json(e.status, e.body)
        except class_list.ListError as e:
            self._json(400, {"error": str(e)})
        except recording.Busy as e:
            self._json(409, {"error": str(e)})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            self.server.log_error(f"{self.command} {route}", e)
            self._json(500, {"error": WENT_WRONG})
        finally:
            self._drain()

    def _is_token(self, value: str) -> bool:
        return secrets.compare_digest(value.encode("utf-8", "replace"), self.server.token.encode())

    def _has_cookie(self) -> bool:
        # split by hand: cookies of other 127.0.0.1 ports arrive here too, and one odd one must not spoil ours
        for header in self.headers.get_all("Cookie") or []:
            for part in header.split(";"):
                name, _, value = part.strip().partition("=")
                if name == self.server.cookie and self._is_token(value):
                    return True
        return False

    def _body(self, length: int | None) -> dict:
        """The JSON object of a POST, after the checks a page of another site cannot pass."""
        origin = self.headers.get("Origin")
        if (self.headers.get("X-Zoom-Tracker") != "1" or self.headers.get_content_type() != "application/json"
                or (origin is not None and origin != f"http://{self.server.host}")):
            raise Refused(403, NOT_LET_IN)
        if length is None or "Transfer-Encoding" in self.headers:
            raise Refused(411, "The request has no length.")
        if length > MAX_BODY:
            raise Refused(413, "That is too big. Files can be up to 5 MB.")
        data = self.rfile.read(length)
        self.unread = 0
        try:
            body = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "The request couldn't be read.")
        return body

    def _drain(self) -> None:
        """Windows resets a connection closed with data unread, and the client then never sees the refusal."""
        left = min(self.unread, 2 * MAX_BODY)
        try:
            while left > 0 and (chunk := self.rfile.read1(min(left, 65536))):
                left -= len(chunk)
        except OSError:
            pass

    def _report(self, sid: str, kind: str) -> None:
        path = _report_file(self.server.root, sid, kind)
        if path is None:
            raise Refused(404, "That file isn't there yet.")
        if kind == "xlsx":  # the id is checked by the route, so nothing typed reaches the header
            return self._file(path, XLSX_TYPE, {"Content-Disposition": f'attachment; filename="{sid}.xlsx"'})
        self.csp = REPORT_CSP
        download = {"Content-Disposition": f'attachment; filename="{sid}-email.html"'} if kind == "email" else None
        self._file(path, "text/html", download)

    def _file(self, path: Path, kind: str, headers: dict | None = None) -> None:
        try:
            data = store._retry(path.read_bytes)  # the dashboard may be replacing it
        except FileNotFoundError:
            raise Refused(404, "Not found.") from None
        if kind.startswith("text/"):
            kind += "; charset=utf-8"
        self._send(200, data, kind, headers)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, json.dumps(value).encode("ascii"), "application/json")

    def _send(self, status: int, data: bytes, kind: str, headers: dict | None = None) -> None:
        try:
            self.send_response_only(status)  # send_response would add a Server header with versions
            self.send_header("Date", self.date_time_string())
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def end_headers(self):
        for name, value in (("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-store"),
                            ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
                            ("Content-Security-Policy", self.csp)):
            self.send_header(name, value)
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        """The library's own refusals (bad request line, PUT, HEAD): the same headers, nothing echoed."""
        self.close_connection = True
        self._json(code, {"error": "Not allowed."})

    def log_message(self, fmt, *args):
        pass  # the request line can hold the token


class App(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows SO_REUSEADDR lets another program take the same port

    def __init__(self, root: Path, recorder, checker, token: str):
        self.root, self.recorder, self.checker, self.token = Path(root).resolve(), recorder, checker, token
        self.web = TOOLS / "web"
        self.open_folder = getattr(os, "startfile", None)
        self.lock = threading.RLock()  # start, delete, quit and the Zoom check's pause, one at a time
        self.last_request = time.monotonic()
        self._paused = None
        self.attendance = {}  # session id -> (the files it came from, the last answer)
        self.notes = {}       # session id -> (the report's live.json it came from, its lines)
        self._closed = threading.Event()
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.cookie = f"zt{self.server_port}"
        # everything but /ping is under this folder. A browser sends a cookie for 127.0.0.1 to every port on it; with
        # this as the cookie's path, another program's page can't get it, because it can't know what to ask for.
        self.base = f"/{secrets.token_urlsafe(16)}/"
        self.log = _make_log(self.root)
        self.sync_checker()  # before the caller starts the checker: a recording may be running already
        threading.Thread(target=self._watch, daemon=True, name="zoom-pause").start()

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # HTTPServer's also looks the host name up, which can be slow
        self.server_name, self.server_port = self.server_address[:2]

    def pause_checker(self, on: bool) -> None:
        """Call with the lock held. Pausing can take 10 s."""
        if on != self._paused:
            self.checker.pause(on)
            self._paused = on

    def busy(self) -> bool:
        """Recording or building a report, or possibly so: the app must not close."""
        try:
            return self.recorder.building() or self.recorder.active() is not None
        except OSError:
            return True

    def sync_checker(self) -> None:
        """The Zoom check rests while something records, however it was started. If that can't be told, it rests."""
        with self.lock:
            try:
                on = self.recorder.active() is not None
            except OSError:
                on = True
            self.pause_checker(on)

    def _watch(self) -> None:
        while not self._closed.wait(WATCH_EVERY):
            try:
                self.sync_checker()
            except Exception as e:
                self.log_error("watching the recording", e)

    def log_error(self, where: str, e: BaseException) -> None:
        """The type and the places in the code only: a message can hold a name, a path or the request."""
        frames = traceback.extract_tb(e.__traceback__)
        self.log.error("%s: %s at %s", where, type(e).__name__,
                       " < ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames)))

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if not isinstance(e, (ConnectionError, TimeoutError)):
            self.log_error("connection", e)

    def server_close(self):
        self._closed.set()
        super().server_close()
        for handler in self.log.handlers:
            handler.close()


def make_app(root: Path, recorder, checker, token: str) -> ThreadingHTTPServer:
    """The server on a free port of 127.0.0.1; the caller runs serve_forever()."""
    return App(root, recorder, checker, token)
