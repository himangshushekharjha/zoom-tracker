"""Convert tools/record_raw.py output (panel.jsonl, rooms.jsonl) into the session store."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .rooms_parser import RoomPatterns, collect_room_pages
from .row_parser import RowPatterns, collect_pages
from .schema import ALL_ROOMS, Cycle, Sample
from .store import SessionStore

_STATUS = {"ok": "ok", "no_list": "no_window", "error": "error"}
_ROW_TYPES = ("TreeItemControl", "ListItemControl")


def _lines(path: Path):
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue  # a line cut off by a crash


def _store(data_dir: Path, session: str, observer: str) -> SessionStore:
    store = SessionStore(data_dir, session, observer)
    if store.cycles_path.exists():
        raise FileExistsError(f"{store.cycles_path} already exists; refusing to import twice")
    return store


def _write(store: SessionStore, room: str, n: int, start: datetime, end: datetime, status: str, error: str, rows):
    samples = [Sample(store.session, store.observer, r.room or room, n, start, r.name, r.mic, r.camera, r.speaking)
               for r in rows]
    store.append_cycle(Cycle(store.session, store.observer, room, n, start, end, len(samples), status, error), samples)


def import_raw(raw_dir: Path, data_dir: Path, session: str, observer: str, room: str,
               panel_patterns: RowPatterns, room_patterns: RoomPatterns, rooms_suffix: str = "-rooms",
               include_rooms: bool = False) -> tuple[int, int]:
    raw_dir, data_dir = Path(raw_dir), Path(data_dir)
    panel_store = _store(data_dir, session, observer)
    rooms_path = raw_dir / "rooms.jsonl"
    rooms_store = _store(data_dir, session, observer + rooms_suffix) if include_rooms and rooms_path.exists() else None

    panel_n = 0
    for rec in _lines(raw_dir / "panel.jsonl"):
        start = datetime.fromisoformat(rec["ts"])
        end = start + timedelta(seconds=float(rec.get("read_s", 0)))
        status = _STATUS.get(rec.get("status"), "error")
        rows = collect_pages([[(item, []) for item in rec.get("items", [])]], panel_patterns) if status == "ok" else []
        error = str(rec.get("error", ""))[:300]
        expected = rec.get("expected")
        if status == "ok" and isinstance(expected, int) and expected > len(rows):
            error = f"short: read {len(rows)} of {expected}"
        _write(panel_store, room, panel_n, start, end, status, error, rows)
        panel_n += 1

    rooms_n = 0
    if rooms_store is not None:
        for rec in _lines(rooms_path):
            ts = datetime.fromisoformat(rec["ts"])
            status = _STATUS.get(rec.get("status"), "error")
            page = [name for _, kind, name in rec.get("nodes", []) if kind in _ROW_TYPES]
            rows = collect_room_pages([page], room_patterns) if status == "ok" else []
            _write(rooms_store, ALL_ROOMS, rooms_n, ts, ts, status, str(rec.get("error", ""))[:300], rows)
            rooms_n += 1
    return panel_n, rooms_n
