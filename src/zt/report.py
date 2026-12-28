"""Render the per-person report as CSV (attachment) and HTML (email body)."""
from __future__ import annotations

import csv
import html
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .metrics import PersonMetrics
from .schema import fmt_ist

CSV_FIELDS = [
    "id", "name", "display_names", "flags", "first_seen", "last_seen", "logout_note",
    "returned_after_breakout", "present_ranges",
    "session_present_min", "session_camera_min", "session_unmuted_min", "session_unmute_count",
    "session_talk_min", "session_turns", "session_talk_share", "session_silent",
    "rooms_observed", "rooms_present_min", "rooms_camera_min", "rooms_unmuted_min", "rooms_unmute_count",
    "rooms_talk_min", "rooms_turns", "rooms_silent",
    "scribe_rooms", "scribe_spoke", "scribe_camera",
]

HTML_COLUMNS = [
    ("name", "Name"), ("id", "ID"), ("first_seen", "First seen"), ("last_seen", "Last seen"),
    ("present_ranges", "Present (IST)"), ("logout_note", "Note"),
    ("session_present_min", "Session min"), ("session_camera_min", "Camera min"),
    ("session_unmuted_min", "Unmuted min"), ("session_talk_min", "Talk min"), ("session_turns", "Turns"),
    ("rooms_observed", "Rooms observed"), ("rooms_present_min", "Room min"), ("rooms_talk_min", "Room talk min"),
    ("rooms_silent", "Silent in room"), ("scribe_spoke", "Scribe: spoke"), ("scribe_camera", "Scribe: camera"),
    ("flags", "Flags"),
]

_STAT_COLUMNS = [  # (column suffix, RoomStats attribute, decimals)
    ("present_min", "present_min", 1), ("camera_min", "camera_min", 1), ("unmuted_min", "unmuted_min", 1),
    ("unmute_count", "unmute_count", 0), ("talk_min", "talk_min", 1), ("turns", "turns", 0),
    ("talk_share", "talk_share", 2), ("silent", "silent", 0),
]
_ROOM_TOTALS = ["present_min", "camera_min", "unmuted_min", "unmute_count", "talk_min", "turns", "silent"]
_STYLE = ("body{font-family:Arial,sans-serif;font-size:13px} table{border-collapse:collapse} "
          "th,td{border:1px solid #ccc;padding:3px 6px;text-align:left;vertical-align:top}")


@dataclass(frozen=True)
class Coverage:
    observer: str
    room: str
    first: datetime | None
    last: datetime | None
    ok: int
    no_window: int
    errors: int
    short: int = 0
    max_missing: int = 0


@dataclass
class ReportMeta:
    session: str
    session_room: str
    generated_at: datetime
    coverage: list[Coverage] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _num(value, digits: int = 1) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    return f"{value:.{digits}f}"


def _time(dt: datetime | None, approx: bool = False) -> str:
    return "" if dt is None else ("~" if approx else "") + fmt_ist(dt)


def _room_order(room: str) -> tuple[int, str]:
    return (len(room), room)


def _rooms_total(p: PersonMetrics, session_room: str) -> tuple[str, dict]:
    rooms = {r: st for r, st in sorted(p.rooms.items(), key=lambda kv: _room_order(kv[0])) if r != session_room}
    if not rooms:
        return "", {}
    totals = {}
    for attr in _ROOM_TOTALS:
        known = [getattr(st, attr) for st in rooms.values() if getattr(st, attr) is not None]
        if attr == "silent":
            totals[attr] = any(known) if known else None
        else:
            totals[attr] = sum(known) if known else None
    return ", ".join(rooms), totals


def person_row(p: PersonMetrics, session_room: str) -> dict[str, str]:
    s = p.rooms.get(session_room)
    observed, totals = _rooms_total(p, session_room)
    marks = list(p.scribe.values())
    row = {
        "id": p.id or "",
        "name": p.name,
        "display_names": "; ".join(p.display_names),
        "flags": "; ".join(p.flags),
        "first_seen": _time(p.first_seen),
        "last_seen": _time(p.last_seen, p.last_seen_approx),
        "logout_note": p.logout_note,
        "returned_after_breakout": _num(p.returned_after_breakout),
        "present_ranges": "; ".join(f"{fmt_ist(a)}–{fmt_ist(b)}" for a, b in p.ranges),
        "rooms_observed": observed,
        "scribe_rooms": ", ".join(sorted(p.scribe, key=_room_order)),
        "scribe_spoke": _num(any(m["spoke"] for m in marks)) if marks else "",
        "scribe_camera": _num(any(m["camera"] for m in marks)) if marks else "",
    }
    for col, attr, digits in _STAT_COLUMNS:
        row[f"session_{col}"] = _num(getattr(s, attr), digits) if s else ""
    for col in _ROOM_TOTALS:
        row[f"rooms_{col}"] = _num(totals[col]) if totals else ""
    return row


def write_csv(people: list[PersonMetrics], session_room: str, path: Path | str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(person_row(p, session_room) for p in people)


def _table(headers: list[str], rows: list[list]) -> str:
    e = html.escape
    head = "<tr>" + "".join(f"<th>{e(h)}</th>" for h in headers) + "</tr>"
    body = "".join("<tr>" + "".join(f"<td>{e(str(v))}</td>" for v in r) + "</tr>" for r in rows)
    return f'<table>{head}{body}</table>'


def render_html(people: list[PersonMetrics], meta: ReportMeta) -> str:
    e = html.escape
    rows = [person_row(p, meta.session_room) for p in people]
    flagged = sum(1 for r in rows if r["flags"])
    silent = sum(1 for r in rows if "yes" in (r["session_silent"], r["rooms_silent"]))
    parts = [
        f"<h2>Seminar participation — {e(meta.session)}</h2>",
        f"<p>{len(rows)} participants · {flagged} with name/ID flags · {silent} flagged silent in a room. "
        f"Generated {e(fmt_ist(meta.generated_at))} IST. Minutes are ± one sample interval. "
        "Full data is in the attached CSV.</p>",
    ]
    if meta.warnings:
        parts.append("<h3>Warnings</h3><ul>" + "".join(f"<li>{e(w)}</li>" for w in meta.warnings) + "</ul>")
    if meta.coverage:
        parts.append("<h3>Observer coverage</h3>" + _table(
            ["Observer", "Room", "First data", "Last data", "Good reads", "Panel missing", "Failed reads",
             "Short reads", "Max missing"],
            [[c.observer, c.room, _time(c.first), _time(c.last), c.ok, c.no_window, c.errors, c.short, c.max_missing]
             for c in meta.coverage],
        ))
    parts.append("<h3>Participants</h3>" + _table(
        [h for _, h in HTML_COLUMNS], [[r[k] for k, _ in HTML_COLUMNS] for r in rows]
    ))
    return f"<html><head><style>{_STYLE}</style></head><body>" + "".join(parts) + "</body></html>"
