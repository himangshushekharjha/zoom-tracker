"""Stdlib-only name/room parsers shared by record_raw.py and live_dashboard.py."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

# Zoom's own markers after a name, one bracket each or combined: "(Host)", "(Co-host, me)"
_TAG = r"\((?:host|co-host|me|guest)(?:,\s*(?:host|co-host|me|guest))*\)"
ROLE_RE = re.compile(rf"\s*,?\s*{_TAG}\s*$", re.I)
_HOST_RE = re.compile(rf"({_TAG})\s*(?=,|$)", re.I)

# first status field after the name; display names may themselves contain commas ("Raghavan, Sarala")
STATUS_RE = re.compile(rf",\s*(?:{_TAG}\s*,\s*)?(?:computer audio|telephone|phone|audio|"
                       r"no audio|video (?:on|off)|hand raised|reaction|active speaker|press tab|"
                       r"screen sharing|sharing|spotlight|pinned|recording)", re.I)


def person(text: str) -> str:
    """Display name of a participant-list row (comma-aware, role suffix removed)."""
    text = text.replace("Video content ", "", 1)
    m = STATUS_RE.search(text)
    name = text[: m.start()] if m else ROLE_RE.sub("", text).split(",", 1)[0]  # "(Host, me)" holds a comma
    return ROLE_RE.sub("", name).strip()


# With a waiting room the list also holds two section headings and the people not yet let in.
_HEADING_RE = re.compile(r"^(Waiting room|Joined) \((\d+)\), (Expanded|Collapsed)(?:,.*)?$")
_ADMIT_RE = re.compile(r",\s*Press Space to admit\.?\s*$", re.I)


def in_meeting(item: str) -> bool:
    """False for a section heading and for somebody still in the waiting room."""
    return not (_HEADING_RE.match(item) or _ADMIT_RE.search(item))


def waiting(item: str) -> bool:
    """Is this the row of somebody in the waiting room?"""
    return bool(_ADMIT_RE.search(item))


def meeting_rows(items):
    """(rows of people in the meeting, the number in the "Joined (N)" heading or None, is that section closed)."""
    joined, collapsed = None, False
    for item in items:
        m = _HEADING_RE.match(item)
        if m and m.group(1) == "Joined":
            joined, collapsed = int(m.group(2)), m.group(3) == "Collapsed"
    return [i for i in items if in_meeting(i)], joined, collapsed


def read_complete(r) -> bool:
    """A panel read counts as a complete list only with a parsed header count and (nearly) all rows read.
    Records without an `expected` key at all (older recordings) are taken as complete."""
    if r.get("partial"):
        return False
    if "expected" not in r:
        return True
    exp = r["expected"]
    return bool(exp) and len(r.get("items") or []) >= exp - 3


def meeting_only(r) -> dict:
    """A panel read without the waiting room and section headings. "Joined (N)" is then the header count, so old
    recordings are repaired by a rebuild; the file itself is not touched."""
    items = r.get("items")
    if not items:
        return r
    rows, joined, collapsed = meeting_rows(items)
    if len(rows) == len(items):
        return r
    r = {**r, "items": rows}
    if joined is not None:
        r["expected"] = joined
        r["partial"] = collapsed or len(rows) < joined - 3
    return r


def good_read(r) -> bool:
    """The whole Participants list was read: what presence is counted from."""
    return r.get("status") == "ok" and read_complete(meeting_only(r))


def read_times(r) -> tuple[datetime, datetime]:
    """(start, end) of a read. It is stamped with its start; on a slow PC it takes a minute or more."""
    start = datetime.fromisoformat(r["ts"])
    took = r.get("read_s")
    return start, start + timedelta(seconds=took if isinstance(took, (int, float)) and took > 0 else 0)


GAP_OVER = 180.0  # s between good reads before the time in between counts as not recorded


def not_recorded(records, start, end, slept, tz) -> tuple[list, list]:
    """([(from, to)], sentences) for one recording. records = panel.jsonl lines; start and end = when the
    recording was started and stopped, None if unknown; slept = [[from, to]] the runner saw the PC asleep."""
    reads = sorted(read_times(r) for r in records if good_read(r))
    gaps, done = [], start
    for begin, finish in reads:
        if done is not None and (begin - done).total_seconds() > GAP_OVER:
            gaps.append((done, begin))
        done = finish if done is None else max(done, finish)
    tail = end is not None and done is not None and (end - done).total_seconds() > GAP_OVER
    if tail and not reads:
        gaps, tail = [(done, end)], False

    def hhmm(t):
        return f"{t.astimezone(tz):%H:%M}"

    def asleep(a, b):
        return any(datetime.fromisoformat(x) < b and datetime.fromisoformat(y) > a for x, y in slept or ())

    said = []
    if gaps:
        said.append("Not recorded: " + ", ".join(
            f"{hhmm(a)}-{hhmm(b)}" + (" (the PC was asleep)" if asleep(a, b) else "") for a, b in gaps) + ".")
    if tail:
        said.append(f"Last reading {hhmm(done)}.")
    return gaps, said


def host_row(text: str) -> bool:
    """Does Zoom itself mark this row as the host or a co-host?"""
    m = _HOST_RE.search(text)
    return bool(m) and "host" in m.group(1).lower()


_ROOM_RE = re.compile(r"^Level 0,\s*(.+?),\s*(\d+)\s+participants?")
_MEMBER_RE = re.compile(r"^Level 1,\s*(.*),\s*(.*)$")        # greedy name: split on the LAST comma
_MEMBER_NOCOMMA_RE = re.compile(r"^Level 1,\s*(.*)$")
_PRESS_TAB_RE = re.compile(r"\s*,?\s*Press Tab for more options\.?\s*$", re.I)


def parse_member(text: str):
    """'Level 1, Raghavan, Sarala, ' -> ('Raghavan, Sarala', status); None if not a member row.
    The status part ("(not joined)" or empty) never contains a comma."""
    text = _PRESS_TAB_RE.sub("", text or "")
    m = _MEMBER_RE.match(text)
    if m:
        name, status = m.group(1).strip(), m.group(2).strip()
        if status and not status.startswith("("):  # no status: the last comma was part of the name
            name, status = f"{name}, {status}", ""
        return name.rstrip(", ").strip(), status
    m = _MEMBER_NOCOMMA_RE.match(text)
    return (m.group(1).rstrip(", ").strip(), "") if m else None


def parse_rooms(nodes) -> list:
    """Raw [depth, type, name] tree nodes -> [{room, count, members:[{name, joined}]}]."""
    rooms = []
    for node in nodes or []:
        name = node[2] if len(node) > 2 else ""
        m = _ROOM_RE.match(name)
        if m:
            rooms.append({"room": m.group(1), "count": int(m.group(2)), "members": []})
            continue
        mem = parse_member(name)
        if mem and rooms:
            rooms[-1]["members"].append({"name": mem[0], "joined": "not joined" not in mem[1].lower()})
    return rooms
