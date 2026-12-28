"""Turn per-cycle samples into time intervals.

Each ok cycle covers a slot from its start to the next ok cycle's start; the
last cycle of a segment ends at its own end_ts. Consecutive ok cycles more than
max_cycle_gap_s apart (end of one to start of the next) split the timeline into
segments; the hole is an observer Gap (unknown), never absence.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from .schema import Cycle, Sample

KINDS = ("presence", "camera", "unmuted", "speaking")
_NONE = (False, False, False, False)


@dataclass(frozen=True)
class Interval:
    name: str
    room: str
    kind: str
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


@dataclass(frozen=True)
class Gap:
    observer: str
    room: str
    start: datetime
    end: datetime


def _states(s: Sample) -> tuple[bool, bool, bool, bool]:
    return (True, s.camera == "on", s.mic == "on", s.speaking == "yes")


def _segments(ok: list[Cycle], max_gap_s: float):
    segments: list[list[Cycle]] = []
    holes: list[tuple[datetime, datetime]] = []
    for c in sorted(ok, key=lambda c: (c.start_ts, c.cycle)):
        if segments and (c.start_ts - segments[-1][-1].end_ts).total_seconds() <= max_gap_s:
            segments[-1].append(c)
        else:
            if segments:
                holes.append((segments[-1][-1].end_ts, c.start_ts))
            segments.append([c])
    return segments, holes


def _runs(flags: list[bool], merge_false: int) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    for i, on in enumerate(flags):
        if not on:
            continue
        if runs and i - runs[-1][1] - 1 <= merge_false:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs


def build_intervals(
    cycles: list[Cycle], samples: list[Sample], max_cycle_gap_s: float = 60.0, turn_merge_cycles: int = 1,
    window_start: datetime | None = None, window_end: datetime | None = None,
) -> tuple[list[Interval], list[Gap]]:
    # (observer, cycle) -> (sample room, name) -> states. Sample room == cycle room for the
    # Participants stream; the room-list stream (cycle room ALL_ROOMS) has one room per sample.
    per_cycle: dict[tuple[str, int], dict[tuple[str, str], tuple[bool, ...]]] = defaultdict(dict)
    for s in samples:
        cell = per_cycle[(s.observer, s.cycle)]
        current = cell.get((s.room, s.name), _NONE)
        cell[(s.room, s.name)] = tuple(a or b for a, b in zip(current, _states(s)))

    ok_by_stream: dict[tuple[str, str], list[Cycle]] = defaultdict(list)
    for c in cycles:
        if c.status == "ok":
            ok_by_stream[(c.observer, c.room)].append(c)

    failed_by_stream: dict[tuple[str, str], list[Cycle]] = defaultdict(list)
    for c in cycles:
        if c.status != "ok":
            failed_by_stream[(c.observer, c.room)].append(c)

    intervals: list[Interval] = []
    gaps: list[Gap] = []
    for (observer, room), ok in sorted(ok_by_stream.items()):
        segments, holes = _segments(ok, max_cycle_gap_s)
        gaps += [Gap(observer, room, a, b) for a, b in holes]
        first, last = segments[0][0], segments[-1][-1]
        failed = failed_by_stream.get((observer, room), [])
        # An outage at the edge of the session window is unknown time, not a login or logout.
        if (window_start is not None and (first.start_ts - window_start).total_seconds() > max_cycle_gap_s
                and any(window_start <= f.start_ts < first.start_ts for f in failed)):
            gaps.append(Gap(observer, room, window_start, first.start_ts))
        if window_end is not None and (window_end - last.end_ts).total_seconds() > max_cycle_gap_s:
            gaps.append(Gap(observer, room, last.end_ts, window_end))
        for seg in segments:
            slots = [(c.start_ts, seg[i + 1].start_ts if i + 1 < len(seg) else c.end_ts) for i, c in enumerate(seg)]
            states = [per_cycle.get((observer, c.cycle), {}) for c in seg]
            for sample_room, name in sorted({key for st in states for key in st}):
                for k, kind in enumerate(KINDS):
                    flags = [st.get((sample_room, name), _NONE)[k] for st in states]
                    merge = turn_merge_cycles if kind == "speaking" else 0
                    for i, j in _runs(flags, merge):
                        intervals.append(Interval(name, sample_room, kind, slots[i][0], slots[j][1]))
    return intervals, gaps
