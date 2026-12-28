"""Record types and time helpers shared by every module.

Stored timestamps are UTC ISO 8601 with milliseconds and a trailing Z.
Displayed times are IST (fixed UTC+05:30; India has no DST).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")

SAMPLE_FIELDS = ["session", "observer", "room", "cycle", "ts", "name", "mic", "camera", "speaking"]
CYCLE_FIELDS = ["session", "observer", "room", "cycle", "start_ts", "end_ts", "rows", "status", "error"]
ON_OFF = frozenset({"on", "off", "unknown"})
YES_NO = frozenset({"yes", "no", "unknown"})
CYCLE_STATUSES = frozenset({"ok", "no_window", "error"})
ALL_ROOMS = "*"  # cycle room of the Breakout Rooms list stream; its samples carry their own room


@dataclass(frozen=True)
class RowState:
    """One participant row as read from the Participants panel (room=None: the
    stream's room) or from the Breakout Rooms list (room set per row)."""
    name: str
    mic: str = "unknown"
    camera: str = "unknown"
    speaking: str = "unknown"
    room: str | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("participant name is empty")
        if self.mic not in ON_OFF or self.camera not in ON_OFF:
            raise ValueError(f"mic/camera must be one of {sorted(ON_OFF)}")
        if self.speaking not in YES_NO:
            raise ValueError(f"speaking must be one of {sorted(YES_NO)}")


@dataclass(frozen=True)
class Sample:
    session: str
    observer: str
    room: str
    cycle: int
    ts: datetime
    name: str
    mic: str
    camera: str
    speaking: str


@dataclass(frozen=True)
class Cycle:
    session: str
    observer: str
    room: str
    cycle: int
    start_ts: datetime
    end_ts: datetime
    rows: int
    status: str
    error: str = ""


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime; use timezone-aware datetimes")
    u = dt.astimezone(timezone.utc)
    return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"


def from_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def session_id(dt: datetime) -> str:
    return dt.astimezone(IST).strftime("%Y-%m-%d")


def at_ist(session: str, t: time) -> datetime:
    day = datetime.strptime(session, "%Y-%m-%d").date()
    return datetime.combine(day, t, tzinfo=IST).astimezone(timezone.utc)


def fmt_ist(dt: datetime) -> str:
    return dt.astimezone(IST).strftime("%H:%M:%S")
