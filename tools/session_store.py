"""Where data lives: one folder per session, with its session.json. Stdlib only (psutil just for runner_alive).

`root` is always the data folder (data_root()): recordings in root/raw/<id>, reports in root/reports/<id>.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import tempfile
import time
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from timeutil import IST, zone

REPO = Path(__file__).resolve().parent.parent
_ID_RE = re.compile(r"\d{4}-\d{2}-\d{2}[a-z0-9-]*", re.ASCII)
_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_TITLE_RE = re.compile(r"<title>([^<]*?) · Seminar report")
_SLUG_MAX = 60
_LIVE_WINDOW_S = 600  # a damaged session whose files changed this recently may still be recording
_RESERVED = {"con", "prn", "aux", "nul"} | {f"{dev}{n}" for dev in ("com", "lpt") for n in range(1, 10)}
_RAW_FILES = ("panel.jsonl", "tiles.jsonl", "rooms.jsonl", "chat.jsonl")
_TRIES = 20  # Windows: replacing a file that is open, or opening one being replaced, briefly gives PermissionError


@dataclass
class Session:
    id: str
    seminar: str
    utc_offset_min: int
    started: str                       # ISO UTC
    ended: str | None = None
    state: str = "recording"           # recording | finishing | done | failed
    runner_pid: int | None = None
    runner_created: float | None = None
    until: str | None = None           # the stop time "HH:MM" the page was given
    launched: str | None = None        # ISO UTC: when this run of the recording began
    gave_up: dict | None = None        # {part: ISO UTC} parts that stopped after their restarts
    slept: list | None = None          # [[from, to]] ISO UTC: the runner saw the PC asleep
    legacy: bool = False               # an old date folder without session.json; never written to disk


def data_root() -> Path:
    """%LOCALAPPDATA%\\ZoomTrackerData for an installed copy (installed.marker beside tools), else <repo>/data."""
    if (REPO / "installed.marker").is_file():
        return Path(os.environ["LOCALAPPDATA"]) / "ZoomTrackerData"
    return REPO / "data"


def _accented_latin(c: str) -> bool:
    base, *marks = unicodedata.normalize("NFD", c)
    return base.isascii() and base.isalpha() and all(map(unicodedata.combining, marks))


def seminar_slug(name: str) -> str:
    """'My Seminar' -> 'my-seminar' (folder and class-list file name), at most 60 characters.

    A hash of the name keeps it unique when nothing is left, when letters or digits other than accented Latin
    letters would be lost, or when it has to be cut short.
    """
    name = name or ""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    digest = hashlib.sha1(name.casefold().encode("utf-8", "surrogatepass")).hexdigest()[:8]
    if not slug or any(c.isalnum() and not c.isascii() and not _accented_latin(c) for c in name.lower()):
        slug = f"{slug}-{digest}" if slug else digest
    if len(slug) > _SLUG_MAX:
        slug = f"{slug[:_SLUG_MAX - len(digest) - 1].rstrip('-')}-{digest}"
    return f"{slug}-seminar" if slug in _RESERVED else slug


def _checked(sid: str) -> str:
    if not _ID_RE.fullmatch(sid):
        raise ValueError(f"not a session id: {sid!r}")
    return sid


def raw_dir(root: Path, sid: str) -> Path:
    return root / "raw" / _checked(sid)


def report_dir(root: Path, sid: str) -> Path:
    return root / "reports" / _checked(sid)


def create(root: Path, seminar: str, now: datetime) -> Session:
    """Make a new session folder named after `now` in its own zone (the PC's zone if `now` is naive)."""
    if now.utcoffset() is None:
        now = now.astimezone()
    base = f"{now:%Y-%m-%d-%H%M}-{seminar_slug(seminar)}"
    (root / "raw").mkdir(parents=True, exist_ok=True)
    sid, n = base, 1
    while True:
        try:
            raw_dir(root, sid).mkdir()  # fails if taken, so two racing calls can't share a folder
            break
        except FileExistsError:
            n += 1
            sid = f"{base}-{n}"
    s = Session(id=sid, seminar=seminar, utc_offset_min=now.utcoffset() // timedelta(minutes=1),
                started=now.astimezone(timezone.utc).isoformat(timespec="seconds"))
    try:
        save(root, s)
    except Exception:
        raw_dir(root, sid).rmdir()  # empty: the failed write removed its temp file
        raise
    return s


def _retry(action):
    """action(), tried again for up to a second while it raises PermissionError."""
    for attempt in range(1, _TRIES + 1):
        try:
            return action()
        except PermissionError:
            if attempt == _TRIES:
                raise
            time.sleep(0.05)


def write_json(path: Path, data: dict) -> None:
    """Atomic: a temp file beside `path`, then os.replace."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        _retry(lambda: os.replace(tmp, path))
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read_json(path: Path) -> dict | None:
    """The JSON object in `path`, or None if its content is not one. OSError if it is absent or unreadable."""
    try:
        data = json.loads(_retry(lambda: path.read_text(encoding="utf-8")))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def save(root: Path, s: Session) -> None:
    if s.legacy:
        return
    data = asdict(s)
    del data["legacy"]
    write_json(raw_dir(root, s.id) / "session.json", data)


def _aware(text) -> datetime | None:
    """`text` as a datetime with an offset, or None."""
    try:
        value = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return value if value.utcoffset() is not None else None


def _folder_start(sid: str) -> str:
    """Start time guessed from the folder name, for folders that record none."""
    try:
        day = datetime.strptime(sid[:10], "%Y-%m-%d").replace(tzinfo=IST)
    except ValueError:
        day = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return day.astimezone(timezone.utc).isoformat(timespec="seconds")


def _first_record_time(path: Path) -> datetime | None:
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    ts = _aware(json.loads(line)["ts"])
                except (ValueError, KeyError, TypeError):
                    continue
                if ts:
                    return ts
    except OSError:
        pass
    return None


def _report_name(root: Path, sid: str) -> str:
    """Seminar name from an old report's <title>. Only the head is read: the file embeds a workbook."""
    try:
        with (report_dir(root, sid) / "report.html").open(encoding="utf-8", errors="replace") as f:
            m = _TITLE_RE.search(f.read(4096))
    except OSError:
        return ""
    return html.unescape(m.group(1)) if m else ""


def _legacy_session(root: Path, sid: str) -> Session:
    times = [t for name in _RAW_FILES if (t := _first_record_time(raw_dir(root, sid) / name))]
    started = min(times).astimezone(timezone.utc).isoformat(timespec="seconds") if times else _folder_start(sid)
    return Session(id=sid, seminar=_report_name(root, sid), utc_offset_min=330, started=started, state="done",
                   legacy=True)


def _time(value) -> bool:
    """An ISO time with an offset, in a year that can be moved to any zone."""
    parsed = _aware(value)
    return parsed is not None and 1970 <= parsed.year < 9999


def _or_none(check):
    return lambda value: value is None or check(value)


# What each value in session.json must be. Readers compare and calculate with them, so one that isn't makes the
# whole file damaged.
VALID = {
    "seminar": lambda v: isinstance(v, str),
    "utc_offset_min": lambda v: type(v) is int and -1440 < v < 1440,
    "started": _time,
    "ended": _or_none(_time),
    "state": lambda v: v in ("recording", "finishing", "done", "failed"),
    "runner_pid": _or_none(lambda v: type(v) is int and 0 < v < 2**32),
    "runner_created": _or_none(lambda v: type(v) in (int, float) and 0 < v < 1e11),
    "until": _or_none(lambda v: isinstance(v, str)),
    "launched": _or_none(_time),
    "gave_up": _or_none(lambda v: isinstance(v, dict) and all(map(_time, v.values()))),
    "slept": _or_none(lambda v: isinstance(v, list) and all(
        isinstance(pair, list) and len(pair) == 2 and all(map(_time, pair)) for pair in v)),
}


def _from_data(sid: str, data: dict | None) -> tuple[Session, bool]:
    """(session, damaged) from the content of a session.json."""
    data = data or {}
    known = {k: v for k, v in data.items() if k in VALID}
    if {"seminar", "utc_offset_min", "started"} <= known.keys() and all(VALID[k](v) for k, v in known.items()):
        return Session(id=sid, **known), False
    name = data.get("seminar")
    # what still says who the runner is, is kept: delete() and a new Start must still see a live one
    runner = {k: known[k] for k in ("runner_pid", "runner_created") if k in known and VALID[k](known[k])}
    return Session(id=sid, seminar=name if isinstance(name, str) else "", utc_offset_min=330,
                   started=_folder_start(sid), state="failed", **runner), True


def load(root: Path, sid: str) -> Session | None:
    """The session, or None if there is none. A damaged session.json gives a "failed" session.

    OSError if it cannot be read: a stand-in saved back would wipe the real one.
    """
    folder = raw_dir(root, sid)
    try:
        data = _read_json(folder / "session.json")
    except FileNotFoundError:
        # Only plain date folders are old recordings; a newer id without the file is still being created.
        return _legacy_session(root, sid) if _DATE_ONLY_RE.fullmatch(sid) and folder.is_dir() else None
    return _from_data(sid, data)[0]


def list_sessions(root: Path) -> list[Session]:
    """Every session, newest first."""
    try:
        names = [p.name for p in (root / "raw").iterdir() if p.is_dir() and _ID_RE.fullmatch(p.name)]
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        try:
            s = load(root, name)
        except OSError:  # one locked file must not break the list
            s = _from_data(name, None)[0]
        if s:
            found.append(s)
    return sorted(found, key=lambda s: (_aware(s.started), s.id), reverse=True)


def runner_alive(s: Session) -> bool:
    """The recorded process still runs. The create time guards against a reused pid."""
    if s.runner_pid is None or s.runner_created is None:
        return False
    import psutil
    try:
        return abs(psutil.Process(s.runner_pid).create_time() - s.runner_created) < 1.0
    except (psutil.Error, ValueError, TypeError):
        return False


def _changed_recently(paths) -> bool:
    cutoff = time.time() - _LIVE_WINDOW_S
    return any(p.stat().st_mtime > cutoff for p in paths)


def raw_changed_recently(root: Path, sid: str) -> bool:
    """An old command-line run has no session.json; only its growing files show that it may still be recording."""
    folder = raw_dir(root, sid)
    return _changed_recently(p for name in _RAW_FILES if (p := folder / name).exists())


def delete(root: Path, sid: str) -> None:
    """Remove a session's recordings and reports.

    RuntimeError while it is, or may be, recording: its runner is alive, session.json cannot be read, or the
    file is damaged and the folder changed in the last 10 minutes.
    """
    folder, reports = raw_dir(root, sid), report_dir(root, sid)
    try:
        s, damaged = _from_data(sid, _read_json(folder / "session.json"))
    except FileNotFoundError:
        pass  # an old recording, or nothing there: no runner to check
    except OSError as e:
        raise RuntimeError(f"session {sid} may be running: session.json cannot be read") from e
    else:
        if runner_alive(s) or (damaged and _changed_recently(folder.iterdir())):
            raise RuntimeError(f"session {sid} is, or may still be, running")
    # The recording last, and session.json last of all: while they are there, a delete that fails part way (a file
    # open in another program) leaves the session listed, to be deleted again.
    if reports.exists():
        _retry(lambda: shutil.rmtree(reports))
    if not folder.exists():
        return
    for path in folder.iterdir():
        if path.name != "session.json":
            _retry(lambda: shutil.rmtree(path) if path.is_dir() else path.unlink())
    _retry(lambda: (folder / "session.json").unlink(missing_ok=True))
    _retry(folder.rmdir)


def read_settings(root: Path) -> dict:
    try:
        return _read_json(root / "settings.json") or {}
    except FileNotFoundError:
        return {}


def write_settings(root: Path, d: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    write_json(root / "settings.json", d)
