"""Who came, what was decided about the names the class list doesn't know, and the text for WhatsApp.

Choices are kept per seminar in <data>/rosters/<slug>.choices.json, so they hold for the next session too:
  person   {Zoom name: class-list name}  (also added to the class list as an alias)
  guest    {Zoom name: guest name}       the same name, or another guest's: "same guest as"
  skip     [name]                        "Don't count": a class-list name or a Zoom name
  aliased  {Zoom name: class-list name}  aliases a choice added here, the only ones "undo" takes out again
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import class_list
import roster as rostermod
import session_store as store

ACTIONS = ("person", "guest", "skip", "undo")
_TEAM = ("host", "leader", "assistant")
_LEADING = re.compile(r"^(?:(?![(\[{])[\W\d_])+")  # symbols and numbers in front of a name
_LOCK = threading.Lock()  # one read-change-write at a time


class Damaged(ValueError):
    """The choices file is not what this module writes."""


@dataclass
class Attendance:
    attended: list[str]
    not_joined: list[str]
    skipped: list[str]
    guests: list[str]
    team: list[str]        # hosts and helpers known only by their Zoom symbol
    unknown: list[dict]    # {"name", "suggest": [str], "maybe_guest": bool}


def _shown(name: str) -> str:
    return _LEADING.sub("", name).strip() or name


def _key(name: str) -> str:
    """What makes two spellings one guest: the part before "/", without symbols and leading numbers."""
    part = rostermod.guest_part(name)
    part = rostermod.plain(name) if part is None else part
    return " ".join(_LEADING.sub("", part).split()).casefold() or name.casefold()


def _zoom_kind(p: dict) -> str | None:
    """The role Zoom itself shows. A live.json without "zoom_kind" has only "kind", which may have come from a
    class-list match that no longer holds: believe it only if the name starts with a symbol."""
    if "zoom_kind" in p:
        return p["zoom_kind"]
    first = p["name"].lstrip()[:1]
    return p.get("kind") if first and not first.isalnum() else None


def _by_name(names) -> list:
    return sorted(names, key=lambda n: (n.casefold(), n))


# ---- counting ------------------------------------------------------------------------------------------

def _joined(zoom_people: list) -> list:
    """The Zoom names that joined, the longest unseen first, so that the latest spelling of a guest wins."""
    found = [p for p in zoom_people if isinstance(p, dict) and p.get("joined")
             and isinstance(p.get("name"), str) and p["name"].strip()]
    return sorted(found, key=lambda p: str(p.get("last") or ""))


def _guests(choices: dict) -> tuple[dict, dict]:
    """(guest key -> the key it counts under, key -> the name it was given)."""
    under, label = {}, {}
    for name, target in choices["guest"].items():
        under[_key(name)] = _key(target)
        label.setdefault(_key(name), name)
        label[_key(target)] = target
    return under, label


def _root(under: dict, key: str) -> str:
    """Follow "same guest as" through the accepted guests."""
    seen = [key]
    while (step := under.get(seen[-1], seen[-1])) != seen[-1] and step in under:
        if step in seen:  # a circle, only by hand in the file
            return min(seen)
        seen.append(step)
    return seen[-1]


def _suggest(roster, name: str, attended: set) -> list:
    wanted = rostermod.norm(name)
    words = {w for w in wanted.split() if len(w) >= 4}
    found = []
    for person in roster.people.values():
        forms = [rostermod.norm(f) for f in (person.name, *person.aliases)]
        score = max(rostermod.score(wanted, f) for f in forms)
        if score >= 0.6 or any(words & set(f.split()) for f in forms):
            found.append((person.name in attended, -score, person.name.casefold(), person.name))
    return [f[-1] for f in sorted(found)[:3]]


def summarise(zoom_people: list[dict], roster: rostermod.Roster | None, choices: dict) -> Attendance:
    people = _joined(zoom_people)
    listed = roster.people if roster else {}
    matches = rostermod.match_detail(roster, [p["name"] for p in people]) if roster else {}
    skip = set(choices["skip"])
    skip_keys = {_key(s) for s in skip}
    under, label = _guests(choices)

    attended, skipped, guests, team, unknown = {}, set(), {}, set(), []
    for p in people:
        name = p["name"]
        chosen = choices["person"].get(name)
        key = _key(name)
        match, score, _ = (chosen, 1.0, "") if chosen in listed else matches.get(name, (None, 0.0, ""))
        if score < 1.0 and key in under:  # an accepted guest who only looks like someone on the list
            match = None
        if name in skip or (match in skip if match else key in skip_keys):
            skipped.add(match or _shown(name))
        elif match:
            attended[match] = match
        elif key in under:
            spellings = guests.setdefault(_root(under, key), {})
            spellings[key] = name
        elif _zoom_kind(p) in _TEAM:
            team.add(_shown(name))
        elif not roster and not rostermod.is_guest_name(name):
            attended[key] = _shown(name)
        else:
            unknown.append(name)

    skipped = (skipped | (skip & set(listed))) - set(attended.values())  # one device skipped, another counted
    return Attendance(
        attended=_by_name(attended.values()),
        not_joined=_by_name(n for n in listed if n not in attended and n not in skipped),
        skipped=_by_name(skipped),
        guests=_by_name(_shown(spellings.get(root) or label[root]) for root, spellings in guests.items()),
        team=_by_name(team),
        unknown=[{"name": n, "suggest": _suggest(roster, n, set(attended)) if roster else [],
                  "maybe_guest": rostermod.is_guest_name(n)} for n in _by_name(unknown)])


def applied(choices: dict, zoom_people: list, roster) -> list:
    """The saved choices that bear on this session, to be shown and undone: {"name", "label"}."""
    names = {p["name"] for p in _joined(zoom_people)}
    keys = {_key(n) for n in names}
    listed = roster.people if roster else {}
    found = [(n, f"Not counted: {n}") for n in choices["skip"] if n in listed or _key(n) in keys]
    found += [(n, f"{n} is {p}") for n, p in choices["person"].items() if n in names]
    under, _ = _guests(choices)
    for n, target in choices["guest"].items():
        key = _key(n)
        if key in keys or _root(under, key) in keys:
            same = _key(target) == key
            found.append((n, f"Guest: {_shown(n)}" if same else f"{_shown(n)} is the same guest as {_shown(target)}"))
    return [{"name": n, "label": text} for n, text in sorted(found, key=lambda f: f[1].casefold())]


def whatsapp_text(a: Attendance, seminar: str, day: str) -> str:
    blocks = [f"*{seminar} – {day}*\nAttended: *{len(a.attended)}*\nGuests: *{len(a.guests)}*"]
    for title, names in (("Attended", a.attended), ("Guests", a.guests)):
        if names:
            blocks.append("\n".join([f"*{title} ({len(names)})*", *(f"{i}. {n}" for i, n in enumerate(names, 1))]))
    return "\n\n".join(blocks)


# ---- the saved choices ---------------------------------------------------------------------------------

def choices_path(root: Path, seminar: str) -> Path:
    return Path(root) / "rosters" / f"{store.seminar_slug(seminar)}.choices.json"


def _empty() -> dict:
    return {"guest": {}, "person": {}, "skip": [], "aliased": {}}


def read_choices(root: Path, seminar: str) -> dict:
    """Damaged if the file's content is wrong, OSError if it can't be read: neither is "no choices"."""
    path = choices_path(root, seminar)
    try:
        text = store._retry(lambda: path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _empty()
    except UnicodeDecodeError:
        raise Damaged(path.name) from None
    try:
        data = {**_empty(), **json.loads(text)}
        good = isinstance(data["skip"], list) and all(isinstance(n, str) for n in data["skip"]) and all(
            isinstance(data[k], dict) and all(isinstance(v, str) for v in data[k].values())
            for k in ("guest", "person", "aliased"))
    except (ValueError, TypeError, RecursionError):
        good = False
    if not good:
        raise Damaged(path.name)
    return data


def _set_aside(path: Path) -> None:
    """Keep a damaged file beside the new one. OSError, and nothing is written, if it can't be kept."""
    data = store._retry(path.read_bytes)
    with path.with_name(f"{path.stem}.{datetime.now():%Y%m%d-%H%M%S-%f}.bak.json").open("xb") as f:
        f.write(data)


def _on_list(root: Path, seminar: str, person: str) -> bool:
    return any(r["name"] == person for r in class_list.read(root, seminar))


def _forget(root: Path, seminar: str, choices: dict, name: str) -> None:
    """Drop what was decided about `name`, and the alias that decision added."""
    if name in choices["skip"]:
        choices["skip"].remove(name)
    choices["person"].pop(name, None)
    person = choices["aliased"].pop(name, None)
    if person and _on_list(root, seminar, person):  # else there is nothing left to take out
        class_list.remove_alias(root, seminar, person, name)
    for other in [n for n in choices["guest"] if _key(n) == _key(name)]:
        del choices["guest"][other]


def choose(root: Path, seminar: str, name: str, action: str, person: str | None = None) -> None:
    """Save one decision about `name`. "undo" takes back the latest: a skip first, then a merge, then the guest."""
    if action not in ACTIONS:
        raise ValueError(f"not an action: {action!r}")
    with _LOCK:
        try:
            choices = read_choices(root, seminar)
        except Damaged:
            _set_aside(choices_path(root, seminar))
            choices = _empty()
        added = None
        if action == "skip":
            if name not in choices["skip"]:
                choices["skip"].append(name)
        elif action == "undo":
            if name in choices["skip"]:
                choices["skip"].remove(name)
            else:
                merged = name in choices["guest"] and _key(choices["guest"][name]) != _key(name)
                _forget(root, seminar, choices, name)
                if merged:
                    choices["guest"][name] = name
        elif action == "person":
            if not (person and _on_list(root, seminar, person)):
                raise class_list.ListError(f"{person or 'That person'} is not on the class list.")
            _forget(root, seminar, choices, name)
            if class_list.add_alias(root, seminar, person, name):
                choices["aliased"][name] = added = person
            choices["person"][name] = person
        else:
            target = person or name
            if _key(target) != _key(name):
                under, _ = _guests(choices)
                if _root(under, _key(target)) == _key(name):
                    raise class_list.ListError("They are already counted as one guest.")
                if _key(target) not in under:
                    choices["guest"][target] = target
            _forget(root, seminar, choices, name)
            choices["guest"][name] = target
        try:
            path = choices_path(root, seminar)
            path.parent.mkdir(parents=True, exist_ok=True)
            store.write_json(path, choices)
        except OSError:
            if added:
                class_list.remove_alias(root, seminar, added, name)
            raise
