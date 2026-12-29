"""Who came, what was decided about the names the class list doesn't know, and the text for WhatsApp.

Choices are kept per seminar in <data>/rosters/<slug>.choices.json, so they hold for the next session too:
  person   {Zoom name: class-list name}  (also added to the class list as an alias)
  guest    {Zoom name: guest name}       the same name, or another guest's: "same guest as"
  skip     [name]                        "Don't count": a class-list name or a Zoom name
  count    [Zoom name]                   "Count as participant": a helper known only by a symbol
  aliased  {Zoom name: class-list name}  aliases a choice added here, the only ones "undo" takes out again
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import class_list
import roster as rostermod
import session_store as store

ACTIONS = ("person", "guest", "skip", "count", "undo")
_TEAM = ("host", "leader", "assistant")
CLOSE = 0.75  # how like a name must be to be suggested at all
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
    unknown: list[dict]    # {"name", "suggest": [str], "maybe_guest": bool, "note": str}
    helpers: list[dict] = field(default_factory=list)  # of team, those a choice may move: as unknown, plus "shown"
    who: dict = field(default_factory=dict)  # Zoom name -> (bucket, identity, name shown), for the report's rows


def _shown(name: str) -> str:
    return _LEADING.sub("", name).strip() or name


def _key(name: str) -> str:
    """What makes two spellings one guest: the part before "/", without symbols and leading numbers."""
    part = rostermod.guest_part(name)
    part = rostermod.plain(name) if part is None else part
    return " ".join(_LEADING.sub("", part).split()).casefold() or name.casefold()


def _choice_key(name: str) -> tuple:
    """What "Don't count" and "Count as participant" hold for: a guest name is never taken in by a choice made for a
    name that isn't one."""
    return rostermod.is_guest_name(name), _key(name)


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


def _suggest(roster, name: str, attended: set, skipped: set) -> list:
    """Up to 3 people on the class list who may be meant, those who haven't joined first."""
    wanted = rostermod.norm(name)
    first = wanted.split()[0] if wanted else ""
    words = {w for w in wanted.split() if len(w) >= 4}
    found = []
    for person in roster.people.values():
        if person.name in skipped:
            continue
        forms = [f for f in map(rostermod.norm, (person.name, *person.aliases)) if f]
        score = max((rostermod.score(wanted, f) for f in forms), default=0.0)
        firsts = [f.split()[0] for f in forms]
        begins = len(first) >= 3 and any(f.startswith(first) for f in firsts)  # "Asha" for "Asharani Demo"
        if score >= CLOSE or begins or words & set(firsts):
            found.append((person.name in attended, first not in firsts, -score, person.name.casefold(), person.name))
    return [f[-1] for f in sorted(found)[:3]]


def _and(names: list) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def note_text(name: str, suggest: list, roster, attended: set) -> str:
    """The sentence about a name that is like someone on the class list; "" if it is like nobody. The page, the
    report and Excel show exactly this."""
    if not suggest:
        return ""
    shown, wanted = _shown(name), rostermod.norm(name)
    same = [n for n in suggest if wanted in map(rostermod.norm, (n, *roster.people[n].aliases))]
    if len(same) > 1:
        return f"{shown} joined. {_and(same)} on the class list both go by that name. Same person as one of them?"
    parts = [f"{shown} joined, but isn't on the class list."]
    away, here = [n for n in suggest if n not in attended], [n for n in suggest if n in attended]
    if away:
        parts.append(f"{_and(away)} {'is' if len(away) == 1 else 'are'} on the list and "
                     f"{'hasn' if len(away) == 1 else 'haven'}'t joined.")
    if here:
        parts.append(f"{_and(here)} {'is' if len(here) == 1 else 'are'} already in.")
    parts.append("Same person?" if len(suggest) == 1 else "Same person as one of them?")
    return " ".join(parts)


def summarise(zoom_people: list[dict], roster: rostermod.Roster | None, choices: dict) -> Attendance:
    """The one count. Every number and list about who came is taken from here."""
    people = _joined(zoom_people)
    listed = roster.people if roster else {}
    matches = rostermod.match_detail(roster, [p["name"] for p in people]) if roster else {}
    skip = set(choices["skip"])
    skip_keys = {_choice_key(s) for s in skip}
    count_keys = {_choice_key(n) for n in choices.get("count", ())}
    under, label = _guests(choices)

    attended, skipped, guests, team, helpers, unknown, who = {}, set(), {}, set(), {}, [], {}
    for p in people:
        name = p["name"]
        chosen = choices["person"].get(name)
        key = _key(name)
        match = chosen if chosen in listed else matches.get(name, (None,))[0]
        if name in skip or (match in skip if match else _choice_key(name) in skip_keys):
            skipped.add(match or _shown(name))
            who[name] = ("skipped", match or _shown(name))
        elif match:
            attended[match] = match
            who[name] = ("attended", match)
        elif _choice_key(name) in count_keys:  # before the guests: a helper may share a guest's name
            ident = f"{key} /" if rostermod.is_guest_name(name) else key  # not the helper's of the same name
            attended[ident] = _shown(name)
            who[name] = ("attended", ident)
        elif key in under:
            root = _root(under, key)
            guests.setdefault(root, {})[key] = name
            who[name] = ("guest", root)
        elif _zoom_kind(p) in _TEAM:
            team.add(_shown(name))
            who[name] = ("team", _shown(name))
            if not p.get("marked"):  # Zoom itself says who is host; a symbol only suggests it
                helpers.setdefault(_shown(name), name)
        elif not roster and not rostermod.is_guest_name(name):
            attended[key] = _shown(name)
            who[name] = ("attended", key)
        else:
            unknown.append(name)
            who[name] = ("unsorted", name)

    skipped = (skipped | (skip & set(listed))) - set(attended.values())  # one device skipped, another counted
    shown = {root: _shown(spellings.get(root) or label[root]) for root, spellings in guests.items()}
    labels = {"attended": attended, "guest": shown}
    came = set(attended.values())

    def ask(name):
        """(who may be meant, the sentence). A "Guest / Inviter" name has its own rules and no sentence."""
        suggest = _suggest(roster, name, came, skipped) if roster else []
        return suggest, "" if rostermod.is_guest_name(name) else note_text(name, suggest, roster, came)

    open_names = []
    for n in _by_name(unknown):
        suggest, note = ask(n)
        open_names.append({"name": n, "suggest": suggest, "maybe_guest": rostermod.is_guest_name(n), "note": note})
    return Attendance(
        attended=_by_name(attended.values()),
        not_joined=_by_name(n for n in listed if n not in attended and n not in skipped),
        skipped=_by_name(skipped),
        guests=_by_name(shown.values()),
        team=_by_name(team),
        unknown=open_names,
        helpers=[dict(zip(("suggest", "note"), ask(helpers[n])), name=helpers[n], shown=n) for n in _by_name(helpers)],
        who={z: (bucket, ident, labels.get(bucket, {}).get(ident, z if bucket == "unsorted" else ident))
             for z, (bucket, ident) in who.items()})


def notes(a: Attendance) -> list:
    """The sentences about names still to check."""
    return [e["note"] for e in (*a.unknown, *a.helpers) if e["note"]]


def to_check(n: int) -> str:
    """What stands next to "Not joined"."""
    return f"{n} {'name' if n == 1 else 'names'} to check, see Notes" if n else ""


def counted(a: Attendance) -> dict:
    """What a report says about who came, kept with it: when the page's differs, the report is out of date."""
    return {"attended": a.attended, "not_joined": a.not_joined, "guests": a.guests, "team": a.team,
            "skipped": a.skipped, "open": [u["name"] for u in a.unknown], "notes": notes(a)}


def applied(choices: dict, zoom_people: list, roster) -> list:
    """The saved choices that bear on this session, to be shown and undone: {"name", "label"}."""
    names = {p["name"] for p in _joined(zoom_people)}
    keys = {_key(n) for n in names}
    counted_keys = {_choice_key(n) for n in names}
    listed = roster.people if roster else {}
    found = [(n, f"Not counted: {n}") for n in choices["skip"] if n in listed or _choice_key(n) in counted_keys]
    found += [(n, f"{n} is {p}") for n, p in choices["person"].items() if n in names]
    found += [(n, f"Counted as participant: {_shown(n)}") for n in choices.get("count", ())
              if _choice_key(n) in counted_keys]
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


def no_choices() -> dict:
    return {"guest": {}, "person": {}, "skip": [], "count": [], "aliased": {}}


def read_choices(root: Path, seminar: str) -> dict:
    """Damaged if the file's content is wrong, OSError if it can't be read: neither is "no choices"."""
    path = choices_path(root, seminar)
    try:
        text = store._retry(lambda: path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return no_choices()
    except UnicodeDecodeError:
        raise Damaged(path.name) from None
    try:
        data = {**no_choices(), **json.loads(text)}
        good = all(isinstance(data[k], list) and all(isinstance(n, str) for n in data[k])
                   for k in ("skip", "count")) and all(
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


def _forget(root: Path, seminar: str, choices: dict, name: str, own: bool = False) -> None:
    """Drop what was decided about `name`, and the alias that decision added. A guest choice made under another
    spelling goes too, unless the decision is the name's `own` (counted, or a person): a helper's leaves the guest."""
    own = own or name in choices["person"] or any(_choice_key(n) == _choice_key(name) for n in choices["count"])
    same = _choice_key if own else _key
    if name in choices["skip"]:
        choices["skip"].remove(name)
    choices["count"] = [n for n in choices["count"] if _choice_key(n) != _choice_key(name)]
    choices["person"].pop(name, None)
    person = choices["aliased"].pop(name, None)
    if person and _on_list(root, seminar, person):  # else there is nothing left to take out
        class_list.remove_alias(root, seminar, person, name)
    for other in [n for n in choices["guest"] if same(n) == same(name)]:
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
            choices = no_choices()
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
        elif action == "count":
            _forget(root, seminar, choices, name, own=True)
            choices["count"].append(name)
        elif action == "person":
            if not (person and _on_list(root, seminar, person)):
                raise class_list.ListError(f"{person or 'That person'} is not on the class list.")
            _forget(root, seminar, choices, name, own=True)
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
