"""Turn the Breakout Rooms window's row texts into room-membership RowStates.

Rows arrive in on-screen order. A row matching `room_header` starts a room;
every following non-header row is a member of that room until the next header.
The current room carries across scroll pages; a (room, name) already collected
on an earlier page is skipped, while repeats within one page are kept.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .identity import normalize
from .schema import RowState

DEFAULT_ROOM_PATTERNS = {
    "room_header": r"^(?P<room>.+?)\s*\(\d+\)\s*$",
    "strip": r"\s*\((?:host|co-host|me|guest)\)",
}


@dataclass(frozen=True)
class RoomPatterns:
    room_header: re.Pattern
    strip: re.Pattern
    session_room_name: str

    @classmethod
    def from_config(cls, rooms_table: dict | None) -> "RoomPatterns":
        table = rooms_table or {}
        merged = {**DEFAULT_ROOM_PATTERNS, **(table.get("patterns") or {})}
        return cls(re.compile(str(merged["room_header"]), re.I), re.compile(str(merged["strip"]), re.I),
                   str(table.get("session_room_name", "")))


def room_label(zoom_name: str, session_room_name: str) -> str:
    name = normalize(zoom_name)
    if session_room_name and name.casefold() == normalize(session_room_name).casefold():
        return "session"
    m = re.search(r"\d+", name)
    if m:
        return f"room-{int(m.group())}"
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return f"room-{slug or 'unnamed'}"


def collect_room_pages(pages: Iterable[list[str]], patterns: RoomPatterns) -> list[RowState]:
    rows: list[RowState] = []
    seen: set[tuple[str, str]] = set()
    current: str | None = None
    for page in pages:
        page_keys: set[tuple[str, str]] = set()
        for text in page:
            clean = normalize(text or "")
            header = patterns.room_header.match(clean)
            if header:
                current = room_label(header["room"], patterns.session_room_name)
                continue
            if current is None:
                continue  # titles/labels above the first room
            name = normalize(patterns.strip.sub("", clean))
            if not name or (current, name) in seen:
                continue
            rows.append(RowState(name, room=current))
            page_keys.add((current, name))
        seen |= page_keys
    return rows
