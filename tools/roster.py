"""Seminar roster (group / communicator / member) and matching of roster names to Zoom display names.

Pure module: no Zoom or dashboard imports. The roster CSV has columns
group,communicator,name,role,aliases,listed (no phone numbers - never add any).
"""
from __future__ import annotations

import csv
import difflib
import io
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from class_list import _decode  # UTF-8, or what Excel saves as "CSV": one rule for both readers

STAFF_LABEL = "Hosts & staff"
_TAG_RE = re.compile(r"\((?:host|co-host|me|guest)(?:,\s*(?:host|co-host|me|guest))*\)", re.I)
_PRONOUN = r"(?:she|her|hers|he|him|his|they|them|their|theirs|ze|zir|xe|xem)"
_PAIR = rf"{_PRONOUN}(?:\s*/\s*{_PRONOUN}){{1,2}}"  # "she/her", "they/them/theirs"
# pronouns in brackets, or bare after a name and before the end, a bracket or a slash
_PRONOUNS_RE = re.compile(rf"[(\[{{]\s*{_PAIR}\s*[)\]}}]|(?<=\s){_PAIR}(?=\s*(?:$|[/(\[{{]))", re.I)
_BRACKETS_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\{[^{}]*\}|（[^（）]*）")
_WITH_RE = re.compile(r"(?<!\S)(?:w/|W/(?=\s))")  # "w/ iPad"; "Meera W/Asha" is still a guest


@dataclass
class Entry:
    """One roster row: a person in one group (a communicator leading two groups has two rows)."""
    group: int | None
    communicator: str
    name: str
    role: str          # communicator | member | staff
    listed: bool = True


@dataclass
class Person:
    name: str
    aliases: list = field(default_factory=list)
    listed: bool = True
    entries: list = field(default_factory=list)


@dataclass
class Roster:
    people: dict   # name -> Person
    entries: list  # [Entry] in file order


@dataclass
class Block:
    kind: str                 # group | unassigned | staff
    group: int | None
    communicator: str
    entries: list             # communicator first, then joined members, then name


def load_roster(path) -> Roster | None:
    """Read the roster CSV; a missing file gives None (the dashboard then behaves as before)."""
    p = Path(path)
    if not p.is_file():
        return None
    people, entries = {}, []
    with io.StringIO(_decode(p.read_bytes()), newline="") as f:
        for r in csv.DictReader(f):
            name = (r.get("name") or "").strip()
            if not name:
                continue
            g = (r.get("group") or "").strip()
            role = (r.get("role") or "member").strip().lower()
            listed = (r.get("listed") or "yes").strip().lower() != "no"
            e = Entry(int(g) if g.isdigit() else None, (r.get("communicator") or "").strip(), name, role, listed)
            entries.append(e)
            person = people.setdefault(name, Person(name, listed=listed))
            person.entries.append(e)
            for a in (r.get("aliases") or "").split("|"):
                a = a.strip()
                if a and a not in person.aliases:
                    person.aliases.append(a)
    return Roster(people, entries)


# ---- name matching -------------------------------------------------------------------------------------

def plain(zoom_name: str) -> str:
    """The name without pronouns, anything in brackets and "w/" (with)."""
    text, found = _PRONOUNS_RE.sub(" ", zoom_name or ""), 1
    while found:  # innermost brackets first
        text, found = _BRACKETS_RE.subn(" ", text)
    return _WITH_RE.sub(" ", text)


def guest_part(zoom_name: str) -> str | None:
    """The guest in "Guest / Inviter" (a slash with something on both sides, outside plain()'s removals), else None."""
    before, _, after = plain(zoom_name).partition("/")
    return before if any(c.isalnum() for c in before) and any(c.isalnum() for c in after) else None


def is_guest_name(zoom_name: str) -> bool:
    return guest_part(zoom_name) is not None


def _words(text: str) -> str:
    """Letters, with the marks that belong to them (the vowel signs of Hindi or Tamil, accents); everything else
    becomes a space. Invisible joiners are dropped."""
    out, letter = [], False
    for c in unicodedata.normalize("NFC", text):
        category = unicodedata.category(c)
        if category == "Cf":
            continue
        letter = c.isalpha() or (letter and category[0] == "M")
        out.append(c if letter else " ")
    return " ".join("".join(out).split())


def norm(name: str) -> str:
    """Zoom/roster name -> lower-case words: pronouns, Zoom's role tags, symbols, numbers and punctuation removed.
    A breakout rename "Arvind Raj / Rohan" keeps only the part before the slash (the person, not the
    communicator)."""
    n = _PRONOUNS_RE.sub(" ", name or "").split("/")[0]
    return _words(_TAG_RE.sub(" ", n)).casefold()


def toks(k: str) -> list:
    return k.split()


def _whole(k: str) -> tuple:
    """The two other ways of writing the same name: its words in any order, its letters run together."""
    return tuple(sorted(toks(k))), "".join(toks(k))


@lru_cache(maxsize=1 << 17)  # the live page asks about the same names again and again
def score(a: str, b: str) -> float:
    """Likeness of two normalised names, 0..1, for suggestions only: who is who is match_detail's to say."""
    ta, tb = set(toks(a)), set(toks(b))
    if not ta or not tb:
        return 0.0
    if _whole(a)[0] == _whole(b)[0] or _whole(a)[1] == _whole(b)[1]:
        return 1.0
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    # a single word inside a longer name is not evidence of the same person (Mahendra, Mini ...)
    if len(small) >= 2 and small <= big and max(len(t) for t in small) >= 4:
        return 0.95
    for x, y in ((ta, tb), (tb, ta)):  # either side may be the one with initials ("Mukund U" / "Mukund Umang")
        long_x = [t for t in x if len(t) >= 4]
        if len(x) < 2 or not long_x:
            continue
        used, ok = set(), True
        for t in long_x:
            r, u = max((difflib.SequenceMatcher(None, t, u).ratio(), u) for u in y)
            ok = ok and r >= 0.85
            used.add(u)
        # an initial must stand for a word not already matched ("Arvindh A" is not "Arvind Kohli")
        rest = [u for u in y if u not in used]
        if ok and all(any(u.startswith(t) or t.startswith(u) for u in rest) for t in x if len(t) < 4):
            return 0.9
    if min(len(toks(a)), len(toks(b))) == 1:  # a lone word only matches a lone, closely spelled word
        if len(toks(a)) == len(toks(b)) == 1 and min(len(a), len(b)) >= 5:
            return difflib.SequenceMatcher(None, a, b).ratio()
        return 0.0
    return difflib.SequenceMatcher(None, "".join(toks(a)), "".join(toks(b))).ratio()


def match_detail(roster: Roster, zoom_names) -> dict:
    """zoom name -> (roster name, 1.0, kind), for the same name only (several Zoom names may share a person, e.g. two
    devices). kind: exact | alias | same (the words in another order, or run together). A name that is only similar
    is left out, and so is one that two people on the list go by: nobody is counted on a guess."""
    exact, loose = {}, ({}, {})  # form -> {roster name: 0 for the name itself, 1 for an alias}
    for p in roster.people.values():
        for rank, form in [(0, norm(p.name))] + [(1, norm(a)) for a in p.aliases]:
            if not form:
                continue
            for found, k in zip((exact, *loose), (form, *_whole(form))):
                who = found.setdefault(k, {})
                who[p.name] = min(rank, who.get(p.name, rank))
    out = {}
    for z in zoom_names:
        nz = norm(z)
        if not nz:
            continue
        hits = exact.get(nz)
        if not hits:
            hits = {name: 2 for found, k in zip(loose, _whole(nz)) for name in found.get(k, ())}
        if not hits:
            continue
        best = min(hits.values())
        names = [name for name, rank in hits.items() if rank == best]
        if len(names) == 1:
            out[z] = (names[0], 1.0, ("exact", "alias", "same")[best])
    return out


def match(roster: Roster, zoom_names) -> dict:
    """zoom name -> roster name; Zoom names without a match are left out (bucket 'Not on roster')."""
    return {z: r for z, (r, _, _) in match_detail(roster, zoom_names).items()}


# ---- layout --------------------------------------------------------------------------------------------

def arrange(roster: Roster, joined=()) -> list:
    """Blocks in display order: groups 1..N, Unassigned, Hosts & staff. In a block the communicator comes
    first, then members joined-first, then by name. `joined` is a set of roster names."""
    joined = set(joined)

    def key(e):
        return (0 if e.role == "communicator" else 1, 0 if e.name in joined else 1, e.name.casefold())

    groups, unassigned, staff = {}, [], []
    for e in roster.entries:
        if e.role in ("staff", "leader"):
            staff.append(e)
        elif e.group is None:
            unassigned.append(e)
        else:
            groups.setdefault(e.group, []).append(e)
    blocks = []
    for g in sorted(groups):
        es = sorted(groups[g], key=key)
        comm = next((e.name.split()[0] for e in es if e.role == "communicator"), "")
        comm = es[0].communicator or comm
        blocks.append(Block("group", g, comm, es))
    if unassigned:
        blocks.append(Block("unassigned", None, "", sorted(unassigned, key=key)))
    if staff:
        blocks.append(Block("staff", None, STAFF_LABEL, sorted(staff, key=key)))
    return blocks


def person_groups(roster: Roster, rname: str):
    """(sort key, 'group' text, 'communicator' text) for the People table."""
    p = roster.people[rname]
    gs = sorted({e.group for e in p.entries if e.group is not None})
    comms = []
    for e in p.entries:
        if e.communicator and e.communicator != STAFF_LABEL and e.communicator not in comms:
            comms.append(e.communicator)
    is_comm = any(e.role == "communicator" for e in p.entries)
    staff = any(e.role in ("staff", "leader") for e in p.entries)
    first = gs[0] if gs else (1000 if not staff else 1001)
    return (first, 0 if is_comm else 1), ", ".join(str(g) for g in gs) or ("Staff" if staff else "Unassigned"), \
        ", ".join(comms) or (STAFF_LABEL if staff else "")
