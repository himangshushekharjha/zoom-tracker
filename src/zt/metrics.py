"""Per-person metrics from intervals, plus scribe marks and the breakout rule.

Breakout rule: if a person's last session-room presence ends within
breakout_start +/- breakout_tolerance_s, they left for the breakout; that is
not a logout. The note says what else we know about them.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .identity import Identity, duplicate_names_in_cycle, identity_for_id
from .intervals import Interval
from .schema import Sample
from .scribe import ScribeRow

NOTE_OBSERVED = "in discussion room (observed)"
NOTE_SCRIBE = "in discussion room per scribe; logout ≈ breakout end"
NOTE_UNKNOWN = "left session room at breakout; room unknown"
NOTE_SCRIBE_ONLY = "seen only by scribe"

Span = tuple[datetime, datetime]


@dataclass(frozen=True)
class MetricsConfig:
    session_room: str
    breakout_start: datetime
    breakout_end: datetime
    breakout_tolerance_s: float = 600
    room_move_merge_s: float = 120
    silent_min: float = 10


@dataclass
class RoomStats:
    present_min: float = 0.0
    camera_min: float = 0.0
    unmuted_min: float = 0.0
    unmute_count: int = 0
    talk_min: float | None = None
    turns: int | None = None
    talk_share: float | None = None
    silent: bool | None = None


@dataclass
class PersonMetrics:
    key: str
    name: str
    id: str | None
    display_names: list[str]
    flags: list[str]
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    last_seen_approx: bool = False
    logout_note: str = ""
    returned_after_breakout: bool = False
    ranges: list[Span] = field(default_factory=list)
    rooms: dict[str, RoomStats] = field(default_factory=dict)
    scribe: dict[str, dict[str, bool]] = field(default_factory=dict)


def union(spans: list[Span], merge_gap_s: float = 0.0) -> list[Span]:
    out: list[Span] = []
    for a, b in sorted(spans):
        if out and (a - out[-1][1]).total_seconds() <= merge_gap_s:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def minutes(spans: list[Span]) -> float:
    return sum((b - a).total_seconds() for a, b in spans) / 60


def compute(
    intervals: list[Interval],
    samples: list[Sample],
    identities: dict[str, Identity],
    scribe_rows: list[ScribeRow],
    roster: dict[str, str],
    cfg: MetricsConfig,
) -> list[PersonMetrics]:
    speaking_known = {s.room for s in samples if s.speaking != "unknown"}
    dupes = duplicate_names_in_cycle(samples)

    spans: dict[str, dict[str, dict[str, list[Span]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    displays: dict[str, set[str]] = defaultdict(set)
    flags: dict[str, set[str]] = defaultdict(set)
    idents: dict[str, Identity] = {}
    for iv in intervals:
        ident = identities[iv.name]
        spans[ident.key][iv.room][iv.kind].append((iv.start, iv.end))
        displays[ident.key].add(iv.name)
        flags[ident.key].update(ident.flags)
        if iv.name in dupes:
            flags[ident.key].add("same_name_seen_twice_at_once")
        idents.setdefault(ident.key, ident)

    marks: dict[str, dict[str, dict[str, bool]]] = defaultdict(dict)
    for row in scribe_rows:
        for pid in row.present:
            mark = marks["id:" + pid].setdefault(row.room, {"spoke": False, "camera": False})
            mark["spoke"] |= pid in row.spoke
            mark["camera"] |= pid in row.camera

    people: list[PersonMetrics] = []
    for key in sorted(set(spans) | set(marks)):
        ident = idents.get(key)
        if ident is None:  # only a scribe saw this ID
            ident = identity_for_id(key.removeprefix("id:"), roster)
            flags[key].update(ident.flags)
            flags[key].add("scribe_only")
        person = PersonMetrics(key, ident.name, ident.id, sorted(displays[key]), sorted(flags[key]),
                               scribe=marks.get(key, {}))
        by_room = spans.get(key, {})
        for room, kinds in by_room.items():
            person.rooms[room] = _room_stats(kinds, room in speaking_known, cfg)
        _presence(person, by_room, cfg)
        people.append(person)

    _talk_share(people)
    people.sort(key=lambda p: (p.name.casefold(), p.key))
    return people


def _room_stats(kinds: dict[str, list[Span]], speaking_known: bool, cfg: MetricsConfig) -> RoomStats:
    unmuted = union(kinds.get("unmuted", []))
    st = RoomStats(
        present_min=minutes(union(kinds.get("presence", []))),
        camera_min=minutes(union(kinds.get("camera", []))),
        unmuted_min=minutes(unmuted),
        unmute_count=len(unmuted),
    )
    if speaking_known:
        talk = union(kinds.get("speaking", []))
        st.talk_min = minutes(talk)
        st.turns = len(talk)
        st.silent = st.present_min >= cfg.silent_min and st.turns == 0
    return st


def _presence(person: PersonMetrics, by_room: dict[str, dict[str, list[Span]]], cfg: MetricsConfig) -> None:
    if not by_room:
        person.logout_note = NOTE_SCRIBE_ONLY
        return
    every = [sp for kinds in by_room.values() for sp in kinds.get("presence", [])]
    person.ranges = union(every, cfg.room_move_merge_s)
    if person.ranges:
        person.first_seen, person.last_seen = person.ranges[0][0], person.ranges[-1][1]

    session = union(by_room[cfg.session_room].get("presence", [])) if cfg.session_room in by_room else []
    if not session:
        return
    tol = timedelta(seconds=cfg.breakout_tolerance_s)
    lo, hi = cfg.breakout_start - tol, cfg.breakout_start + tol
    person.returned_after_breakout = session[0][0] < cfg.breakout_start and any(a > hi for a, _ in session)
    if not (lo <= session[-1][1] <= hi):
        return
    if any(room != cfg.session_room for room in by_room):
        person.logout_note = NOTE_OBSERVED
    elif person.scribe:
        person.logout_note = NOTE_SCRIBE
        person.last_seen = max(person.last_seen, cfg.breakout_end)
        person.last_seen_approx = True
    else:
        person.logout_note = NOTE_UNKNOWN


def _talk_share(people: list[PersonMetrics]) -> None:
    totals: dict[str, float] = defaultdict(float)
    for p in people:
        for room, st in p.rooms.items():
            if st.talk_min:
                totals[room] += st.talk_min
    for p in people:
        for room, st in p.rooms.items():
            if st.talk_min is not None and totals[room] > 0:
                st.talk_share = st.talk_min / totals[room]
