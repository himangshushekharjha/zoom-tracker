"""Volunteer scribe form: Google Form -> linked Sheet -> "Publish to web" as CSV.

Scribes enter IDs (the number after "Name – ID"), never free-text names.
"""
from __future__ import annotations

import csv
import re
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

COLUMNS = {
    "session": "Session date",
    "room": "Room number",
    "scribe": "Your ID",
    "present": "IDs present",
    "spoke": "IDs who spoke",
    "camera": "IDs with camera on",
}


@dataclass(frozen=True)
class ScribeRow:
    session: str
    room: str
    scribe_id: str | None
    present: frozenset[str]
    spoke: frozenset[str]
    camera: frozenset[str]


def parse_ids(text: str | None) -> frozenset[str]:
    return frozenset(str(int(tok)) for tok in re.findall(r"\d+", text or ""))


def parse_scribe_csv(path: Path | str, session: str) -> tuple[list[ScribeRow], list[str]]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = [(h or "").strip() for h in (reader.fieldnames or [])]
        missing = [c for c in COLUMNS.values() if c not in headers]
        if missing:
            raise ValueError(f"scribe CSV is missing columns: {', '.join(missing)}")
        raw_rows = [
            {(k or "").strip(): (v if isinstance(v, str) else "") for k, v in row.items()}
            for row in reader
        ]

    rows: list[ScribeRow] = []
    warnings: list[str] = []
    per_room: Counter[str] = Counter()
    for line, row in enumerate(raw_rows, start=2):
        if row[COLUMNS["session"]].strip() != session:
            continue
        room_text = row[COLUMNS["room"]].strip()
        if not room_text.isdigit():
            warnings.append(f"Scribe form line {line}: room number {room_text!r} is not a number; skipped.")
            continue
        room = f"room-{int(room_text)}"
        scribe_match = re.search(r"\d+", row[COLUMNS["scribe"]])
        scribe_id = str(int(scribe_match.group())) if scribe_match else None
        spoke = parse_ids(row[COLUMNS["spoke"]])
        camera = parse_ids(row[COLUMNS["camera"]])
        present = parse_ids(row[COLUMNS["present"]]) | spoke | camera | ({scribe_id} if scribe_id else set())
        per_room[room] += 1
        rows.append(ScribeRow(session, room, scribe_id, frozenset(present), spoke, camera))

    for room, count in sorted(per_room.items(), key=lambda kv: int(kv[0].split("-")[1])):
        if count > 1:
            warnings.append(f"{room} has {count} scribe submissions; they were combined.")
    if not rows:
        warnings.append(f"No scribe submissions for {session}.")
    return rows, warnings


def fetch_scribe_csv(url: str, dest: Path | str, opener=urllib.request.urlopen, timeout: float = 30) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with opener(url, timeout=timeout) as resp:
        data = resp.read()
    dest.write_bytes(data)
    return dest
