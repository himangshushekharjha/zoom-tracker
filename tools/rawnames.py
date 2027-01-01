"""Stdlib-only name/room parsers shared by record_raw.py and live_dashboard.py."""
from __future__ import annotations

import re
from datetime import datetime, timedelta

CHAT_LIST_RE = r"^Chat messages history"  # the chat's list, by its accessible name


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


# Besides people the list can hold section headings, people not yet let in, and invitees who haven't joined
# ("Show Not Joined Participants"). The text of a not-joined row hasn't been seen on a real PC: the words below
# are the likely ones.
_KNOWN_HEADING_RE = re.compile(
    r"^(Waiting room|Joined|In this meeting|In the meeting|Not joined|Invited) \((\d+)\)(?:\s*,.*)?$", re.I)
_OTHER_HEADING_RE = re.compile(r"^[^,]+ \((\d+)\), (?:Expanded|Collapsed)(?:,.*)?$", re.I)
_JOINED = ("joined", "in this meeting", "in the meeting")
_ABSENT = ("not joined", "invited")
_ADMIT_RE = re.compile(r",\s*Press Space to admit\.?\s*$", re.I)
_ANSWER_RE = re.compile(r"(?:,\s*|\s\((?=not joined\)))(?:not joined|accepted|declined|maybe|no response)\)?"
                        r"(?:\s*,\s*press tab[^,]*)?\.?\s*$", re.I)
# the fields only somebody in the meeting has
_AV_RE = re.compile(rf",\s*(?:{_TAG}\s*,\s*)?(?:computer audio|telephone|phone|audio|no audio|video (?:on|off))", re.I)


_TAGGED_RE = re.compile(rf"\)\s*,?\s*{_TAG}", re.I)  # Zoom marks people "(me)", "(Guest)", never a heading


def _heading(item: str):
    """(section, its number) for a section heading, else None; the section is "" for one not known. A person can
    take a heading as their name: their row has the status fields after it, or is a waiting-room row."""
    item = _PRESS_TAB_RE.sub("", item)  # a hint, not a person's status
    if STATUS_RE.search(item) or _ADMIT_RE.search(item) or _TAGGED_RE.search(item):
        return None
    if m := _KNOWN_HEADING_RE.match(item):
        return m.group(1).casefold(), int(m.group(2))
    if m := _OTHER_HEADING_RE.match(item):
        return "", int(m.group(1))
    return None


def has_av(item: str) -> bool:
    """Does the row show audio or video, as the row of somebody in the meeting does?"""
    return bool(_AV_RE.search(item))


def in_meeting(item: str) -> bool:
    """False for a row that by itself isn't somebody in the meeting: a section heading, somebody in the waiting
    room, an invitee's answer, or no name. Which section a row is under is for meeting_rows()."""
    if _heading(item) or _ADMIT_RE.search(item) or (_ANSWER_RE.search(item) and not has_av(item)):
        return False
    return bool(person(item))


def waiting(item: str) -> bool:
    """Is this the row of somebody in the waiting room?"""
    return bool(_ADMIT_RE.search(item))


def meeting_rows(items):
    """(rows of people in the meeting, the number in the "Joined (N)" heading or None, is that section closed).
    `items` are in the list's order: what is under "Not joined" is not in the meeting."""
    rows, joined, collapsed, absent = [], None, False, False
    for item in items:
        if heading := _heading(item):
            section, number = heading
            absent = section in _ABSENT
            if section in _JOINED:
                joined, collapsed = number, bool(re.search(r",\s*Collapsed\b", item, re.I))
        elif in_meeting(item) and (not absent or has_av(item)):
            rows.append(item)
    return rows, joined, collapsed


def far_fewer(rows: int, expected: int) -> bool:
    """Far fewer rows than the header count: under 80 % of it and at least 4 short."""
    return rows < 0.8 * expected and expected - rows >= 4


def read_complete(r) -> bool:
    """A panel read counts as the list only with a parsed header count and not far fewer rows than it. The rows
    are counted, not names, and a recording's older, stricter "partial" mark is not used.
    Records without an `expected` key at all (older recordings) are taken as complete unless marked partial."""
    if r.get("collapsed"):
        return False
    if "expected" not in r:
        return not r.get("partial")
    exp = r["expected"]
    return bool(exp) and not far_fewer(len(r.get("items") or []), exp)


def short_read(r) -> bool:
    """More than 3 rows short of the header count: it shows who is there, not who has gone."""
    return bool(r.get("expected")) and len(r.get("items") or []) < r["expected"] - 3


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
        r["expected"], r["collapsed"] = joined, collapsed
        r["partial"] = collapsed or far_fewer(len(rows), joined)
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
    recording was started and stopped, None if unknown; slept = [[from, to]] the runner saw the PC asleep.
    The sentences also name the times when only part of the list could be read."""
    reads = sorted((*read_times(r), short_read(meeting_only(r))) for r in records if good_read(r))
    gaps, done = [], start
    # stretches without a gap or a whole-list read in them, but with short ones
    partly, since, last, short_seen = [], None, None, False

    def close(until):
        if short_seen and until - since > timedelta(seconds=GAP_OVER):
            partly.append((since, until))

    for begin, finish, short in reads:
        if last is not None and (begin - last).total_seconds() > GAP_OVER:
            close(last)
            since, short_seen = None, False
        since = since or begin
        if short:
            short_seen = True
        else:
            close(begin)
            since, short_seen = finish, False
        last = finish
    if last is not None:
        close(last)
    for begin, finish, _ in reads:
        if done is not None and (begin - done).total_seconds() > GAP_OVER:
            gaps.append((done, begin))
        done = finish if done is None else max(done, finish)
    tail = end is not None and done is not None and (end - done).total_seconds() > GAP_OVER
    if tail and not reads:
        gaps, tail = [(done, end)], False

    def hhmm(t):
        return f"{t.astimezone(tz):%H:%M}"

    def asleep(a, b):  # for most of the gap: a short sleep doesn't explain a long one
        covered = sum(max(0.0, (min(b, datetime.fromisoformat(y)) - max(a, datetime.fromisoformat(x))).total_seconds())
                      for x, y in slept or ())
        return covered > (b - a).total_seconds() / 2

    said = []
    if gaps:
        said.append("Not recorded: " + ", ".join(
            f"{hhmm(a)}-{hhmm(b)}" + (" (the PC was asleep)" if asleep(a, b) else "") for a, b in gaps) + ".")
    if tail:
        said.append(f"Last reading {hhmm(done)}.")
    if partly:
        said.append("Only part of the list could be read: "
                    + ", ".join(f"{hhmm(a)}-{hhmm(b)}" for a, b in partly) + ".")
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
        if mem and mem[0] and rooms:
            rooms[-1]["members"].append({"name": mem[0], "joined": "not joined" not in mem[1].lower()})
    return rooms
