"""Display-name parsing and roster matching.

Display names are the identity key because Zoom's internal IDs change on room
moves. The required naming rule is "Name – ID"; anything doubtful is flagged.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .schema import Sample

NAME_ID_RE = re.compile(r"^(?P<name>.*?\S)\s*[-–—]\s*(?P<id>\d{1,6})$")


@dataclass(frozen=True)
class Identity:
    key: str
    name: str
    id: str | None
    flags: tuple[str, ...] = ()


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def norm_id(text: str) -> str:
    return str(int(text))


def parse_display_name(display: str) -> tuple[str, str | None]:
    clean = normalize(display)
    m = NAME_ID_RE.match(clean)
    if not m:
        return clean, None
    return m["name"], norm_id(m["id"])


def load_roster(path: Path | str | None) -> dict[str, str]:
    if path is None or not Path(path).exists():
        return {}
    roster: dict[str, str] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            raw_id = (row.get("id") or "").strip()
            if raw_id.isdigit():
                roster[norm_id(raw_id)] = normalize(row.get("name") or "")
    return roster


def identity_for_id(pid: str, roster: dict[str, str]) -> Identity:
    flags = ("id_not_in_roster",) if roster and pid not in roster else ()
    return Identity("id:" + pid, roster.get(pid, f"(ID {pid})"), pid, flags)


def resolve(displays: Iterable[str], roster: dict[str, str]) -> dict[str, Identity]:
    parsed = {d: parse_display_name(d) for d in set(displays)}
    names_by_id: dict[str, set[str]] = defaultdict(set)
    for name, pid in parsed.values():
        if pid is not None:
            names_by_id[pid].add(name.casefold())
    out: dict[str, Identity] = {}
    for display, (name, pid) in parsed.items():
        if pid is None:
            # Only a roster makes the "Name – ID" rule enforceable; without one, don't flag everyone.
            flags = ("nonconforming_name",) if roster else ()
            out[display] = Identity("name:" + name.casefold(), name, None, flags)
            continue
        flags = []
        if roster and pid not in roster:
            flags.append("id_not_in_roster")
        elif roster and roster[pid].casefold() != name.casefold():
            flags.append("name_differs_from_roster")
        if len(names_by_id[pid]) > 1:
            flags.append("id_used_by_multiple_names")
        out[display] = Identity("id:" + pid, roster.get(pid, name), pid, tuple(flags))
    return out


def duplicate_names_in_cycle(samples: Iterable[Sample]) -> set[str]:
    counts = Counter((s.observer, s.cycle, s.name) for s in samples)
    return {name for (_, _, name), n in counts.items() if n > 1}
