"""Turn one Participants-panel row's accessible text into a RowState.

Patterns come from [reader.patterns] in config.toml and are matched
case-insensitively. State text = the row's accessible name after the
participant name, plus its children's names, joined with " | ".
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .identity import normalize
from .schema import RowState

DEFAULT_PATTERNS = {
    "name": r"^(?P<name>[^,]+)",
    "strip": r"\s*\((?:host|co-host|me|guest)\)",
    "mic_on": r"audio unmuted|\bunmuted\b",
    "mic_off": r"audio muted|\bmuted\b",
    "camera_on": r"video on|camera on",
    "camera_off": r"video off|camera off",
    "speaking": r"speaking|talking",
}


@dataclass(frozen=True)
class RowPatterns:
    name: re.Pattern
    strip: re.Pattern
    mic_on: re.Pattern
    mic_off: re.Pattern
    camera_on: re.Pattern
    camera_off: re.Pattern
    speaking: re.Pattern | None

    @classmethod
    def from_config(cls, table: dict | None) -> "RowPatterns":
        merged = {**DEFAULT_PATTERNS, **(table or {})}
        supported = bool(merged.pop("speaking_supported", False))
        c = {k: re.compile(str(v), re.I) for k, v in merged.items()}
        return cls(c["name"], c["strip"], c["mic_on"], c["mic_off"], c["camera_on"], c["camera_off"],
                   c["speaking"] if supported else None)


def _tri(text: str, on: re.Pattern, off: re.Pattern) -> str:
    if on.search(text):
        return "on"
    if off.search(text):
        return "off"
    return "unknown"


def parse_row(accessible_name: str, child_names: list[str], patterns: RowPatterns) -> RowState | None:
    text = accessible_name or ""
    m = patterns.name.search(text)
    if not m:
        return None
    name = normalize(patterns.strip.sub("", m["name"]))
    if not name:
        return None
    state_text = " | ".join([text[m.end():], *child_names])
    if patterns.speaking is None:
        speaking = "unknown"
    else:
        speaking = "yes" if patterns.speaking.search(state_text) else "no"
    return RowState(name, _tri(state_text, patterns.mic_on, patterns.mic_off),
                    _tri(state_text, patterns.camera_on, patterns.camera_off), speaking)


def collect_pages(pages: Iterable[list[tuple[str, list[str]]]], patterns: RowPatterns) -> list[RowState]:
    """Merge rows from successive scroll positions. A name already collected on an
    earlier page is skipped; repeats within one page are kept (two people, same name)."""
    seen: set[str] = set()
    rows: list[RowState] = []
    for page in pages:
        parsed = [r for r in (parse_row(n, kids, patterns) for n, kids in page) if r]
        rows += [r for r in parsed if r.name not in seen]
        seen |= {r.name for r in parsed}
    return rows
