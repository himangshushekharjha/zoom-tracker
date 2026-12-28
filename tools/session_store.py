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
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

from timeutil import IST, zone

REPO = Path(__file__).resolve().parent.parent
_ID_RE = re.compile(r"\d{4}-\d{2}-\d{2}[a-z0-9-]*", re.ASCII)
_DATE_ONLY_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
_TITLE_RE = re.compile(r"<title>([^<]*?) · Seminar report")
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
    legacy: bool = False               # an old date folder without session.json; never written to disk


def data_root() -> Path:
    """%LOCALAPPDATA%\\ZoomTrackerData for an installed copy (installed.marker beside tools), else <repo>/data."""
    if (REPO / "installed.marker").is_file():
        return Path(os.environ["LOCALAPPDATA"]) / "ZoomTrackerData"
    return REPO / "data"


def seminar_slug(name: str) -> str:
    """'My Seminar' -> 'my-seminar' (folder and class-list file name).

    If letters other than accents would be lost, or nothing is left, a hash of the name keeps it unique.
    """
    name = name or ""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    plain = (c for c in unicodedata.normalize("NFKD", name.lower()) if not unicodedata.combining(c))
    if not slug or any(c.isalpha() and not c.isascii() for c in plain):
        digest = hashlib.sha1(name.casefold().encode("utf-8", "surrogatepass")).hexdigest()[:8]
        slug = f"{slug}-{digest}" if slug else digest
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
    save(root, s)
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


def _write_json(path: Path, data: dict) -> None:
    """Atomic: a temp file beside `path`, then os.replace."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        _retry(lambda: os.replace(tmp, path))
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read_json(path: Path) -> dict | None:
    """The JSON object in `path`, or None if it is unreadable or not an object. FileNotFoundError if absent."""
    try:
        data = json.loads(_retry(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save(root: Path, s: Session) -> None:
    if s.legacy:
        return
    data = asdict(s)
    del data["legacy"]
    _write_json(raw_dir(root, s.id) / "session.json", data)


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


def load(root: Path, sid: str) -> Session | None:
    """The session, or None if there is none. A damaged session.json gives a "failed" session."""
    folder = raw_dir(root, sid)
    try:
        data = _read_json(folder / "session.json") or {}
    except FileNotFoundError:
        # Only plain date folders are old recordings; a newer id without the file is still being created.
        return _legacy_session(root, sid) if _DATE_ONLY_RE.fullmatch(sid) and folder.is_dir() else None
    known = {f.name for f in fields(Session)} - {"id", "legacy"}
    try:
        s = Session(id=sid, **{k: v for k, v in data.items() if k in known})
        zone(s.utc_offset_min)  # rejects a missing or impossible offset
        if _aware(s.started):
            return s
    except (TypeError, ValueError, OverflowError):
        pass
    name = data.get("seminar")
    return Session(id=sid, seminar=name if isinstance(name, str) else "", utc_offset_min=330,
                   started=_folder_start(sid), state="failed",  # keep the runner: delete() must still see it
                   runner_pid=data.get("runner_pid"), runner_created=data.get("runner_created"))


def list_sessions(root: Path) -> list[Session]:
    """Every session, newest first."""
    try:
        names = [p.name for p in (root / "raw").iterdir() if p.is_dir() and _ID_RE.fullmatch(p.name)]
    except FileNotFoundError:
        return []
    found = [s for name in names if (s := load(root, name))]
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


def delete(root: Path, sid: str) -> None:
    """Remove a session's recordings and reports. RuntimeError while it is still recording."""
    folders = (raw_dir(root, sid), report_dir(root, sid))
    s = load(root, sid)
    if s and runner_alive(s):
        raise RuntimeError(f"session {sid} is still running")
    for folder in folders:
        if folder.exists():
            shutil.rmtree(folder)


def read_settings(root: Path) -> dict:
    try:
        return _read_json(root / "settings.json") or {}
    except FileNotFoundError:
        return {}


def write_settings(root: Path, d: dict) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "settings.json", d)
