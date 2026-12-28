"""Sampling loop: for each due stream, read, store one cycle, repeat until end_at.

Never stops on a read failure: a missing window is recorded as `no_window` and
retried after RETRY_WAIT_S; any other exception is recorded as `error`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Protocol

from .schema import Cycle, RowState, Sample, fmt_ist, utcnow
from .store import SessionStore

RETRY_WAIT_S = 10.0


class WindowNotFound(Exception):
    """The Zoom Participants panel is not open or could not be found."""


class PanelReader(Protocol):
    def read(self) -> list[RowState]: ...


@dataclass
class SamplerStats:
    cycles: int = 0
    ok: int = 0
    no_window: int = 0
    errors: int = 0
    max_read_s: float = 0.0


@dataclass
class Stream:
    """One reader writing one store. `room` is the cycle room (ALL_ROOMS for the room list);
    a RowState with its own `room` overrides it per sample."""
    reader: PanelReader
    store: SessionStore
    room: str
    interval_s: float
    stats: SamplerStats = field(default_factory=SamplerStats)
    next_at: datetime | None = None
    n: int = 0
    last_status: str | None = None
    warned_slow: bool = False


def _read_once(s: Stream, clock: Callable[[], datetime], log: Callable[[str], None]) -> None:
    start = clock()
    rows: list[RowState] = []
    status, error = "ok", ""
    try:
        rows = s.reader.read()
    except WindowNotFound as e:
        status, error = "no_window", str(e)
    except Exception as e:  # keep sampling through any read failure
        status, error = "error", f"{type(e).__name__}: {e}"
    end = clock()
    expected = getattr(s.reader, "expected", None)
    if status == "ok" and isinstance(expected, int) and expected > len(rows):
        error = f"short: read {len(rows)} of {expected}"
    store = s.store
    samples = [Sample(store.session, store.observer, r.room or s.room, s.n, start, r.name, r.mic, r.camera,
                      r.speaking) for r in rows]
    store.append_cycle(
        Cycle(store.session, store.observer, s.room, s.n, start, end, len(samples), status, error[:300]), samples
    )

    read_s = (end - start).total_seconds()
    s.stats.cycles += 1
    s.stats.max_read_s = max(s.stats.max_read_s, read_s)
    if status == "ok":
        s.stats.ok += 1
    elif status == "no_window":
        s.stats.no_window += 1
    else:
        s.stats.errors += 1
    if status != s.last_status:
        detail = f" ({error})" if error else (f", {len(samples)} rows" if status == "ok" else "")
        log(f"{fmt_ist(start)} {store.observer} cycle {s.n}: {status}{detail}")
        s.last_status = status
    if status == "ok" and read_s > s.interval_s and not s.warned_slow:
        log(f"{store.observer}: read took {read_s:.1f}s, longer than its interval {s.interval_s}s; "
            "sampling as fast as reads allow")
        s.warned_slow = True

    s.n += 1
    if status == "ok":
        s.next_at = start + timedelta(seconds=s.interval_s)
    else:
        s.next_at = end + timedelta(seconds=max(s.interval_s, RETRY_WAIT_S))


def run_streams(
    streams: list[Stream],
    end_at: datetime,
    clock: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> dict[str, SamplerStats]:
    """Read whichever stream is due next, one at a time (UI Automation stays on one thread)."""
    now = clock()
    for s in streams:
        s.n = s.store.next_cycle()
        s.next_at = now
    while streams and clock() < end_at:
        s = min(streams, key=lambda x: x.next_at)
        wait = min((s.next_at - clock()).total_seconds(), (end_at - clock()).total_seconds())
        if wait > 0:
            sleep(wait)
            continue
        _read_once(s, clock, log)
    return {s.store.observer: s.stats for s in streams}


def run_sampler(
    reader: PanelReader,
    store: SessionStore,
    room: str,
    end_at: datetime,
    interval_s: float,
    clock: Callable[[], datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> SamplerStats:
    """Single-stream convenience wrapper around run_streams."""
    return run_streams([Stream(reader, store, room, interval_s)], end_at, clock, sleep, log)[store.observer]
