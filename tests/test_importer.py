import json

import pytest
from factories import SESSION

from zt.importer import import_raw
from zt.rooms_parser import RoomPatterns
from zt.row_parser import RowPatterns
from zt.store import load_session

PANEL = [
    {"status": "no_list", "ts": "2026-11-04T13:20:00.000+00:00", "read_s": 0.5, "items": []},
    {"status": "ok", "ts": "2026-11-04T13:30:00.000+00:00", "read_s": 1.9, "items": [
        "# Priya Sharma,(Host), Computer audio muted,Video on, Press tab for more options",
        "^ Ravi Kumar, Computer audio unmuted,Video off, Press tab for more options"]},
]
ROOMS = [{"status": "ok", "ts": "2026-11-04T15:50:00.000+00:00", "nodes": [
    [3, "TextControl", "Breakout Rooms"], [4, "TreeItemControl", "Room 3 (1)"],
    [5, "TreeItemControl", "# Priya Sharma"], [5, "ButtonControl", "Join"]]}]


def _raw(tmp_path, rooms=True):
    raw = tmp_path / "raw" / SESSION
    raw.mkdir(parents=True)
    (raw / "panel.jsonl").write_text("\n".join(json.dumps(r) for r in PANEL) + "\n", encoding="utf-8")
    if rooms:
        (raw / "rooms.jsonl").write_text("\n".join(json.dumps(r) for r in ROOMS) + "\n", encoding="utf-8")
    return raw


def test_import_panel_and_rooms(tmp_path):
    counts = import_raw(_raw(tmp_path), tmp_path / "data", SESSION, "laptop-1", "session",
                        RowPatterns.from_config({}), RoomPatterns.from_config({}), include_rooms=True)
    assert counts == (2, 1)
    cycles, samples = load_session(tmp_path / "data", SESSION)
    assert [(c.observer, c.room, c.status) for c in cycles] == [
        ("laptop-1", "session", "no_window"), ("laptop-1", "session", "ok"), ("laptop-1-rooms", "*", "ok")]
    panel = [(s.name, s.mic, s.camera) for s in samples if s.observer == "laptop-1"]
    assert panel == [("# Priya Sharma", "off", "on"), ("^ Ravi Kumar", "on", "off")]
    assert [(s.name, s.room) for s in samples if s.observer == "laptop-1-rooms"] == [("# Priya Sharma", "room-3")]
    ok = cycles[1]
    assert (ok.end_ts - ok.start_ts).total_seconds() == pytest.approx(1.9)


def test_rooms_file_is_optional(tmp_path):
    counts = import_raw(_raw(tmp_path, rooms=False), tmp_path / "data", SESSION, "laptop-1", "session",
                        RowPatterns.from_config({}), RoomPatterns.from_config({}))
    assert counts == (2, 0)


def test_import_refuses_to_double(tmp_path):
    raw = _raw(tmp_path)
    args = (raw, tmp_path / "data", SESSION, "laptop-1", "session",
            RowPatterns.from_config({}), RoomPatterns.from_config({}))
    import_raw(*args)
    with pytest.raises(FileExistsError):
        import_raw(*args)


def test_import_flags_short_reads(tmp_path):
    raw = _raw(tmp_path, rooms=False)
    recs = [dict(PANEL[1], expected=40), dict(PANEL[1], expected=2)]
    (raw / "panel.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    import_raw(raw, tmp_path / "data", SESSION, "laptop-1", "session",
               RowPatterns.from_config({}), RoomPatterns.from_config({}))
    cycles, _ = load_session(tmp_path / "data", SESSION)
    assert [c.error for c in cycles] == ["short: read 2 of 40", ""]


def test_rooms_are_skipped_unless_requested(tmp_path):
    counts = import_raw(_raw(tmp_path), tmp_path / "data", SESSION, "laptop-1", "session",
                        RowPatterns.from_config({}), RoomPatterns.from_config({}))
    assert counts == (2, 0)
    cycles, _ = load_session(tmp_path / "data", SESSION)
    assert {c.observer for c in cycles} == {"laptop-1"}
