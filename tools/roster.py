"""Seminar roster (group / communicator / member) and matching of roster names to Zoom display names.

Pure module: no Zoom or dashboard imports. The roster CSV has columns
group,communicator,name,role,aliases,listed (no phone numbers - never add any).
"""
from __future__ import annotations

import csv
import difflib
import io
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from class_list import _decode  # UTF-8, or what Excel saves as "CSV": one rule for both readers

MIN_SCORE = 0.85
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


def norm(name: str) -> str:
    """Zoom/roster name -> lower-case words: pronouns, role tags, leading #%^*. markers, digits and punctuation
    removed.
    A breakout rename "Arvind Raj / Rohan" keeps only the part before the slash (the person, not the
    communicator)."""
    n = _PRONOUNS_RE.sub(" ", name or "").split("/")[0]
    n = _TAG_RE.sub(" ", n)
    n = re.sub(r"^[\W_]+", "", n)
    n = re.sub(r"[\W\d_]+", " ", n)
    return " ".join(n.split()).casefold()


def toks(k: str) -> list:
    return k.split()


def compact(k: str) -> str:
    return "".join(sorted(toks(k)))


def _whole(k: str) -> tuple:
    """score() is 1.0 exactly when two names share one of these."""
    return compact(k), "".join(toks(k))


@lru_cache(maxsize=1 << 17)  # the live page asks about the same names again and again
def score(a: str, b: str) -> float:
    """Similarity of two normalised names, 0..1 (1.0 = same words in any order / same letters when joined)."""
    ta, tb = set(toks(a)), set(toks(b))
    if not ta or not tb:
        return 0.0
    if compact(a) == compact(b) or "".join(toks(a)) == "".join(toks(b)):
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
    """zoom name -> (roster name, score, kind) with kind exact | alias | fuzzy. Greedy, best score first,
    one Zoom name -> one roster person (several Zoom names may share a person, e.g. two devices).
    "Guest / Inviter" names (is_guest_name) match only when the part before the slash scores 1.0."""
    forms = {}  # roster name -> [(normalised form, is_alias)]
    for p in roster.people.values():
        forms[p.name] = [(norm(p.name), False)] + [(norm(a), True) for a in p.aliases]
    certain = ({}, {})  # compact / joined form -> who has it
    for rname, fs in forms.items():
        for f, _ in fs:
            if f:
                for found, k in zip(certain, _whole(f)):
                    found.setdefault(k, set()).add(rname)
    pairs = []
    for z in zoom_names:
        nz = norm(z)
        if not nz:
            continue
        need = 1.0 if is_guest_name(z) else MIN_SCORE  # a guest is often named much like someone on the class list
        sure = set().union(*(found.get(k, ()) for found, k in zip(certain, _whole(nz))))
        # nothing can beat 1.0, so only they need looking at; a guest needs 1.0
        for rname in sure or (() if need == 1.0 else forms):
            fs, best = forms[rname], (0.0, "fuzzy")
            for f, is_alias in fs:
                if not f:
                    continue
                if f == nz:
                    cand = (1.0, "alias" if is_alias else "exact")
                elif _whole(f)[0] == _whole(nz)[0] or _whole(f)[1] == _whole(nz)[1]:
                    cand = (1.0, "fuzzy")
                else:
                    cand = (score(nz, f), "fuzzy")
                if cand[0] > best[0]:
                    best = cand
            if best[0] >= need:
                pairs.append((-best[0], z, rname, best[1]))
    pairs.sort(key=lambda t: (t[0], t[1], t[2]))
    out = {}
    for neg, z, rname, kind in pairs:
        if z not in out:
            out[z] = (rname, -neg, kind)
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
