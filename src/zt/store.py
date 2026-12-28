"""Append-only CSV storage for observer data.

Layout: <data_dir>/sessions/<session>/<observer>/{samples,cycles}.csv.
Samples are written before their cycle row, so a crash between the two leaves
orphan samples whose cycle has no row: loaders drop them and next_cycle skips
their number. Unparseable (e.g. half-written) rows are skipped.
"""
from __future__ import annotations

import csv
import os
from pathlib import Path

from .schema import CYCLE_FIELDS, CYCLE_STATUSES, SAMPLE_FIELDS, Cycle, Sample, from_iso, to_iso


class SessionStore:
    def __init__(self, data_dir: Path | str, session: str, observer: str) -> None:
        self.session = session
        self.observer = observer
        self.dir = Path(data_dir) / "sessions" / session / observer
        self.dir.mkdir(parents=True, exist_ok=True)
        self.samples_path = self.dir / "samples.csv"
        self.cycles_path = self.dir / "cycles.csv"

    def next_cycle(self) -> int:
        highest = -1
        for path in (self.cycles_path, self.samples_path):
            for row in _read_rows(path):
                try:
                    highest = max(highest, int(row["cycle"]))
                except (KeyError, TypeError, ValueError):
                    continue
        return highest + 1

    def append_cycle(self, cycle: Cycle, samples: list[Sample]) -> None:
        if samples:
            _append(self.samples_path, SAMPLE_FIELDS, [_sample_row(s) for s in samples])
        _append(self.cycles_path, CYCLE_FIELDS, [_cycle_row(cycle)])


def load_session(data_dir: Path | str, session: str) -> tuple[list[Cycle], list[Sample]]:
    root = Path(data_dir) / "sessions" / session
    cycles: list[Cycle] = []
    samples: list[Sample] = []
    if not root.is_dir():
        return cycles, samples
    for obs_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        obs_cycles = [c for c in map(_parse_cycle, _read_rows(obs_dir / "cycles.csv")) if c]
        ok = {c.cycle for c in obs_cycles if c.status == "ok"}
        cycles += obs_cycles
        samples += [s for s in map(_parse_sample, _read_rows(obs_dir / "samples.csv")) if s and s.cycle in ok]
    return cycles, samples


def _append(path: Path, fields: list[str], rows: list[dict]) -> None:
    new = not path.exists() or path.stat().st_size == 0
    if not new:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            needs_newline = f.read(1) != b"\n"
        if needs_newline:  # previous write was cut off mid-row
            with open(path, "ab") as f:
                f.write(b"\r\n")
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        if new:
            writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())


def _read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        return list(csv.DictReader(f))


def _sample_row(s: Sample) -> dict:
    return {
        "session": s.session, "observer": s.observer, "room": s.room, "cycle": str(s.cycle),
        "ts": to_iso(s.ts), "name": s.name, "mic": s.mic, "camera": s.camera, "speaking": s.speaking,
    }


def _cycle_row(c: Cycle) -> dict:
    return {
        "session": c.session, "observer": c.observer, "room": c.room, "cycle": str(c.cycle),
        "start_ts": to_iso(c.start_ts), "end_ts": to_iso(c.end_ts), "rows": str(c.rows),
        "status": c.status, "error": c.error,
    }


def _parse_cycle(row: dict) -> Cycle | None:
    try:
        cycle = Cycle(
            row["session"], row["observer"], row["room"], int(row["cycle"]),
            from_iso(row["start_ts"]), from_iso(row["end_ts"]), int(row["rows"]),
            row["status"], row.get("error") or "",
        )
    except (KeyError, TypeError, ValueError):
        return None
    return cycle if cycle.status in CYCLE_STATUSES else None


def _parse_sample(row: dict) -> Sample | None:
    try:
        return Sample(
            row["session"], row["observer"], row["room"], int(row["cycle"]), from_iso(row["ts"]),
            row["name"], row["mic"], row["camera"], row["speaking"],
        )
    except (KeyError, TypeError, ValueError):
        return None
