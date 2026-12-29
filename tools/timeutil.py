"""Fixed-offset time helpers. Offsets, not IANA zones: Windows ships no zone data without an extra package."""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")
_CLOCK_RE = re.compile(r"(\d{1,2}):(\d{2})", re.ASCII)


def local_offset_min(now: datetime | None = None) -> int:
    """The PC's UTC offset, in minutes, at `now` (default: this moment)."""
    now = now or datetime.now(timezone.utc)
    return now.astimezone().utcoffset() // timedelta(minutes=1)


def zone(offset_min: int) -> timezone:
    return timezone(timedelta(minutes=offset_min))


def zone_label(tz: timezone) -> str:
    """'IST' for +05:30, else 'UTC+01:00'."""
    minutes = tz.utcoffset(None) // timedelta(minutes=1)
    if minutes == 330:
        return "IST"
    hours, mins = divmod(abs(minutes), 60)
    return f"UTC{'-' if minutes < 0 else '+'}{hours:02d}:{mins:02d}"


def _clock(text: str) -> time | None:
    """time for 'HH:MM', None for any other shape. Raises ValueError for an impossible time."""
    m = _CLOCK_RE.fullmatch(text.strip())
    return time(int(m.group(1)), int(m.group(2))) if m else None


def _iso(text: str) -> datetime:
    value = datetime.fromisoformat(text.strip())
    if value.utcoffset() is None:
        raise ValueError(f"expected HH:MM or an ISO time with offset, got {text!r}")
    return value


def parse_until(text: str, now: datetime) -> datetime:
    """'HH:MM' in now's zone (tomorrow if not after now), or ISO with offset."""
    clock = _clock(text)
    if clock is None:
        return _iso(text)
    until = datetime.combine(now.date(), clock, now.tzinfo)
    return until if until > now else until + timedelta(days=1)


def recorder_until(text: str, now: datetime, tomorrow: bool) -> datetime:
    """parse_until, but with `tomorrow` False a past 'HH:MM' stays today, so the recorder stops at once."""
    clock = _clock(text)
    return parse_until(text, now) if tomorrow or clock is None else datetime.combine(now.date(), clock, now.tzinfo)


def parse_since(text: str, day: date, tz: timezone) -> datetime:
    """'HH:MM' on `day` in `tz`, or ISO with offset."""
    clock = _clock(text)
    return _iso(text) if clock is None else datetime.combine(day, clock, tz)
