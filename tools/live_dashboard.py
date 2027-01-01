"""Live dashboard from tools/record_raw.py output (read-only on the raw files).

Writes dashboard.html (auto-refreshes every 60 s in the browser) and live.json into the session folder,
<raw>/<session id> (an old recording: data/raw/<date>).
Usage: .venv\\Scripts\\python tools\\live_dashboard.py --since 19:40 [--loop 60]
"""
from __future__ import annotations

import argparse
import base64
import csv
import html
import json
import math
import re
import sys
import time
import traceback
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

MAX_PANEL_SLOT = 120.0  # s: a panel read covers until the next read, at most this long
MAX_TILE_SLOT = 10.0    # s: a tile read covers until the next read, at most this long
BRIDGE_S = 180.0        # s: camera/presence ranges separated by less than this are joined
HAND_GAP_S = 10.0       # s: a raised hand missing from one read for this long is still the same raise
ANSWER_S = 120.0        # s: a hand is answered if its owner speaks by then; unanswered once up this long


from rawnames import (ROLE_RE, STATUS_RE, good_read, host_row, meeting_only, meeting_rows,  # noqa: E402,F401
                      not_recorded, parse_rooms, person, read_complete, short_read)
import attendance  # noqa: E402
import roster as rostermod  # noqa: E402
import session_store as store  # noqa: E402
import xlsx  # noqa: E402
from session_store import seminar_slug  # noqa: E402,F401
from timeutil import IST, parse_since, parse_until, zone, zone_label  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
DEFAULT_ROLES = {"%": "host", "^": "leader", "#": "assistant"}  # used when no per-session roles were inferred
KIND_RANK = {"participant": 0, "assistant": 1, "communicator": 1, "host": 2, "leader": 3}
KIND_LABEL = {"leader": "Leader", "host": "Staff", "communicator": "Communicator", "assistant": "Assisting group",
              "participant": "Participant"}
SYMBOL_RULE = ("Roles from Zoom-name symbols, worked out per session: % is staff; ^ or * on exactly one person is the "
               "leader; a symbol most people share counts as participant; any other symbol is the assisting group; "
               "no symbol is a participant. A class list overrides this.")
SYM_STRIP_RE = re.compile(r"^[\W_]+")  # any leading run of non-alphanumeric characters (symbols, spaces)


def resolve_roster(seminar: str, roster_arg=None, repo: Path | None = None, data: Path | None = None):
    """(roster or None, description line). --roster PATH wins (relative to the repo); else <data>/rosters/<slug>.csv."""
    repo = repo or REPO
    if roster_arg:
        p = Path(roster_arg)
        p = p if p.is_absolute() else repo / p
    else:
        p = (data or repo / "data") / "rosters" / f"{seminar_slug(seminar)}.csv"
    roster = rostermod.load_roster(p)
    return roster, (f"roster: {p}" if roster else f"no roster for {seminar}")


def lead_symbol(name) -> str:
    """Leading symbol of a Zoom display name: its first non-space character when not alphanumeric, else ''."""
    ch = (name or "").lstrip()[:1]
    return ch if ch and not ch.isalnum() else ""


def infer_symbol_roles(people_symbols) -> dict:
    """{symbol: kind} for one session from the leading symbol of each distinct person ('' = none)."""
    syms = list(people_symbols)
    total = len(syms)
    counts = defaultdict(int)
    for x in syms:
        if x:
            counts[x] += 1
    roles = {"%": "host"} if "%" in counts else {}
    # only the single most-used symbol can be the participants' marker, and only when it is common
    # ("#" is the communicators' symbol in every seminar, so it never marks participants)
    top = max((x for x in counts if x not in ("%", "#")), key=lambda x: (counts[x], x == "*"), default=None)
    if top is not None and counts[top] >= max(2, 0.3 * total):
        roles[top] = "participant"
    for x in ("^", "*"):
        if x not in roles and counts.get(x) == 1:
            roles[x] = "leader"
            break
    for x in counts:
        roles.setdefault(x, "assistant")
    return roles


def symbol_kind(*names, roles=None, host=False) -> str:
    """Role from the Zoom-name symbol rule; the strongest across a person's names wins. host=True: Zoom itself marks
    them host or co-host, which counts only when the symbols say nothing about them (a co-host may be a group's
    communicator)."""
    roles = DEFAULT_ROLES if roles is None else roles
    # "Guest / Inviter" names are guests whatever symbol they copied
    kinds = ["participant" if rostermod.is_guest_name(n) else roles.get(lead_symbol(n), "participant") for n in names if n]
    if host and set(kinds) <= {"participant"} and not any(rostermod.is_guest_name(n) for n in names if n):
        kinds.append("host")
    return max(kinds, key=KIND_RANK.__getitem__, default="participant")


def chat_key(name: str) -> str:
    """Normalise a chat sender or participant name for matching."""
    n = ROLE_RE.sub("", name or "")
    return SYM_STRIP_RE.sub("", n).strip().casefold()


def chat_time(text: str, captured: datetime) -> datetime | None:
    """When a chat message marked 'HH:MM' (or '~HH:MM') was sent: at that time on the day it was captured, or the day
    before if that would be long after the capture. None if the text is not a time."""
    try:
        hh, mm = text.lstrip("~").split(":")[:2]
        when = captured.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    except ValueError:
        return None
    return when - timedelta(days=1) if when - captured > timedelta(hours=12) else when


def load(path: Path, since: datetime):
    if not path.exists():
        return []
    out = []
    for line in path.open(encoding="utf-8"):
        try:
            r = json.loads(line)
            ts = datetime.fromisoformat(r["ts"])
        except (ValueError, KeyError):
            continue
        if ts >= since:
            r["_ts"] = ts
            out.append(r)
    return out


def session_times(raw_dir: Path) -> dict:
    """started, ended and slept from the session.json beside the recording; {} without one."""
    try:
        data = json.loads((raw_dir / "session.json").read_text(encoding="utf-8"))
        good = {k: data[k] for k in ("started", "ended", "slept") if data.get(k) and store.VALID[k](data[k])}
        return {k: v if k == "slept" else datetime.fromisoformat(v) for k, v in good.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def slots(records, cap, gaps=()):
    """(record, the seconds it speaks for). A read before a gap (as not_recorded found them) speaks only for its
    own minute, so that time not recorded isn't counted as present."""
    for i, r in enumerate(records):
        nxt = records[i + 1]["_ts"] if i + 1 < len(records) else r["_ts"] + timedelta(seconds=min(cap, 60))
        seconds = min((nxt - r["_ts"]).total_seconds(), cap)
        if any(r["_ts"] <= a < nxt for a, _ in gaps):
            seconds = min(seconds, 60)
        yield r, seconds


SHORT_MISSES = 3  # short reads in a row without someone before Zoom's count is asked whether they have gone


def settle_short(reads, gaps=()):
    """What a read a few rows short says about who was there. Somebody listed is there. Somebody not listed keeps
    the state they had until a full read settles that they are gone, or they have been missing from SHORT_MISSES
    short reads in a row and Zoom's own header count agrees: the rows unseen in all of them are no more than the
    people present have over the header count. When it can't tell, they are kept until a full read.
    reads = [panel record with _ts, items, expected]. Returns (the records with the rows of those still there
    added back, the _ts of the short ones, came {(person, first _ts listed): since}, left {(person, last _ts
    listed): by}). came and left hold only arrivals and departures whose time isn't known to the reading."""
    rows = []
    for r in reads:
        by_key = defaultdict(list)
        for item in r["items"]:
            by_key[ident_key(person(item))].append(item)
        rows.append(by_key)
    short = [short_read(r) for r in reads]
    ts = [r["_ts"] for r in reads]

    def broken(a, b):
        return any(ts[a] <= g < ts[b] for g, _ in gaps)

    carried, came, left = [[] for _ in reads], {}, {}
    present = {}             # person -> the read that last listed them
    missed = defaultdict(list)  # person still present -> the short reads without them since
    gone = {}                # person -> the read that settled they had gone

    def settle(key, by):
        seen = present.pop(key)
        missed.pop(key, None)
        gone[key] = by
        if by != seen + 1 or short[by] or broken(seen, by):
            left[(key, ts[seen])] = ts[by]

    def carry(key):
        for i in missed.pop(key, ()):
            # a raised hand or a reaction is of its moment: it isn't known to be still there
            carried[i] += [", ".join(x for x in (p.strip() for p in item.split(","))
                                     if x != "Hand raised" and not x.startswith("Reaction:"))
                           for item in rows[present[key]][key]]

    for k, found in enumerate(rows):
        for key in found:
            carry(key)
            if key not in present and k:  # an arrival: the last whole list without them
                first = max((i + 1 for i in range(k) if key in rows[i]), default=0)
                full = next((i for i in range(k - 1, first - 1, -1) if not short[i]), None)
                if full != k - 1 or broken(full, k):
                    came[(key, ts[k])] = ts[full if full is not None else gone.get(key, 0)]
            present[key] = k
        unlisted = [key for key in present if key not in found]
        if not short[k]:
            for key in unlisted:
                settle(key, k)
            continue
        for key in unlisted:
            missed[key].append(k)
        unseen = [key for key in unlisted if len(missed[key]) >= SHORT_MISSES]
        if not unseen:
            continue
        since = k - SHORT_MISSES + 1
        header = max(reads[i]["expected"] for i in range(since, k + 1))
        count = {key: len(rows[i][key]) for key, i in present.items()}
        if sum(count[key] for key in unseen) <= sum(count.values()) - header:
            for key in unseen:
                settle(key, since)
    for key in list(missed):
        carry(key)
    reads = [{**r, "items": r["items"] + more} if more else r for r, more in zip(reads, carried)]
    return reads, {t for t, s in zip(ts, short) if s}, came, left


def room_label(name: str) -> str:
    return name if name.lower().startswith("room") else f"Room {name}"


ident_key = chat_key  # identity-merge key: '#Name', 'Name (Host)' and 'name' are one person


def record_rooms(rec) -> list:
    """Parsed rooms of a rooms.jsonl record; older records only have raw nodes."""
    if rec.get("status", "ok") != "ok":
        return []
    return parse_rooms(rec.get("nodes")) or rec.get("rooms") or []  # re-parse: the parser may have improved


def find_drops(series, frac=0.30, window_s=120.0):
    """series [(ts, count)] -> start times of attendance drops of more than `frac` within `window_s`.
    One drop per episode (a later drop within `window_s` of the previous one is the same episode)."""
    out, last = [], None
    for i, (ts, n) in enumerate(series):
        ref = max((c for t, c in series[:i] if 0 < (ts - t).total_seconds() <= window_s), default=0)
        if ref and n < ref * (1 - frac):
            if last is None or (ts - last).total_seconds() > window_s:
                out.append(ts)
            last = ts
    return out


def away_reads(series, me_in_room, low_frac=0.4, drop_frac=0.5, window_s=120.0, recover_frac=0.6):
    """Indexes of reads taken while the observer was probably inside a breakout room.
    Starts when count < low_frac*median and the rooms capture shows the observer, or when the count
    dropped more than drop_frac within window_s; lasts until the count recovers to recover_frac of
    its level before the drop. `me_in_room(ts)` -> bool."""
    counts = sorted(n for _, n in series)
    if not counts:
        return set()
    median = counts[len(counts) // 2] if len(counts) % 2 else (counts[len(counts) // 2 - 1] + counts[len(counts) // 2]) / 2
    away, ref = set(), None
    for i, (ts, n) in enumerate(series):
        prior = max((c for t, c in series[:i] if 0 < (ts - t).total_seconds() <= window_s), default=0)
        if ref is None:
            if (n < low_frac * median and me_in_room(ts)) or (prior and n < prior * (1 - drop_frac)):
                ref = max(prior, n)
        elif n >= recover_frac * ref:
            ref = None
        if ref is not None:
            away.add(i)
    return away


def breakout_events(away_ts, rooms_reads, reads, norm, existing_leaves=(), gap_s=300.0, pad_s=120.0):
    """Synthetic feed events for a mass move into breakout rooms (no per-person leaves fire then).
    away_ts: times of away reads; rooms_reads [(ts, rooms)]; reads [(ts, {display names})] of full reads;
    norm(name) -> display name; existing_leaves [(ts, name)] already in the feed.
    Returns [(ts, "leave"|"back", name, label)]: "→ Room N" at the first rooms read that shows the
    person, and "← back from breakout" at the first full read after the window where they are present."""
    groups = []
    for t in sorted(away_ts):
        if groups and (t - groups[-1][1]).total_seconds() <= gap_s:
            groups[-1][1] = t
        else:
            groups.append([t, t])
    out = []
    for start, end in groups:
        lo, hi = start - timedelta(seconds=pad_s), end + timedelta(seconds=pad_s)
        first = {}
        for t, rm in rooms_reads:
            if not lo <= t <= hi:
                continue
            for room in rm:
                for mem in room["members"]:
                    if not mem.get("joined", True) or re.search(r"\(me\)", mem["name"], re.I):
                        continue
                    name = norm(mem["name"])
                    if name:
                        first.setdefault(name, (t, room["room"]))
        for name, (t, room) in sorted(first.items(), key=lambda kv: kv[1][0]):
            if any(n == name and lo <= lt <= hi for lt, n in existing_leaves):
                continue
            out.append((t, "leave", name, f"→ {room_label(room)}"))
            for rt, names in reads:
                if rt > end and name in names:
                    out.append((rt, "back", name, "← back from breakout"))
                    break
    return sorted(out, key=lambda e: e[0])


def detect_breakout(away_ts, series, panel_all, end_ts, rooms_reads=(), drop_frac=0.5, gap_s=120.0):
    """(start, end) of the breakout window for the final report, or None.
    Uses the existing away-read detection first. Otherwise: two consecutive complete reads more than gap_s apart where
    the head-count fell by more than drop_frac, with unreadable-list records in between (the observer left the main
    room) and someone was seen in a room (joined, not only assigned) since: a closed list looks the same. The window
    starts at the first such record. series = [(ts, count)] of complete reads; rooms_reads = [(ts, rooms)]."""
    if away_ts:
        return away_ts[0], away_ts[-1]
    for (ta, na), (tb, nb) in zip(series, series[1:]):
        if (tb - ta).total_seconds() > gap_s and nb < na * (1 - drop_frac):
            lost = [r["_ts"] for r in panel_all if ta < r["_ts"] < tb and r.get("status") != "ok"]
            if lost and any(m.get("joined", True) for t, rm in rooms_reads if t > ta
                            for room in rm for m in room["members"]):
                return min(lost), max(end_ts, tb)
    return None


def speaker_gap(tile_reads, any_unmuted, min_s=120.0):
    """tile_reads [(ts, has_active_speaker)] in time order. Returns (start, end) of the trailing run of
    reads with no active speaker when it lasts at least min_s and someone is unmuted, else None."""
    if not tile_reads or not any_unmuted:
        return None
    end = tile_reads[-1][0]
    start = None
    for ts, has in reversed(tile_reads):
        if has:
            break
        start = ts
    if start is None or (end - start).total_seconds() < min_s:
        return None
    return start, end


def plain(h: str) -> str:
    """HTML fragment -> single-line plain text (buttons dropped)."""
    h = re.sub(r"<button.*?</button>", "", h, flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", h)).split())


SLOT_S = 300  # timeline heatmap column width
HOW_TO = [
    "People: one row per person - use the filter arrows in the header; Insert > PivotTable to summarise.",
    "Activity: every time range (present, camera on, unmuted, speaking, hand raised, in room) - pivot it by Name and Kind.",
    "Timeline: one row per person, one column per 5 minutes (3 = speaking, 2 = camera on, 1 = present with camera off, blank = not seen).",
    "Chat, Events, Rooms: one row per message / join-or-leave / room member; all are filterable tables.",
    "All times are {tz} and real Excel date-times, so sorting and filtering by time works. Minutes are numbers.",
]
FINAL_HOW_TO = [
    "Follow up: the people to reach out to - hand raised but not answered, not joined, camera never on.",
    "People: one row per person - use the filter arrows in the header; Insert > PivotTable to summarise.",
    "Activity: every time range (present, camera on, unmuted, speaking, hand raised, in room) - pivot it by Name and Kind.",
    "Timeline: one row per person, one column per 5 minutes (Speaking, Camera on, Present with camera off, blank = not seen).",
    "Chat, Events, Rooms: one row per message / join-or-leave / room member; all are filterable tables.",
    "All times are {tz} and real Excel date-times, so sorting and filtering by time works. Minutes are numbers.",
]
PEOPLE_COLS = [
    ("Name", "Merged person (a second device is counted once)."),
    ("Role", "Leader / Staff / Communicator / Assisting group / Participant (class list first, else Zoom-name symbols)."),
    ("Engagement", "Spoke / Visible listener (camera on >= 80%) / Partly visible (20-80%) / Camera off."),
    ("Devices", "Most devices seen at once for this person."),
    ("First seen", "First complete list read with this person ({tz})."),
    ("Last seen", "Last complete list read with this person ({tz})."),
    ("Present min", "Minutes in the participant list (complete reads only)."),
    ("Camera min", "Minutes with video on."),
    ("Camera %", "Camera min / Present min."),
    ("Unmuted min", "Minutes with audio unmuted."),
    ("Talk min", "Minutes with Zoom's Active-speaker label (+/- 3 s)."),
    ("Turns", "Separate speaking spells."),
    ("Talk share", "Share of all talk time."),
    ("Raises", "Distinct hand-raise spells."),
    ("Hand-up min", "Total minutes with hand raised."),
    ("Reactions", "Reactions seen, with counts."),
    ("Chat messages", "Messages written in chat."),
    ("Rooms", "Breakout rooms the person was seen in."),
    ("Counted as", "Attended / Guest / Host or helper / Not counted / Not sorted."),
    ("Zoom names", "The names this person had in Zoom."),
]


def zoom_list(order, roles=None, hosts=frozenset()) -> list:
    """The session's Zoom names as attendance.summarise takes them, and as live.json keeps them."""
    return [{"name": z, "joined": s["present"] > 0 or s["speak"] > 0,
             # what Zoom itself shows: the symbol, or its host mark
             "zoom_kind": symbol_kind(z, s.get("sym", ""), roles=roles, host=ident_key(z) in hosts),
             "marked": ident_key(z) in hosts,
             "last": s["last"].isoformat() if s.get("last") else None} for z, s in order]


def _records(order, found) -> list:
    """[(bucket, name shown, [zoom names])], one per person as attendance.summarise tells them apart. Names that
    never joined have no bucket."""
    out = {}
    for z, _ in order:
        bucket, ident, label = found.who.get(z, ("", z, z))
        out.setdefault((bucket, ident), (bucket, label, []))[2].append(z)
    return list(out.values())


def _seconds(intervals) -> float:
    return sum((b - a).total_seconds() for a, b in _union_spans(intervals, bridge=0))


def merge_stats(parts: list) -> dict:
    """The figures of one person seen under several Zoom names or devices: their times are joined, so that one name
    after the other adds up and two at once count once."""
    if len(parts) == 1:
        return parts[0]

    def every(key):
        return [x for p in parts for x in p.get(key, ())]

    out = dict(parts[0])
    for key, bridge in (("pres_spans", BRIDGE_S), ("cam_spans", BRIDGE_S), ("mic_spans", 5)):
        out[key] = _union_spans(every(key), bridge)
    # from the reads themselves: the spans above bridge holes, which would then count
    for key, reads in (("present", "pres_iv"), ("camera", "cam_iv"), ("unmuted", "mic_iv")):
        out[key] = _seconds(every(reads))
    out["pct"] = 100 * out["camera"] / out["present"] if out["present"] else 0  # none if seen only in video tiles
    out["speak"] = sum(p.get("speak", 0) for p in parts)  # one speaker per read, so talk time never counts twice
    out["speak_spans"] = sorted(every("speak_spans"))
    out["turns"] = len(out["speak_spans"])
    hands = []  # [start, end, answered]: the same hand seen on two devices is one raise
    for (a, b), answered in sorted((span, answered) for p in parts
                                   for span, answered in zip(p.get("hand_spans", ()), p.get("hand_ans", ()))):
        if hands and (a - hands[-1][1]).total_seconds() <= HAND_GAP_S:
            hands[-1][1:] = max(hands[-1][1], b), hands[-1][2] or answered
        else:
            hands.append([a, b, answered])
    out["hand_spans"], out["hand_ans"] = [[a, b] for a, b, _ in hands], [h[2] for h in hands]
    out["hand_n"], out["hand_t"] = len(hands), sum((b - a).total_seconds() for a, b, _ in hands)
    react = defaultdict(int)
    for p in parts:
        for name, n in p.get("react", {}).items():
            react[name] += n
    out["react"] = dict(react)
    out["devices"] = max(p.get("devices", 1) for p in parts)
    tags = {t for p in parts for t in p.get("tags", ())} - {"unans"}
    out["tags"] = sorted(tags | ({"unans"} if left_waiting(out) else set()))
    for key, pick in (("first", min), ("last", max)):
        out[key] = pick((p[key] for p in parts if p.get(key)), default=None)
    out["eng"] = engagement(out["speak"], out.get("pct", 0))
    return out


def left_waiting(s) -> bool:
    return any(not answered and (b - a).total_seconds() > ANSWER_S
               for (a, b), answered in zip(s["hand_spans"], s["hand_ans"]))


def engagement(speak, pct) -> str:
    return ("● Spoke" if speak > 0 else "◆ Visible listener" if pct >= 80
            else "◐ Partly visible" if pct >= 20 else "○ Camera off")


def group_model(roster, order, chats, chat_key_, found=None) -> dict:
    """Group the dashboard's per-person stats by roster group/communicator (no metric re-implementation).
    order = [(zoom display name, stats)], chats = {chat_key: {"msgs": [...]}}. Who is who comes from `found`."""
    found = found or attendance.summarise(zoom_list(order), roster, attendance.no_choices())
    stats = dict(order)
    per = {}      # roster name -> merged metrics
    unmatched = []
    for bucket, label, zooms in _records(order, found):
        listed = label in roster.people and bucket in ("attended", "skipped")
        if bucket == "skipped":
            continue
        m = merge_stats([stats[z] for z in zooms])
        joined = m["present"] > 0 or m["speak"] > 0
        sent = {k: len(chats[k]["msgs"]) for k in map(chat_key_, zooms) if k in chats}
        row = dict(joined=joined, present=m["present"] / 60, cam=m["pct"], talk=m["speak"] / 60,
                   hands=m["hand_n"], chat=sum(sent.values()), zoom=list(zooms))
        if listed:
            per[label] = row
        elif joined:
            unmatched.append(dict(row, name=label if bucket == "guest" else zooms[0], role="", listed=True))
    joined_names = {n for n, r in per.items() if r["joined"]}
    blank = dict(joined=False, present=0, cam=0, talk=0, hands=0, chat=0, zoom=[])
    blocks, summary = [], []
    for b in rostermod.arrange(roster, joined_names):
        rows = []
        for e in b.entries:
            r = dict(per.get(e.name) or blank)
            rows.append(dict(r, name=e.name, role=e.role, listed=e.listed, skipped=e.name in found.skipped))
        nj = sum(1 for r in rows if r["joined"])
        comm = next((r for r in rows if r["role"] == "communicator"), None)
        label = (f"Group {b.group}" if b.kind == "group" else "Unassigned" if b.kind == "unassigned"
                 else rostermod.STAFF_LABEL)
        total = sum(1 for r in rows if not r["skipped"])
        blocks.append(dict(kind=b.kind, group=b.group, label=label, communicator=b.communicator, rows=rows,
                           joined=nj, total=total, comm_joined=None if not comm else comm["joined"]))
        summary.append(dict(label=label, group=b.group, kind_group=b.kind == "group", communicator=b.communicator,
                            comm_joined=None if not comm else comm["joined"], joined=nj, total=total,
                            pct=100 * nj / total if total else 0, talk=sum(r["talk"] for r in rows)))
    info = {z: rostermod.person_groups(roster, label) for z, (bucket, _, label) in found.who.items()
            if bucket == "attended" and label in roster.people}
    unmatched.sort(key=lambda r: r["name"].casefold())
    return dict(blocks=blocks, summary=summary, unmatched=unmatched, info=info, found=found)


def people_order(order, gm):
    """People table order with a roster: group, communicator first, name; not on roster last."""
    def key(item):
        name = item[0]
        inf = gm["info"].get(name)
        return (inf[0] if inf else (2000, 0), name.casefold())
    return sorted(order, key=key)


COUNTED_AS = {"attended": "Attended", "guest": "Guest", "team": "Host or helper", "skipped": "Not counted",
              "unsorted": "Not sorted"}


def group_cols(gm, name):
    """(Group, Communicator) text of a Zoom display name for the People table / CSV."""
    inf = gm["info"].get(name)
    return (inf[1], inf[2]) if inf else ("Not on roster", "")


def groups_card(gm, esc, mins=lambda v: f"{v:.1f}") -> str:
    """The 'Groups' card: a summary table, then one block per group / unassigned / staff / not on roster."""
    def tick(v):
        return "" if v is None else " <span class=ok>&#10003;</span>" if v else " <span class=no>&#10007;</span>"

    srows = "".join(
        f"<tr><td>{esc(x['label'])}</td><td>{esc(x['communicator'])}</td>"
        f"<td>{'' if x['comm_joined'] is None else 'Yes' if x['comm_joined'] else 'No'}</td>"
        f"<td class=n>{x['joined']} / {x['total']}</td><td class=n>{x['pct']:.0f}%</td><td class=n>{x['talk']:.1f}</td></tr>"
        for x in gm["summary"])
    out = ["<div class='card grp' id=groups><h2>Groups &amp; communicators</h2>",
           "<div class=wrap><table class=gs><thead><tr><th>Group</th><th>Communicator</th><th>Communicator joined</th>"
           "<th class=n>Joined / Total</th><th class=n>% joined</th><th class=n>Total talk min</th></tr></thead>"
           f"<tbody>{srows}</tbody></table></div>"]
    head = ("<thead><tr><th>Name</th><th>Status</th><th class=n>Present min</th><th class=n>Camera %</th>"
            "<th class=n>Talk min</th><th class=n>Hands</th><th class=n>Chat</th><th>Zoom name(s) as seen</th></tr></thead>")

    def row(r):
        nm = esc(r["name"]) or "(no name)"
        if r["role"] == "communicator":
            nm = f"<b>{nm}</b> <span class=tag>communicator</span>"
        if not r["listed"]:
            nm += " <span class=tag>not in class list</span>"
        if not r["joined"]:
            state = "Not counted" if r.get("skipped") else "Not joined"
            return (f"<tr class=nj><td>{nm}</td><td><span class='st x'>{state}</span></td>"
                    "<td class=n>&mdash;</td><td class=n>&mdash;</td><td class=n>&mdash;</td><td class=n>&mdash;</td>"
                    "<td class=n>&mdash;</td><td></td></tr>")
        return (f"<tr><td>{nm}</td><td><span class='st j'>Joined</span></td><td class=n>{mins(r['present'])}</td>"
                f"<td class=n>{r['cam']:.0f}%</td><td class=n>{mins(r['talk'])}</td><td class=n>{r['hands'] or ''}</td>"
                f"<td class=n>{r['chat'] or ''}</td><td>{esc('; '.join(r['zoom']))}</td></tr>")

    for b in gm["blocks"]:
        title = esc(b["label"])
        if b["kind"] == "group":
            title += f" &middot; {esc(b['communicator'])}{tick(b['comm_joined'])}"
        out.append(f"<h3>{title} &middot; {b['joined']} of {b['total']} joined</h3>"
                   f"<div class=wrap><table>{head}<tbody>{''.join(row(r) for r in b['rows'])}</tbody></table></div>")
    if gm["unmatched"]:
        out.append(f"<h3>Not on roster &middot; {len(gm['unmatched'])} people</h3>"
                   f"<div class=wrap><table>{head}<tbody>{''.join(row(r) for r in gm['unmatched'])}</tbody></table></div>")
    out.append("</div>")
    return "".join(out)


def groups_sheet(gm):
    """Excel 'Groups' sheet: one row per roster person per group (joined or not), then people not on the roster."""
    X, C = xlsx, xlsx.C
    rows = [["Group", "Communicator", "Name", "Role", "Listed", "Joined", "Present min", "Camera %", "Talk min",
             "Hands", "Chat", "Zoom names"]]

    def add(group, comm, r):
        j = r["joined"]
        rows.append([group, comm, r["name"], r["role"] or "not on roster", "yes" if r["listed"] else "no",
                     "Yes" if j else "Not counted" if r.get("skipped") else "No", C(r["present"], "min") if j else None,
                     C(r["cam"] / 100, "pct") if j else None, C(r["talk"], "min") if j else None,
                     C(r["hands"], "int") if j else None, C(r["chat"], "int") if j else None,
                     "; ".join(r["zoom"]) or None])

    for b in gm["blocks"]:
        for r in b["rows"]:
            add(b["group"] if b["group"] is not None else b["label"], b["communicator"], r)
    for r in gm["unmatched"]:
        add("Not on roster", "", r)
    last = max(len(rows), 2)
    return X.Sheet("Groups", rows, widths=[14, 16, 28, 13, 8, 8, 11, 10, 9, 7, 7, 40], freeze=(1, 3), table="tGroups",
                   cond=[X.Expression(f"A2:L{last}", f'$F2="No"', "bad")])


def make_workbook(m: dict) -> bytes:
    """Build the Excel workbook bytes from the dashboard's computed model `m` (no metric re-implementation)."""
    X = xlsx
    C = X.C
    order, t0, t1 = m["order"], m["t0"], m["t1"]
    chat_key_, room_label_ = m["chat_key"], m["room_label"]

    tz = m["tz"]
    tz_name = zone_label(tz)

    def local(dt):
        return dt.astimezone(tz) if dt else None

    def how_to(lines):
        return [[t.format(tz=tz_name)] for t in lines]

    people_cols = [(name, about.format(tz=tz_name)) for name, about in PEOPLE_COLS]

    # ---- People -------------------------------------------------------------------
    gm = m.get("groups")
    p_rows = [[n for n, _ in people_cols] + (["Group", "Communicator"] if gm else [])]
    for p in m["persons"]:
        s = p["stats"]
        react = "; ".join(f"{k} ×{v}" for k, v in sorted(s["react"].items(), key=lambda kv: (-kv[1], kv[0])))
        p_rows.append([p["name"], KIND_LABEL[p["kind"]], s["eng"], C(s["devices"], "int"), C(local(s["first"]), "time"),
                       C(local(s["last"]), "time"), C(s["present"] / 60, "min"), C(s["camera"] / 60, "min"),
                       C(s["pct"] / 100, "pct"), C(s["unmuted"] / 60, "min"), C(s["speak"] / 60, "min"),
                       C(s["turns"], "int"), C(s["speak"] / m["total_speak"], "pct"), C(s["hand_n"], "int"),
                       C(s["hand_t"] / 60, "min"), react, C(p["messages"], "int"), p["rooms"],
                       COUNTED_AS.get(p["cat"], ""), "; ".join(p["zoom"])]
                      + (list(group_cols(gm, p["primary"])) if gm else []))
    last = max(len(p_rows), 2)
    people = X.Sheet("People", p_rows, widths=[28, 13, 18, 8, 9, 9, 11, 11, 10, 11, 10, 7, 10, 8, 11, 22, 13, 22, 15, 30]
                     + ([10, 16] if gm else []),
                     freeze=(1, 1), table="tPeople",
                     cond=[X.DataBar(f"G2:G{last}"), X.DataBar(f"K2:K{last}", "FFF59E0B"),
                           X.ColorScale3(f"I2:I{last}")])

    # ---- Activity (long format) -----------------------------------------------------
    act = [["Name", "Kind", "Detail", "Start", "End", "Minutes"]]

    def add_act(name, kind, detail, spans):
        for a, b in spans:
            act.append([name, kind, detail, C(local(a), "datetime_s"), C(local(b), "datetime_s"),
                        C(round((b - a).total_seconds() / 60, 3), "min")])

    for name, s in order:
        for kind, spans in (("Present", s["pres_spans"]), ("Camera on", s["cam_spans"]), ("Unmuted", s["mic_spans"]),
                            ("Speaking", s["speak_spans"]), ("Hand raised", s["hand_spans"])):
            add_act(name, kind, None, spans)
        for room, spans in sorted(m["room_spans"].get(chat_key_(name), {}).items()):
            add_act(name, "In room", room_label_(room), spans)
    activity = X.Sheet("Activity", act, widths=[28, 13, 18, 20, 20, 9], freeze=(1, 1), table="tActivity")

    # ---- Timeline heatmap -------------------------------------------------------------
    n_slots = max(1, math.ceil((t1 - t0).total_seconds() / SLOT_S))
    starts = [t0 + timedelta(seconds=SLOT_S * i) for i in range(n_slots)]
    tl = [["Name"] + [f"{local(x):%H:%M}" for x in starts]]

    def hit(spans, x):
        e = x + timedelta(seconds=SLOT_S)
        return any(a < e and b > x for a, b in spans)

    final = bool(m.get("final"))
    words = {3: "Speaking", 2: "Camera on", 1: "Present"}
    for name, s in order:
        row = [3 if hit(s["speak_spans"], x) else 2 if hit(s["cam_spans"], x)
               else 1 if hit(s["pres_spans"], x) else None for x in starts]
        tl.append([name] + [C(words[v] if final and v else v, "center") for v in row])
    rng = f"B2:{X.col_letter(n_slots)}{max(len(tl), 2)}"
    if final:
        tcond = [X.Expression(rng, 'B2="Present"', "leg1"), X.Expression(rng, 'B2="Camera on"', "leg2"),
                 X.Expression(rng, 'B2="Speaking"', "leg4")]
    else:
        tcond = [X.CellEquals(rng, 1, "leg1"), X.CellEquals(rng, 2, "leg2"), X.CellEquals(rng, 3, "leg4")]
    timeline = X.Sheet("Timeline", tl, widths=[28] + [6 if not final else 10] * n_slots, freeze=(1, 1),
                       table="tTimeline", cond=tcond)

    # ---- Chat -----------------------------------------------------------------------
    chat_rows = []
    for key, g in m["chats"].items():
        for (tm, tx), when in zip(g["msgs"], g["when"]):
            chat_rows.append((when or datetime.max.replace(tzinfo=tz),
                              [C(when, "time") if when else tm, g["name"], C(tx, "wrap"),
                               "yes" if key in m["stat_keys"] else "no"]))
    chat_rows.sort(key=lambda r: r[0])
    chat = X.Sheet("Chat", [["Time", "Name", "Message", "Matched person"]] + [r for _, r in chat_rows],
                   widths=[9, 26, 80, 15], freeze=(1, 0), table="tChat")

    # ---- Events -----------------------------------------------------------------------
    ev = [["Time", "Name", "Event"]]
    for t, k, n in m["events"]:
        ev.append([C(local(t), "time_s"), n, m["leave_label"](n, t) if k == "leave" else m["ev_text"](k, n, t)])
    events = X.Sheet("Events", ev, widths=[10, 28, 40], freeze=(1, 0), table="tEvents")

    # ---- Summary ----------------------------------------------------------------------
    def section(title):
        return [C(title, "section"), C(None, "section"), C(None, "section")]

    S = [[C(f"{m['seminar']} — Seminar report {m['date']}", "title")],
         [C("Session window", "bold"), f"{m['since_txt']} -> {m['last_read']} ({tz_name})"],
         [C("Generated", "bold"), f"{m['date']} {m['gen']} {tz_name}"],
         [], section("Headline numbers" if final else "Key figures")]
    S += m["kpis"]
    if not final:
        S += [[], section("Insights")] + [[t] for t in m["insights"]]
    if gm:
        S += [[], section("Group summary"),
              [C("Group / communicator", "header"), C("Joined / Total", "header"), C("Communicator joined", "header")]]
        for x in gm["summary"]:
            S.append([f"{x['label']}" + (f" - {x['communicator']}" if x["kind_group"] else ""),
                      f"{x['joined']} / {x['total']} ({x['pct']:.0f}%)",
                      "" if x["comm_joined"] is None else "Yes" if x["comm_joined"] else "No"])
    if final:
        notes = [[C("Notes", "title")]]
        if m["notes"]:
            notes += [[], section("Names to check")] + [[n] for n in m["notes"]]
        notes += [[], section("How to use")] + how_to(FINAL_HOW_TO)
        notes += [[], section("Timeline legend"),
                  [C("Speaking", "leg4"), "Speaking in that 5-minute slot"], [C("Camera on", "leg2"), "Camera on"],
                  [C("Present", "leg1"), "Present, camera off"], [C("blank", "center"), "Not seen"],
                  [], section("People sheet columns"), [C("Column", "header"), C("Meaning", "header")]]
        notes += [[a, b] for a, b in people_cols]
    else:
        if m["notes"]:
            S += [[], section("Names to check")] + [[n] for n in m["notes"]]
        S += [[], section("How to use")] + how_to(HOW_TO)
        S += [[], section("Timeline legend"),
              [C(3, "leg4"), "Speaking in that 5-minute slot"], [C(2, "leg2"), "Camera on"],
              [C(1, "leg1"), "Present, camera off"], [C("blank", "center"), "Not seen"],
              [], section("People sheet columns"), [C("Column", "header"), C("Meaning", "header")]]
        S += [[a, b] for a, b in people_cols]
    summary = X.Sheet("Summary", S, widths=[26, 62, 44])

    sheets = [summary, people, activity, timeline, chat, events]
    if gm:
        sheets.insert(1, groups_sheet(gm))
    if final:
        fu = [["List", "Name", "Group"]]
        for f in m["follow"]:
            fu += [[f["title"], n, g or None] for n, g in f["rows"]]
        sheets.insert(1, X.Sheet("Follow up", fu, widths=[28, 32, 16], freeze=(1, 0), table="tFollowUp"))
    jl = m["jl"]
    jfmt = lambda dt: C(local(dt), "time")  # noqa: E731
    role = lambda r: KIND_LABEL[r["kind"]]  # noqa: E731
    jrows = [["Name", "Role", "Group", "Joined", "Left", "Time in (min)", "Gaps", "Status"]]
    for r in jl["rows"]:
        jrows.append([r["name"], role(r), r["group"] or None, jfmt(r["first"]), jfmt(r["last"]),
                      C(r["present"] / 60, "min"), C(r["gaps"], "int"), r["text"]])
    erows = [["Name", "Role", "Group", "Joined", "Left", "Time in (min)"]]
    for r in jl_view(jl, "early"):
        erows.append([r["name"], role(r), r["group"] or None, jfmt(r["first"]), jfmt(r["last"]),
                      C(r["present"] / 60, "min")])
    at = 2 if final else 1
    sheets.insert(at, X.Sheet("Joins & leaves", jrows, widths=[28, 13, 18, 9, 9, 13, 7, 30], freeze=(1, 0),
                              table="tJoinsLeaves"))
    sheets.insert(at + 1, X.Sheet("Left early", erows, widths=[28, 13, 18, 9, 9, 13], freeze=(1, 0), table="tLeftEarly"))
    if m["rooms_last"]:  # ---- Rooms
        rt, rm = m["rooms_last"]
        rr = [["Read time", "Room", "Count", "Member", "Joined"]]
        for room in rm:
            for mem in room["members"] or [None]:
                rr.append([C(local(rt), "time_s"), room_label_(room["room"]), C(room["count"], "int"),
                           mem["name"] if mem else None,
                           ("yes" if mem.get("joined", True) else "no") if mem else None])
        sheets.append(X.Sheet("Rooms", rr, widths=[10, 22, 8, 30, 9], freeze=(1, 0), table="tRooms"))
    if final:
        sheets.append(X.Sheet("Notes", notes, widths=[26, 62, 44]))
    return X.Workbook(sheets).to_bytes()


# ---- final report (post-session page) -----------------------------------------------------------------

def dur_hm(sec) -> str:
    """'2 h 19 m' from 60 minutes up, else '41 m'."""
    m = int(round(sec / 60))
    return f"{m // 60} h {m % 60} m" if m >= 60 else f"{m} m"


def talk_m(sec) -> str:
    return f"{sec / 60:.1f} m" if sec > 0 else "—"


def date_long(d) -> str:
    return f"{d:%A}, {d.day} {d:%B %Y}"


def merge_people(order, gm, roster, roles=None, hosts=frozenset(), found=None) -> list:
    """One record per person for the report, as attendance.summarise tells them apart (`found`, else gm's)."""
    found = found or (gm["found"] if gm else
                      attendance.summarise(zoom_list(order, roles, hosts), roster, attendance.no_choices()))
    stats = dict(order)
    out = []
    for bucket, label, zooms in _records(order, found):
        m = merge_stats([stats[z] for z in zooms])
        rname = label if roster and bucket in ("attended", "skipped") and label in roster.people else None
        syms = [x for z in zooms for x in (z, stats[z].get("sym", "")) if x]
        primary = max(zooms, key=lambda z: stats[z]["present"])
        if rname:
            gk = rostermod.person_groups(roster, rname)[0]
            rroles = {e.role for e in roster.people[rname].entries}
            first = gk[0]
            if "staff" in rroles or "leader" in rroles:
                glabel, gnum, gsort = "Staff", None, (3000, 0)
            elif first < 1000:
                glabel, gnum, gsort = f"Group {first}", first, gk
            else:
                glabel, gnum, gsort = "Unassigned", None, gk
            disp = rname
            kind = ("leader" if "leader" in rroles else "host" if "staff" in rroles
                    else "communicator" if "communicator" in rroles else "participant")
            # a roster staff member is the leader when any of their Zoom names has ^
            if kind == "host" and symbol_kind(*syms, roles=roles) == "leader":
                kind = "leader"
        else:
            disp = label if bucket in ("attended", "guest", "team", "skipped") else SYM_STRIP_RE.sub("", label) or label
            # someone counted, or a guest, is a participant whatever symbol they use
            kind = "participant" if bucket in ("attended", "guest") else symbol_kind(
                *syms, roles=roles, host=any(ident_key(z) in hosts for z in zooms))
            glabel = KIND_LABEL[kind] if kind != "participant" else "Not on roster" if roster else ""
            gnum, gsort = None, (2000, 0)
        out.append(dict(key=(bucket, label if bucket else primary), cat=bucket, name=disp, roster=rname, kind=kind,
                        staff=kind != "participant", glabel=glabel, gnum=gnum, gsort=gsort, zoom=list(zooms),
                        primary=primary, stats=m, joined=m["present"] > 0 or m["speak"] > 0, present=m["present"],
                        pct=m.get("pct", 0), talk=m["speak"], hands=m.get("hand_n", 0), tags=set(m.get("tags", ())),
                        spans=[tuple(x) for x in m.get("pres_spans", ())], first=m.get("first"), last=m.get("last")))
    return out


def roster_people(gm) -> list:
    """Every roster person once: (name, label, joined, sort key); label Group N / Unassigned / Staff."""
    seen = {}
    for b in gm["blocks"]:
        label = "Staff" if b["kind"] == "staff" else "Unassigned" if b["kind"] == "unassigned" else f"Group {b['group']}"
        base = b["group"] if b["group"] is not None else 1001 if b["kind"] == "staff" else 1000
        for r in b["rows"]:
            cur = seen.get(r["name"])
            if cur is None:
                seen[r["name"]] = [r["name"], label, r["joined"], (base, 0 if r["role"] == "communicator" else 1)]
            else:
                cur[2] = cur[2] or r["joined"]
    return [tuple(v) for v in seen.values()]


ROOM_NUM_RE = re.compile(r"^\s*group\s*(\d+)\s*$", re.I)
POP_IN_READS = 2  # a communicator seen in fewer reads of a room than this is a pop-in, not a member


def room_label_of(room: str) -> tuple:
    """Group label and number of a breakout room: 'Group N' -> ('Group N', N); any other name stays as is."""
    m = ROOM_NUM_RE.match(room or "")
    return (f"Group {int(m.group(1))}", int(m.group(1))) if m else ((room or "").strip(), None)


def breakout_places(rooms_reads, people, key_fn=chat_key) -> tuple:
    """Group labels per person from the breakout-room reads. rooms_reads = [(ts, [{room, members:[{name, joined}]}])].
    Participants get the room they were seen in most often (a tie goes to the latest); communicators get every room
    seen in >= POP_IN_READS reads (else their most-seen one); hosts and leaders get none.
    Returns ({person key: [label, ...]}, {label: (number or None, sort base)})."""
    owner = {}
    for p in people:
        if p["kind"] in ("participant", "communicator", "assistant") and p.get("cat") != "skipped":
            for k in {key_fn(z) for z in p["zoom"]} | {key_fn(p["name"])}:
                if k:
                    owner[k] = p["key"]
    counts = defaultdict(lambda: defaultdict(lambda: [0, -1]))  # pkey -> label -> [reads, latest read index]
    for idx, (_, rooms) in enumerate(rooms_reads):
        seen = set()
        for room in rooms:
            label = room_label_of(room["room"])[0]
            for mem in room["members"]:
                pk = owner.get(key_fn(mem["name"]))
                if pk is not None and mem.get("joined", True) and (pk, label) not in seen:
                    seen.add((pk, label))
                    c = counts[pk][label]
                    c[0] += 1
                    c[1] = idx
    named = sorted({lbl for per in counts.values() for lbl in per if room_label_of(lbl)[1] is None}, key=str.casefold)
    meta = {}
    for per in counts.values():
        for lbl in per:
            num = room_label_of(lbl)[1]
            meta[lbl] = (num, num if num is not None else 500 + min(named.index(lbl), 400))
    kind = {p["key"]: p["kind"] for p in people}
    places = {}
    for pk, per in counts.items():
        best = max(per, key=lambda lbl: (per[lbl][0], per[lbl][1]))
        if kind[pk] in ("communicator", "assistant"):
            labels = [lbl for lbl in per if per[lbl][0] >= POP_IN_READS] or [best]
        else:
            labels = [best]
        places[pk] = sorted(labels, key=lambda lbl: (meta[lbl][1], lbl.casefold()))
    return places, meta


def apply_breakouts(gm, people, places, meta):
    """Override roster groups by breakout-room groups: updates the merged `people` in place and returns a new
    group model whose blocks are the breakout groups (then the roster blocks without the placed people)."""
    if not gm or not places:
        return gm
    by_key = {p["key"]: p for p in people}
    row_of = {}
    for b in gm["blocks"]:
        for r in b["rows"]:
            row_of.setdefault(r["name"], r)
    unm = {z: r for r in gm["unmatched"] for z in r["zoom"]}
    members = defaultdict(list)
    for pk, labels in places.items():
        p = by_key[pk]
        row = row_of.get(p["roster"]) if p["roster"] else next((unm[z] for z in p["zoom"] if z in unm), None)
        row = dict(row) if row else dict(joined=True, present=p["present"] / 60, cam=p["pct"], talk=p["talk"] / 60,
                                         hands=p["hands"], chat=0, zoom=list(p["zoom"]), listed=bool(p["roster"]))
        row.update(name=p["name"], role="communicator" if p["kind"] in ("communicator", "assistant") else "member", joined=True)
        row.setdefault("listed", True)
        for lbl in labels:
            members[lbl].append((p, row))
        p.update(glabel=", ".join(labels), gnum=meta[labels[0]][0],
                 gsort=(meta[labels[0]][1], 0 if p["kind"] in ("communicator", "assistant") else 1), placed=True)
    blocks = []
    info = dict(gm["info"])
    comm_of = {lbl: [p["name"] for p, r in rs if r["role"] == "communicator"] for lbl, rs in members.items()}
    for lbl in sorted(members, key=lambda x: (meta[x][1], x.casefold())):
        rows = sorted((r for _, r in members[lbl]),
                      key=lambda r: (0 if r["role"] == "communicator" else 1, r["name"].casefold()))
        comm = ", ".join(sorted(comm_of[lbl], key=str.casefold))
        blocks.append(dict(kind="group", group=meta[lbl][0], label=lbl, communicator=comm, rows=rows,
                           joined=len(rows), total=len(rows), comm_joined=True if comm else None))
    for pk, labels in places.items():
        p = by_key[pk]
        comm_txt = ", ".join(dict.fromkeys(n for lbl in labels for n in sorted(comm_of[lbl], key=str.casefold)))
        for z in p["zoom"]:
            info[z] = (p["gsort"], p["glabel"], comm_txt)
    placed_roster = {by_key[pk]["roster"] for pk in places if by_key[pk]["roster"]}
    for b in gm["blocks"]:
        rows = [r for r in b["rows"] if r["name"] not in placed_roster]
        if not rows:
            continue
        comm = next((r for r in rows if r["role"] == "communicator"), None)
        blocks.append(dict(b, rows=rows, joined=sum(1 for r in rows if r["joined"]),
                           total=sum(1 for r in rows if not r.get("skipped")),
                           comm_joined=None if not comm else comm["joined"]))
    placed_zoom = {z for pk in places for z in by_key[pk]["zoom"]}
    summary = [dict(label=b["label"], group=b["group"], kind_group=b["kind"] == "group", communicator=b["communicator"],
                    comm_joined=b["comm_joined"], joined=b["joined"], total=b["total"],
                    pct=100 * b["joined"] / b["total"] if b["total"] else 0,
                    talk=sum(r["talk"] for r in b["rows"])) for b in blocks]
    return dict(gm, blocks=blocks, summary=summary, info=info,
                unmatched=[r for r in gm["unmatched"] if not placed_zoom & set(r["zoom"])])


def _union_spans(spans, bridge=BRIDGE_S):
    out = []
    for a, b in sorted(spans):
        if out and (a - out[-1][1]).total_seconds() <= bridge:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def count_gaps(spans, breakout, slack_s=120.0, not_read=()) -> int:
    """Times a person dropped out and came back, ignoring gaps that overlap the breakout window or a time that
    wasn't recorded."""
    u = _union_spans(spans)
    n = 0
    for (_, a_end), (b_start, _) in zip(u, u[1:]):
        if breakout and a_end < breakout[1] + timedelta(seconds=slack_s) \
                and b_start > breakout[0] - timedelta(seconds=slack_s):
            continue
        if any(a_end < b + timedelta(seconds=slack_s) and b_start > a - timedelta(seconds=slack_s)
               for a, b in not_read):
            continue
        n += 1
    return n


JL_CHIPS = (("all", "All"), ("early", "Left early"), ("late", "Joined late"), ("inout", "In and out"))


def join_leave(people, since, breakout, in_now, final, last_seen, end, group_of, fmt_t, grace_s=180.0,
               not_read=(), came=None, gone_by=None) -> dict:
    """The 'Joins & leaves' model from merged people: rows with status early | late | inout | stay | in, chip counts
    and the default chip. last_seen(person) = latest sighting in the main list or a breakout room; end = last complete
    list read of the session. Left early = last seen more than grace_s before `end`."""
    late_cut = since + timedelta(minutes=10)
    rows = []
    for p in people:
        if not p["joined"] or not p["first"] or not p["last"]:
            continue
        gaps = count_gaps(p.get("spans", []), breakout, not_read=not_read)
        seen = max(p["last"], last_seen(p) or p["last"])
        after = room = False
        # when the arrival isn't known to the reading: the earliest it can have been
        hole = next((came[z, p["first"]] for z in p.get("zoom", ()) if came and (z, p["first"]) in came), None)
        arrived = f"between {fmt_t(hole)} and {fmt_t(p['first'])}" if hole else fmt_t(p["first"])
        late = (hole or p["first"]) > late_cut
        # the session ended (or the page was built) while breakout rooms were still open: people who vanished when
        # the rooms opened are in a room the recorder cannot see, not gone
        open_end = bool(breakout and end and (end - breakout[1]).total_seconds() <= grace_s)
        if (end and p["present"] > 0 and (end - seen).total_seconds() > grace_s and open_end
                and seen >= breakout[0] - timedelta(seconds=grace_s)):
            room = True
            st, text = "stay", "In a breakout room"
        elif end and p["present"] > 0 and (end - seen).total_seconds() > grace_s:
            after = bool(breakout and breakout[0] <= seen <= breakout[1] + timedelta(seconds=grace_s))
            st, text = "early", ""
        elif late:
            st, text = "late", f"Joined {arrived}" if hole else "Joined late"
        elif gaps >= 2:
            st, text = "inout", f"In and out · {gaps} gaps"
        elif not final and p["key"] in in_now:
            st, text = "in", "In the meeting"
        else:
            st, text = "stay", f"Joined {arrived}" if hole else "Stayed"
        gone = next((gone_by[z, seen] for z in p.get("zoom", ()) if gone_by and (z, seen) in gone_by), None)
        rows.append(dict(p=p, name=p["name"], kind=p["kind"], group=group_of(p), first=p["first"], last=seen,
                         present=p["present"], gaps=gaps, status=st, text=text, after=after, room=room,
                         came=arrived, hole=bool(hole),
                         left=f"between {fmt_t(seen)} and {fmt_t(gone)}" if gone else fmt_t(seen)))
        if st == "early":
            rows[-1]["text"] = f"Left early · left {rows[-1]['left']}" + (" (after breakouts)" if after else "")
    counts = {"all": len(rows)}
    for k, _ in JL_CHIPS[1:]:
        counts[k] = sum(1 for r in rows if r["status"] == k)
    rows.sort(key=lambda r: (0 if r["status"] == "early" else 1, r["last"] if r["status"] == "early" else r["first"],
                             r["name"].casefold()))
    return dict(rows=rows, counts=counts, chips=[(k, lbl, counts[k]) for k, lbl in JL_CHIPS],
                default="early" if counts["early"] else "all")


def jl_view(jl, key):
    """Rows of one chip, in display order (Left early by Left, the others by Joined)."""
    rows = [r for r in jl["rows"] if key == "all" or r["status"] == key]
    return sorted(rows, key=lambda r: (r["last"] if key == "early" else r["first"], r["name"].casefold()))


def final_numbers(people, gm, session_s, peak, fmt_t, found=None) -> dict:
    """Headline tiles, follow-up lists and chart data of the final report from merged `people`."""
    has_roster = gm is not None
    found = found or gm["found"]
    counted = [p for p in people if p["joined"] and p.get("cat") != "skipped"]
    parts = [p for p in counted if not p["staff"]]
    staff = [p for p in counted if p["staff"]]
    seen = [p for p in parts if p["present"] > 0]
    spoke = [p for p in parts if p["talk"] > 0]
    never = [p for p in seen if p["pct"] == 0]
    unans = [p for p in parts if "unans" in p["tags"]]
    all_talk = sum(p["talk"] for p in people if p["joined"])
    staff_talk = sum(p["talk"] for p in staff)
    peak_txt = f"peak {peak[1]} at {fmt_t(peak[0])}" if peak else ""
    tiles = []
    ctx, rp, on_list = peak_txt, roster_people(gm) if has_roster else [], None
    if has_roster:  # breakout rooms put guests and helpers in the groups too, so the groups aren't the class list
        j = len({p["roster"] for p in counted if p["roster"]})
        on_list = f"{j} of {j + len(found.not_joined)}"
        ctx = f"{on_list} on the class list" + (" · " + peak_txt if peak_txt else "")

    def tile(label, n, ctx=""):
        tiles.append(dict(label=label, value=str(n), unit="people", ctx=ctx))

    tile("Attended", len(found.attended), ctx)
    if has_roster:
        tile("Not joined", len(found.not_joined), attendance.to_check(len(attendance.notes(found))))
    tile("Guests", len(found.guests))
    tile("Hosts and helpers", len(found.team))
    tile("In Zoom", sum(1 for p in people if p["joined"]))
    if seen:
        med = sorted(p["present"] for p in seen)
        med = med[len(med) // 2] if len(med) % 2 else (med[len(med) // 2 - 1] + med[len(med) // 2]) / 2
        tiles.append(dict(label="Typical stay", value=dur_hm(med), unit="", ctx=f"median · session {dur_hm(session_s)}"))
        cam = sum(p["pct"] for p in seen) / len(seen)
        tiles.append(dict(label="Camera on", value=f"{cam:.0f}%", unit="of the time",
                          ctx=f"average per participant · {len(never)} never on"))
    else:
        tiles.append(dict(label="Typical stay", value="—", unit="", ctx=f"session {dur_hm(session_s)}"))
        tiles.append(dict(label="Camera on", value="—", unit="", ctx=""))
    share = f"{100 * len(spoke) / len(parts):.0f}%" if parts else "—"
    if staff_talk > 0 and all_talk > 0:
        tail = f"facilitators did {100 * staff_talk / all_talk:.0f}% of the talking"
    elif spoke and all_talk > 0:
        top = max(spoke, key=lambda p: p["talk"])
        tail = f"top speaker has {100 * top['talk'] / all_talk:.0f}%"
    else:
        tail = "no speech detected"
    tiles.append(dict(label="Spoke up", value=str(len(spoke)), unit="participants", ctx=f"{share} · {tail}"))

    def key(item):
        return (item[2], item[0].casefold())

    follow = []
    hands = sorted(((p["name"], p["glabel"], p["gsort"]) for p in unans), key=key)
    follow.append(dict(title="Hand raised, not answered", rows=[(n, g) for n, g, _ in hands], warn=True))
    if has_roster:
        nj = [(n, lbl, k) for n, lbl, _, k in rp if n in found.not_joined]
        nj.sort(key=key)
        follow.append(dict(title="Not joined", rows=[(n, g) for n, g, _ in nj], warn=False))
    nv = sorted(((p["name"], p["glabel"], p["gsort"]) for p in never), key=key)
    follow.append(dict(title="Camera never on", rows=[(n, g) for n, g, _ in nv], warn=False))
    ranked = sorted(spoke, key=lambda p: (-p["talk"], p["name"].casefold()))
    talking_staff = sorted((p for p in staff if p["talk"] > 0), key=lambda p: -p["talk"])
    return dict(tiles=tiles, follow=follow, on_list=on_list, parts=parts, staff=staff, seen=seen, never=never, spoke=spoke,
                ranked=ranked, talking_staff=talking_staff, staff_talk=staff_talk, all_talk=all_talk)


def wait_txt(sec) -> str:
    return "under 1 m" if sec < 60 else dur_hm(sec)


def live_numbers(base, gm, now_people, cam_people, hands, left, peak, fmt_t) -> dict:
    """Live-mode tiles and 'Needs attention' boxes on top of final_numbers() `base`.
    now_people / cam_people = sets of person keys in / with camera on in the latest complete read;
    hands = [(person, wait seconds)]; left = [(person, last seen)]; peak = (ts, n) of the main room or None."""
    n_now = len(now_people)
    peak_txt = f"peak {peak[1]} at {fmt_t(peak[0])}" if peak else ""
    ctx = peak_txt
    if gm is not None:
        ctx = " · ".join(x for x in (peak_txt, f"{base['on_list']} class list joined") if x)
    cam = len(cam_people)
    hands = sorted(hands, key=lambda h: (-h[1], h[0]["name"].casefold()))
    tiles = [dict(label="In the meeting", value=str(n_now), unit="people", ctx=ctx),
             dict(label="Camera on", value=str(cam), unit=f"of {n_now}",
                  ctx=f"{100 * cam / n_now:.0f}% right now" if n_now else ""),
             dict(label="Hands up", value=str(len(hands)), unit="", warn=bool(hands),
                  ctx=f"longest waiting {wait_txt(hands[0][1])}" if hands else "none waiting"),
             base["tiles"][-1]]
    left = sorted(left, key=lambda x: (x[1], x[0]["name"].casefold()))
    follow = [dict(title="Hands up", warn=True,
                   rows=[(p["name"], p["glabel"], f"waiting {wait_txt(w)}") for p, w in hands]),
              dict(title="Left early", warn=False, rows=[(p["name"], f"left {fmt_t(t)}") for p, t in left])]
    if gm is not None:
        follow.append(next(f for f in base["follow"] if f["title"] == "Not joined"))
    return dict(base, tiles=tiles, follow=follow)


def group_view(gm, stats, since, fmt_t, end_ref=None) -> list:
    """Per-block view for the final Groups card (groups, Unassigned, then Not on roster; staff block left out).
    stats = {zoom name: stats dict with tags/first/last}."""
    cut = since + timedelta(minutes=10)
    left_cut = end_ref - timedelta(seconds=180) if end_ref else None

    def view_row(r):
        if not r["joined"]:
            return dict(name=r["name"], joined=False, present=0, cam=0, talk=0, note="Not joined")
        ss = [stats[z] for z in r["zoom"] if z in stats]
        notes = []
        if r["role"] == "communicator":
            notes.append("communicator")
        if any("unans" in s.get("tags", ()) for s in ss):
            notes.append("Hand raised, not answered")
        firsts = [s["first"] for s in ss if s.get("first")]
        if firsts and min(firsts) > cut:
            notes.append(f"Joined at {fmt_t(min(firsts))}")
        lasts = [s["last"] for s in ss if s.get("last")]
        if left_cut and lasts and max(lasts) < left_cut:
            notes.append(f"Left at {fmt_t(max(lasts))}")
        return dict(name=r["name"], joined=True, present=r["present"] * 60, cam=r["cam"], talk=r["talk"] * 60,
                    note=" · ".join(notes))

    out = []
    for b in gm["blocks"]:
        if b["kind"] == "staff":
            continue
        rows = [view_row(r) for r in b["rows"]]
        joined = [r for r in rows if r["joined"]]
        out.append(dict(label=b["label"], communicator=b["communicator"], joined=b["joined"], total=b["total"],
                        spoke=sum(1 for r in joined if r["talk"] > 0),
                        camoff=sum(1 for r in joined if r["cam"] < 20),
                        notjoined=[r["name"] for r in rows if not r["joined"]], rows=rows, bar=True))
    if gm["unmatched"]:
        rows = [view_row(dict(r, role="")) for r in gm["unmatched"]]
        out.append(dict(label="Not on roster", communicator="", joined=len(rows), total=len(rows),
                        spoke=sum(1 for r in rows if r["talk"] > 0), camoff=sum(1 for r in rows if r["cam"] < 20),
                        notjoined=[], rows=rows, bar=False))
    return out


FINAL_CSS = """
:root{--bg:#F6F6F3;--surface:#FFFFFF;--border:#E4E3DE;--rule:#EEEDE9;--text:#161616;--text2:#55544F;--muted:#6B6A65;
--accent:#1D5FD1;--talk:#C2410C;--warn:#B45309;--warnbg:#FFF6E8;--warntext:#6B3A00;--track:#ECEBE7;--band:#EFEEEA;
--line:#D8D7D2;--head:#FAFAF8;--sel:#F6F8FD;--onaccent:#FFFFFF;--cam:#1baf7a;--hand:#6250d6}
@media (prefers-color-scheme:dark){:root{--bg:#111110;--surface:#1a1a19;--border:#2e2e2b;--rule:#262624;--text:#f0efec;
--text2:#c3c2b7;--muted:#9a998f;--accent:#5B8DEF;--talk:#E0703A;--warn:#F0A040;--warnbg:#2a2116;--warntext:#F0C078;
--track:#2a2a27;--band:#222220;--line:#3a3a36;--head:#1f1f1d;--sel:#1d2230;--onaccent:#0b0b0b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.page{max-width:1120px;margin:0 auto;padding:32px 20px 64px;display:flex;flex-direction:column;gap:20px}
.hd{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:16px}
.hd .k{font-size:13px;font-weight:600;color:var(--text2)} .hd h1{margin:4px 0;font-size:28px;font-weight:700;letter-spacing:-.01em}
.hd .s{font-size:14px;color:var(--text2)}
#xl{height:44px;padding:0 18px;border-radius:10px;border:1px solid var(--accent);background:var(--accent);color:var(--onaccent);font:600 14px system-ui,sans-serif;cursor:pointer}
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:20px;display:flex;flex-direction:column;gap:12px;min-width:0}
.card h2{margin:0;font-size:18px;font-weight:600} .card .sub{font-size:14px;color:var(--text2);margin-top:2px}
.lg{display:flex;flex-wrap:wrap;gap:16px;font-size:13px;color:var(--text2)} .lg span{display:flex;align-items:center;gap:6px}
.lg i{display:inline-block;border-radius:2px} svg.ch{width:100%;height:auto;display:block}
.eh{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:12px} .eh h2 span{color:var(--text2);font-weight:500}
#q{height:40px;width:240px;max-width:100%;padding:0 12px;border:1px solid var(--line);border-radius:8px;background:var(--surface);color:var(--text);font:14px system-ui,sans-serif}
svg.ch text{font-size:11px;fill:var(--muted);font-family:inherit} svg.ch .gl{stroke:var(--rule)} svg.ch .bl{stroke:var(--line)}
svg.ch text.pk{font-size:12px;font-weight:600;fill:var(--text)} svg.ch text.bk{fill:var(--text2)}
table{border-collapse:collapse;width:100%;min-width:760px;font-variant-numeric:tabular-nums}
th,td{padding:10px 8px;text-align:left;border-bottom:1px solid var(--rule);font-size:14px}
th{font-size:13px;font-weight:600;color:var(--text2);border-bottom:1px solid var(--border);padding:8px}
.nums{display:grid;grid-template-columns:repeat(auto-fit,minmax(104px,1fr));gap:10px}
.nb{display:flex;flex-direction:column;align-items:flex-start;gap:2px;padding:12px 14px;border:1px solid var(--border);border-radius:12px;background:var(--surface);color:var(--text);cursor:pointer;text-align:left;font:inherit}
.nb b{font-size:30px;line-height:1.1;font-weight:700;font-variant-numeric:tabular-nums} .nb span{font-size:13px;color:var(--text2)}
.nb:hover{border-color:var(--line)} .nb.on{border-color:var(--accent);background:var(--sel);box-shadow:inset 0 0 0 1px var(--accent)}
.nb.warn b{color:var(--warn)}
.nb small{font-size:12px;color:var(--warntext);font-weight:600} #notes ul{margin:0;padding-left:20px} #notes li{margin:4px 0}
.gcs{display:flex;flex-wrap:wrap;gap:8px}
.gc{height:34px;padding:0 12px;border-radius:999px;border:1px solid var(--line);background:var(--surface);color:var(--text);font:500 13px system-ui,sans-serif;cursor:pointer;font-variant-numeric:tabular-nums}
.gc.on{border-color:var(--accent);background:var(--sel);box-shadow:inset 0 0 0 1px var(--accent)}
.ctl{display:flex;flex-wrap:wrap;align-items:center;gap:12px} .lnk{border:0;background:none;color:var(--accent);font:500 14px system-ui,sans-serif;cursor:pointer;padding:6px 0}
.sx{overflow-x:auto} .num{font-variant-numeric:tabular-nums}
th button{all:unset;cursor:pointer;font:inherit;color:inherit;white-space:nowrap} th button:focus-visible{outline:2px solid var(--accent)}
th[aria-sort=ascending] button::after{content:' \\25B2';font-size:10px} th[aria-sort=descending] button::after{content:' \\25BC';font-size:10px}
td.w{color:var(--warn);font-weight:600} tr.pn td{color:var(--muted)}
.dn h2{margin:8px 0 0;font-size:18px} .dn .bd.stack{display:flex;flex-direction:column;gap:6px}
tr.main{cursor:pointer} tr.main:hover td{background:var(--sel)} tr.pn td{color:var(--muted)}
tr[hidden]{display:none} td small{display:block;color:var(--muted);font-size:12px} tr.drow td{background:var(--bg);white-space:normal}
.dn details{padding:12px 0;border-bottom:1px solid var(--rule)} .dn details:last-child{border-bottom:0}
.dn summary{font-weight:600;cursor:pointer} .dn summary span{color:var(--text2);font-weight:500}
.dn .bd{margin-top:8px;font-size:14px;color:var(--text2)}
.dn ul{list-style:none;margin:0;padding:0;max-height:360px;overflow-y:auto} .dn li{display:flex;gap:10px;flex-wrap:wrap;padding:3px 0;border-top:1px solid var(--rule)}
.dn li .tm{color:var(--muted);width:48px} .gi{padding:8px 0;border-top:1px solid var(--rule)} .gi:first-child{border-top:0}
.gm{display:grid;grid-template-columns:44px 1fr;gap:8px;margin-top:2px} .gm span{color:var(--muted);font-size:12px}
.gt{white-space:pre-wrap;overflow-wrap:anywhere;min-width:0} .glist{max-height:360px;overflow-y:auto}
.ft{color:var(--muted);font-size:12px}
.det{padding:6px 4px 10px;max-width:1100px} .dh{margin-bottom:8px}
.tl{position:relative;width:100%;height:22px;background:var(--track);border-radius:3px;overflow:hidden}
.tl i{position:absolute;top:0;height:22px} .tl i.p{background:var(--accent);opacity:.3} .tl i.c{background:var(--cam);top:5px;height:12px}
.tl i.m{background:var(--text2);top:18px;height:4px} .tl i.s{background:var(--talk);top:4px;height:4px} .tl i.h{background:var(--hand);top:0;height:4px}
.axis{position:relative;height:16px;font-size:11px;color:var(--muted)} .axis b{position:absolute;font-weight:400;transform:translateX(-50%)}
.legend{font-size:12px;color:var(--text2);margin:6px 0 10px} .legend i{display:inline-block;width:12px;height:8px;margin:0 4px 0 10px;vertical-align:middle}
.legend i.p{background:var(--accent);opacity:.3} .legend i.c{background:var(--cam)} .legend i.m{background:var(--text2)}
.legend i.s{background:var(--talk)} .legend i.h{background:var(--hand)}
dl{display:grid;grid-template-columns:200px 1fr;gap:6px 14px;margin:0} dt{font-weight:600} dt small{display:block;font-weight:400;color:var(--text2)}
dd{margin:0} .chip{display:inline-block;border:1px solid var(--border);background:var(--surface);border-radius:12px;padding:1px 8px;margin:0 4px 4px 0;font-size:12px}
.chip em{color:var(--text2);font-style:normal;margin-left:4px} .none{color:var(--muted);font-size:12px}
.acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.hp{border:1px solid var(--line);background:var(--surface);border-radius:999px;padding:10px 14px;font-weight:600;font-size:13px}
.hp small{font-weight:400;color:var(--text2);margin-left:8px}
.hp.ok{color:#1a7f4b;border-color:#1a7f4b} .hp.warn{color:var(--warn);border-color:var(--warn)} .hp.bad{color:#b3261e;border-color:#b3261e}
@media (prefers-color-scheme:dark){.hp.ok{color:#5fd493;border-color:#5fd493}.hp.bad{color:#ff8a80;border-color:#ff8a80}}
#snap{height:44px;padding:0 18px;border-radius:10px;border:1px solid var(--line);background:var(--surface);color:var(--text);font:600 14px system-ui,sans-serif;cursor:pointer}
@media (max-width:600px){dl{grid-template-columns:1fr}.page{padding:20px 16px 48px}.hd h1{font-size:24px}}
"""

XL_JS = """const xl=document.getElementById('xl');
xl.onclick=()=>{const bin=atob(document.getElementById('xlsx').textContent.trim()),u=new Uint8Array(bin.length);
for(let i=0;i<bin.length;i++)u[i]=bin.charCodeAt(i);
const a=document.createElement('a');
a.href=URL.createObjectURL(new Blob([u],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}));
a.download='seminar-'+window.STAMP+'.xlsx';
document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};
"""

FINAL_JS = """const q=document.getElementById('q'),tb=document.querySelector('#t tbody'),cnt=document.getElementById('cnt'),clr=document.getElementById('clr'),
rows=[...tb.querySelectorAll('tr.main,tr.pn')],nbs=[...document.querySelectorAll('.nb')],gcs=[...document.querySelectorAll('.gc')],
ths=[...document.querySelectorAll('th button')];
rows.forEach(r=>{const d=r.nextElementSibling;r._d=d&&d.classList.contains('drow')?d:null});
const S={num:'',group:'',q:'',sort:'',dir:1};
const has=(v,sep,k)=>(sep+v+sep).indexOf(sep+k+sep)>=0;
function apply(){
const v=S.q.trim().toLowerCase();let n=0;
for(const r of rows){const nj=r.classList.contains('pn');
let ok=(!v||r.dataset.n.includes(v))&&(!S.num||has(r.dataset.f,' ',S.num))&&(!S.group||has(r.dataset.g,'|',S.group));
if(ok&&nj&&S.num!=='nj'&&!S.group)ok=false;
r.hidden=!ok;if(ok)n++;
if(r._d)r._d.hidden=!(ok&&r.classList.contains('open'))}
const key=S.sort||(S.num==='left'?'sl':S.num==='spoke'?'st':'sg');
const dir=S.sort?S.dir:(key==='st'?-1:1);
const txt=key==='sn'||key==='ss';
const val=r=>txt?r.dataset[key]:(parseFloat(r.dataset[key])||0);
const cmp=(a,b)=>{const x=val(a),y=val(b);return x<y?-1:x>y?1:0};
const sorted=rows.slice().sort((a,b)=>cmp(a,b)*dir||(a.dataset.sn<b.dataset.sn?-1:a.dataset.sn>b.dataset.sn?1:0));
for(const r of sorted){tb.appendChild(r);if(r._d)tb.appendChild(r._d)}
ths.forEach(b=>{b.parentElement.setAttribute('aria-sort',b.dataset.k===key?(dir<0?'descending':'ascending'):'none')});
nbs.forEach(b=>b.classList.toggle('on',b.dataset.f===S.num));
gcs.forEach(b=>b.classList.toggle('on',b.dataset.g===S.group));
cnt.textContent='· '+n;
clr.hidden=!(S.num||S.group||S.q)}
nbs.forEach(b=>b.onclick=()=>{S.num=S.num===b.dataset.f?'':b.dataset.f;S.sort='';apply()});
gcs.forEach(b=>b.onclick=()=>{S.group=S.group===b.dataset.g?'':b.dataset.g;apply()});
q.oninput=()=>{S.q=q.value;apply()};
clr.onclick=()=>{S.num=S.group=S.q='';S.sort='';q.value='';apply()};
ths.forEach(b=>b.onclick=()=>{const k=b.dataset.k;
if(S.sort===k)S.dir=-S.dir;else{S.sort=k;S.dir=(k==='sn'||k==='sg'||k==='ss'||k==='si')?1:-1}apply()});
rows.forEach(r=>{if(!r.classList.contains('main'))return;
const go=()=>{const d=r._d,o=!r.classList.contains('open');r.classList.toggle('open',o);d.hidden=!o;r.setAttribute('aria-expanded',o)};
r.onclick=go;r.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();go()}}});
function fromHash(){let ok=false;
for(const p of location.hash.replace('#','').split('&')){const i=p.indexOf('=');if(i<0)continue;
const k=p.slice(0,i);let v=p.slice(i+1);try{v=decodeURIComponent(v)}catch(e){}
if(k==='f'&&nbs.some(b=>b.dataset.f===v)){S.num=v;ok=true}
if(k==='g'){if(v.length>1&&v[0]==='G'&&!isNaN(v.slice(1)))v='Group '+v.slice(1);
if(gcs.some(b=>b.dataset.g===v)){S.group=v;ok=true}}}
return ok}
fromHash();apply();
"""


LIVE_HEAD = """// snapshot: the page as loaded (before scripts changed it), auto-reload removed
const SNAP_SRC='<!doctype html>'+document.documentElement.outerHTML;
"""

SNAP_JS = """document.getElementById('snap').onclick=()=>{
const html=SNAP_SRC.split('setTimeout(()=>{saveState();location.'+'reload()},60000);').join('');
const a=document.createElement('a');
a.href=URL.createObjectURL(new Blob([html],{type:'text/html'}));
a.download='seminar-'+window.STAMP+'.html';
document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(a.href),1000)};
"""

LIVE_JS = """const KEY='zt-live';
function saveState(){try{sessionStorage.setItem(KEY,JSON.stringify({
o:[...document.querySelectorAll('details[id]')].filter(x=>x.open).map(x=>x.id),
r:rows.filter(r=>r.classList.contains('open')).map(r=>r.dataset.n),S:S,y:scrollY}))}catch(e){}}
try{const st=JSON.parse(sessionStorage.getItem(KEY)||'null');if(st){
(st.o||[]).forEach(id=>{const d=document.getElementById(id);if(d)d.open=true});
const op=new Set(st.r||[]);
rows.forEach(r=>{if(r.classList.contains('main')&&op.has(r.dataset.n)){r.classList.add('open');r.setAttribute('aria-expanded',true);r._d.hidden=false}});
Object.assign(S,st.S||{});q.value=S.q||'';apply();
scrollTo(0,st.y||0)}}catch(e){}
document.querySelectorAll('details[id]').forEach(d=>d.addEventListener('toggle',saveState));
for(const el of [...rows,...nbs,...gcs,...ths,clr])el.addEventListener('click',()=>setTimeout(saveState,0));
q.addEventListener('input',saveState);
addEventListener('scroll',saveState,{passive:true});
setTimeout(()=>{saveState();location.reload()},60000);
"""


def _esc(x) -> str:
    return html.escape(str(x), quote=True)


COUNT_NUMS = (("att", "Attended"), ("nj", "Not joined"), ("guest", "Guests"), ("team", "Hosts and helpers"),
              ("unsorted", "Not sorted"))  # the same numbers the web page and the WhatsApp text give
COUNT_FLAG = {"attended": "att", "guest": "guest", "team": "team", "unsorted": "unsorted"}
FINAL_NUMS = COUNT_NUMS + (("zoom", "In Zoom"), ("spoke", "Spoke"), ("left", "Left early"), ("late", "Joined late"),
                           ("unans", "Hand not answered"), ("never", "Camera never on"))
LIVE_NUMS = (("in", "In the meeting"),) + COUNT_NUMS + (("spoke", "Spoke"), ("left", "Left early"),
                                                        ("hands", "Hands up"), ("camoff", "Camera off"))
TEAM_TAG = "@team"


def short_group(label: str) -> str:
    """'Group 5' -> 'G5'; any other name is left as it is."""
    m = re.match(r"^Group (\d+)$", label)
    return f"G{m.group(1)}" if m else label


def norm_name(s: str) -> str:
    """Case, spaces, symbols and punctuation dropped - the 'is the Zoom name the same name?' test."""
    return re.sub(r"[\W_]+", "", s.casefold())


def _epoch(t) -> int:
    return int(t.timestamp()) if t else 0


def table_rows(people, gm, jl, in_now, final, waits, cam_now, detail_of, fmt_t, found=None) -> list:
    """The one people table: a dict per row (joined people, then roster people who never joined), in default order.
    waits = {person key: seconds a hand has been up}; cam_now = person keys with the camera on in the latest read;
    detail_of(person) = the details panel html. Filter flags: att nj guest team unsorted (what the person is counted
    as, from `found`), zoom in spoke never unans hands camoff left late (spoke / never / unans / hands / camoff are
    participants only). Someone marked "Don't count" has none but zoom and in."""
    tag_map = {}
    if gm:
        for b in gm["blocks"]:
            if b["kind"] != "staff":
                for r in b["rows"]:
                    if b["label"] not in tag_map.setdefault(r["name"], []):
                        tag_map[r["name"]].append(b["label"])
    jl_by = {r["p"]["key"]: r for r in jl["rows"]}
    rows = []
    for p in people:
        if not p["joined"]:
            continue
        team = p["staff"] or p["kind"] != "participant"
        tags = []
        if gm and p["kind"] in ("participant", "communicator", "assistant"):
            tags = list(tag_map.get(p["name"]) or ([p["glabel"]] if p["glabel"] == "Not on roster" else []))
        shorts = ", ".join(short_group(t) for t in tags)
        if p["kind"] in ("communicator", "assistant"):
            gtext = KIND_LABEL[p["kind"]] + (f" · {shorts}" if shorts else "")
        elif team:
            gtext = KIND_LABEL[p["kind"]]
        else:
            gtext = shorts
        if team:
            tags.append(TEAM_TAG)
        flags = [f for f in (COUNT_FLAG.get(p["cat"]), "zoom") if f]
        skipped = p["cat"] == "skipped"
        if p["key"] in in_now:
            flags.append("in")
        j = jl_by.get(p["key"])
        status, warn = "", False
        if j and j["status"] == "early" and not skipped:
            flags.append("left")
        elif j and j["status"] == "late" and not skipped:
            flags.append("late")
        if not p["staff"] and not skipped:
            if p["talk"] > 0:
                flags.append("spoke")
            if p["present"] > 0 and p["pct"] == 0:
                flags.append("never")
            if "unans" in p["tags"]:
                flags.append("unans")
            if p["key"] in waits:
                flags.append("hands")
            if p["key"] in in_now and p["key"] not in cam_now:
                flags.append("camoff")
        if skipped:
            status = "Not counted"
        elif not p["staff"] and final and "unans" in p["tags"]:
            status, warn = "Hand not answered", True
        elif not p["staff"] and p["key"] in waits:
            status, warn = f"Hand up {wait_txt(waits[p['key']])}", True
        elif j and j["status"] == "early":
            status, warn = f"Left {j.get('left') or fmt_t(j['last'])}" + (" · after breakouts" if j.get("after") else ""), True
        elif j and j["status"] == "late":
            status = f"Joined {j.get('came') or fmt_t(j['first'])}"
        elif j and j["status"] == "inout":
            status = "In and out"
        elif j and j.get("room"):
            status = "In a breakout room"
        elif j and j.get("hole"):
            status = f"Joined {j['came']}"
        first = p["first"]
        last = j["last"] if j else p["last"]
        rows.append(dict(
            key=p["key"], name=p["name"], zoom=p["primary"], zoom_differs=norm_name(p["primary"]) != norm_name(p["name"]),
            search=" ".join([p["name"]] + p["zoom"]).lower(), kind=p["kind"], tags=tags, group=gtext, flags=flags,
            span=f"{fmt_t(first)}–{fmt_t(last)}" if first and last else "—", present=p["present"], pct=p["pct"],
            talk=p["talk"], hands=p["hands"], status=status, warn=warn, nj=False,
            sg=(30000 + (3 - KIND_RANK[p["kind"]]) if team and p["kind"] not in ("communicator", "assistant")
                else p["gsort"][0] * 10 + p["gsort"][1]),
            si=_epoch(first), sl=_epoch(last) if "left" in flags else 0, detail=detail_of(p)))
    if gm:
        shown, found = {p["roster"] for p in people if p["joined"]}, found or gm["found"]
        for n, lbl, _, k in roster_people(gm):
            out_of_count = n in found.skipped and n not in shown
            if n not in found.not_joined and not out_of_count:
                continue
            staff = lbl == "Staff"
            tags = [] if staff else list(tag_map.get(n, []))
            rows.append(dict(
                key=("nj", n), name=n, zoom="", zoom_differs=False, search=n.lower(), kind="participant", tags=tags,
                group="Staff" if staff else ", ".join(short_group(t) for t in tags) or short_group(lbl),
                flags=[] if out_of_count else ["nj"], span="—", present=0, pct=0, talk=0, hands=0,
                status="Not counted" if out_of_count else "Not joined", warn=False, nj=True,
                sg=30002 if staff else k[0] * 10 + k[1], si=0, sl=0, detail=""))
    rows.sort(key=lambda r: (r["sg"], r["name"].casefold()))
    return rows


def number_buttons(rows, final, has_roster) -> list:
    """[(filter key, label, count of rows that filter shows, warn)] - the numbers above the table."""
    out = []
    for k, lbl in (FINAL_NUMS if final else LIVE_NUMS):
        if k == "nj" and not has_roster:
            continue
        n = sum(1 for r in rows if k in r["flags"])
        if k == "unsorted" and not n:
            continue
        out.append((k, lbl, n, k == "hands" and n > 0))
    return out


def group_chips(gm, rows) -> list:
    """[(filter key, chip text, title)] - one per group (joined/total), Unassigned, Not on roster and Team."""
    if not gm:
        return []
    out = []
    for b in gm["blocks"]:
        if b["kind"] == "staff":
            continue
        title = b["label"] + (f" · communicator: {b['communicator']}" if b["communicator"] else "")
        txt = f"{short_group(b['label'])} {b['joined']}/{b['total']}"
        out.append((b["label"], txt, title))
    n = sum(1 for r in rows if "Not on roster" in r["tags"])
    if n:
        out.append(("Not on roster", f"Not on roster {n}", "Not on roster"))
    n = sum(1 for r in rows if TEAM_TAG in r["tags"])
    if n:
        out.append((TEAM_TAG, f"Team {n}", "Leader, hosts and communicators"))
    return out


NICE_MAX = (4, 10, 20, 40, 50, 100, 200, 400, 500, 1000, 2000, 5000)


def attendance_svg(series, t0, t_end, breakout, fmt_t) -> str:
    """Line chart of the head-count per complete list read; breakout = (start, end) or None."""
    W, H, x0, x1, yt, yb = 680, 210, 40, 670, 20, 170
    if not series:
        return (f"<svg class=ch viewBox='0 0 {W} 120' role=img aria-label='No data'>"
                f"<text x='{W / 2}' y=60 text-anchor=middle>No list reads recorded</text></svg>")
    span = max((t_end - t0).total_seconds(), 1)
    raw = max(n for _, n in series)
    ymax = next((v for v in NICE_MAX if v >= raw), raw)

    def X(t):
        return x0 + (x1 - x0) * min(max((t - t0).total_seconds() / span, 0), 1)

    def Y(v):
        return yb - (yb - yt) * v / ymax

    parts = []
    if breakout:
        bx = X(breakout[0])
        parts.append(f"<rect x='{bx:.1f}' y=16 width='{x1 - bx:.1f}' height='{yb - 14}' fill='var(--band)'/>")
    for k in range(5):
        y = yb - (yb - yt) * k / 4
        parts.append(f"<line class='{'bl' if k == 0 else 'gl'}' x1={x0} x2={x1} y1='{y:.1f}' y2='{y:.1f}'/>")
    for v in (0, ymax / 2, ymax):
        parts.append(f"<text x={x0 - 8} y='{Y(v) + 4:.1f}' text-anchor=end>{v:g}</text>")
    pts = " ".join(f"{X(t):.1f},{Y(n):.1f}" for t, n in series)
    parts.append(f"<polyline points='{pts}' fill=none stroke='var(--accent)' stroke-width=2.5 stroke-linejoin=round />")
    pk = max(series, key=lambda s: s[1])
    px, py = X(pk[0]), Y(pk[1])
    anchor = "start" if px < 70 else "end" if px > W - 100 else "middle"
    parts.append(f"<circle cx='{px:.1f}' cy='{py:.1f}' r=4 fill='var(--accent)'/>"
                 f"<text class=pk x='{px:.1f}' y='{py - 9:.1f}' text-anchor={anchor}>Peak {pk[1]} · {fmt_t(pk[0])}</text>")
    if breakout:
        parts.append(f"<text class=bk x='{(X(breakout[0]) + x1) / 2:.1f}' y=34 text-anchor=middle>Breakouts</text>")
    step = 1800 if span >= 5400 else 600 if span >= 1200 else 300
    tk = t0 + timedelta(seconds=(-t0.timestamp()) % step)
    while tk <= t_end:
        parts.append(f"<text x='{X(tk):.1f}' y=192 text-anchor=middle>{fmt_t(tk)}</text>")
        tk += timedelta(seconds=step)
    label = f"Attendance peaked at {pk[1]} at {fmt_t(pk[0])}" + (
        f"; breakout rooms from {fmt_t(breakout[0])}" if breakout else "")
    return f"<svg class=ch viewBox='0 0 {W} {H}' role=img aria-label='{_esc(label)}'>{''.join(parts)}</svg>"


def _people_html(fm) -> str:
    rows = fm["rows"]
    out = []
    for r in rows:
        data = (f"data-n='{_esc(r['search'])}' data-g='{_esc('|'.join(r['tags']))}' data-f='{' '.join(r['flags'])}' "
                f"data-sn='{_esc(r['name'].casefold())}' data-sg='{r['sg']}' data-si='{r['si']}' data-sp='{r['present']:.0f}' "
                f"data-sc='{r['pct']:.0f}' data-st='{r['talk']:.0f}' data-sh='{r['hands']}' "
                f"data-ss='{_esc(r['status'].casefold())}' data-sl='{r['sl']}'")
        if r["nj"]:
            out.append(f"<tr class=pn {data}><td>{_esc(r['name'])}</td><td>{_esc(r['group'])}</td><td>—</td><td>—</td>"
                       f"<td>—</td><td>—</td><td></td><td>{_esc(r['status'])}</td></tr>")
            continue
        zname = f"<small>{_esc(r['zoom'])}</small>" if r["zoom_differs"] else ""
        cls = " class=w" if r["warn"] else ""
        out.append(
            f"<tr class=main tabindex=0 aria-expanded=false {data}><td>{_esc(r['name'])}{zname}</td>"
            f"<td>{_esc(r['group'])}</td><td>{_esc(r['span'])}</td><td>{dur_hm(r['present'])}</td><td>{r['pct']:.0f}%</td>"
            f"<td>{talk_m(r['talk'])}</td><td>{r['hands'] or ''}</td><td{cls}>{_esc(r['status'])}</td></tr>"
            f"<tr class=drow hidden><td colspan=8>{r['detail']}</td></tr>")
    heads = (("sn", "Name"), ("sg", "Group"), ("si", "In"), ("sp", "Present"), ("sc", "Camera"), ("st", "Talk"),
             ("sh", "Hands"), ("ss", "Status"))
    th = "".join(f"<th aria-sort=none><button type=button data-k='{k}'>{lbl}</button></th>" for k, lbl in heads)
    n = sum(1 for r in rows if not r["nj"])
    return (f"<section class=card id=people><div class=eh><h2>People <span id=cnt>· {n}</span></h2><div class=ctl>"
            "<input id=q type=search placeholder='Search name or Zoom name' aria-label='Search name or Zoom name'>"
            "<button type=button id=clr class=lnk hidden>Clear filters</button></div></div>"
            f"<div class=sx><table id=t><thead><tr>{th}</tr></thead><tbody>{''.join(out)}</tbody></table></div></section>")


def _more_html(fm) -> str:
    legend = "<span><i style='width:12px;height:3px;background:var(--accent)'></i>In the main room</span>"
    if fm["breakout"]:
        legend += "<span><i style='width:12px;height:10px;background:var(--band)'></i>Breakout rooms</span>"
    items = [f"<details id=m-chart><summary>Attendance chart</summary><div class=bd><div class=lg>{legend}</div>"
             f"{fm['svg']}</div></details>"]
    team = fm["team"]
    groups = [("Leader", team["leader"]), ("Staff", team["host"]), ("Communicators", team["communicator"]),
              ("Assisting group", team.get("assistant", []))]
    n_team = sum(len(v) for _, v in groups)
    lines = "".join(f"<div><b>{lbl}:</b> {_esc(', '.join(v))}</div>" for lbl, v in groups if v)
    items.append(f"<details id=m-team><summary>Team <span>· {n_team}</span></summary>"
                 f"<div class=bd>{lines or 'Nobody'}</div></details>")
    how = "Read from Zoom's participant list every few seconds. Speaking = Zoom's active-speaker label (±3 s)."
    body = [f"<div>{how}</div>", f"<div>{_esc(SYMBOL_RULE)}</div>"]
    if fm.get("groups_note"):
        body.append(f"<div>{_esc(fm['groups_note'])}</div>")
    if fm["dups"]:
        body.append(f"<div>Two devices, counted once: {_esc(', '.join(fm['dups']))}</div>")
    body.append(f"<div>Recording quality: {_esc(fm['quality'])}</div>")
    body.append(f"<div>{fm['quality_html']}</div>")
    if fm["rooms_html"]:
        body.append(f"<details id=m-rooms><summary>Breakout rooms</summary><div class=bd>{fm['rooms_html']}</div></details>")
    body.append(f"<details id=m-events><summary>Joins and leaves <span>· {fm['n_events']} events</span></summary>"
                f"<div class=bd>{fm['events_html']}</div></details>")
    items.append(f"<details id=m-how><summary>How it's measured</summary><div class='bd stack'>{''.join(body)}</div></details>")
    return f"<section class='card dn' id=more><h2>More</h2>{''.join(items)}</section>"


def final_page(fm, live=False) -> str:
    """Render the report page from the assembled model `fm`; live=True is the auto-refreshing in-session version."""
    check = attendance.to_check(len(fm.get("notes", ())))
    nums = "".join(
        f"<button type=button class='nb{' warn' if warn else ''}' data-f='{k}'><b>{n}</b><span>{_esc(lbl)}</span>"
        + (f"<small>{_esc(check)}</small>" if k == "nj" and check else "") + "</button>"
        for k, lbl, n, warn in fm["nums"])
    notes = "".join(f"<li>{_esc(n)}</li>" for n in fm.get("notes", ()))
    notes = f"<section class=card id=notes><h2>Notes</h2><ul>{notes}</ul></section>" if notes else ""
    gaps = "<br>".join(_esc(n) for n in fm.get("not_recorded", ()))
    gaps = f"<section class=card id=gaps><p><b>{gaps}</b></p></section>" if gaps else ""
    chips = "".join(f"<button type=button class=gc data-g='{_esc(k)}' title='{_esc(t)}'>{_esc(txt)}</button>"
                    for k, txt, t in fm["gchips"])
    if live:
        kind, name = "Seminar live", f"Seminar live {fm['date']}"
        pill, lr = fm["pill"], fm["lr"]
        acts = (f"<div class=acts><div class='hp {_esc(pill[0])}' id=health>{_esc(pill[1])}<small>{_esc(lr)}</small></div>"
                "<button id=xl type=button>Download Excel</button>"
                "<button id=snap type=button title='Save this page as an HTML file'>Download HTML</button></div>")
        foot = f"Updated {_esc(fm['gen'])} {_esc(fm['tz'])}"
        js = LIVE_HEAD + XL_JS + FINAL_JS + SNAP_JS + LIVE_JS
    else:
        kind, name = "Seminar report", f"Seminar report {fm['date']}"
        acts = ("<div class=acts><button id=xl type=button>Download Excel</button>"
                "<button id=snap type=button title='Save this page as an HTML file'>Download HTML</button></div>")
        foot = f"Built {_esc(fm['built'])} {_esc(fm['tz'])}"
        js = LIVE_HEAD + XL_JS + FINAL_JS + SNAP_JS
        if fm.get("email_safe"):  # no embedded workbook, no Blob downloads: mail filters flag that as HTML smuggling
            acts, js = "", FINAL_JS
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'><title>{_esc(fm['seminar'])} · {name}</title>"
            f"<style>{FINAL_CSS}</style></head><body><div class=page>"
            f"<header class=hd><div><div class=k>{_esc(fm['seminar'])} · {kind}</div><h1>{_esc(fm['date_long'])}</h1>"
            f"<div class=s>{_esc(fm['sub'])}</div></div>{acts}</header>"
            f"{gaps}<section class=nums id=nums aria-label='Filters'>{nums}</section>{notes}"
            + (f"<section class=gcs id=gcs aria-label='Groups'>{chips}</section>" if chips else "")
            + f"{_people_html(fm)}{_more_html(fm)}<div class=ft>{foot}</div></div>"
            + ("" if fm.get("email_safe") else f"<script type=\"application/octet-stream\" id=xlsx>{fm['xlsx_b64']}</script>")
            + f"<script>window.STAMP='{_esc(fm['stamp'])}';\n{js}</script></body></html>")


# Excel runs a cell that starts with one of these, and text that starts a new cell or row part way through: after a
# line break, or after a semicolon where that is the list separator. "-)" is left alone: it is a smiley.
_FORMULA = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
_AFTER_BREAK_RE = re.compile(r"([;\r\n])(?=[^\S\r\n]*(?:[=+@＝＋－＠]|-(?!\))))")


def csv_text(x):
    """`x` as a CSV cell that a spreadsheet shows and never runs. Numbers stay numbers."""
    if not isinstance(x, str):
        return x
    x = _AFTER_BREAK_RE.sub(r"\1'", x)
    return "'" + x if x[:1] in ("\t", "\r") or x.lstrip().startswith(_FORMULA) else x


def build(raw_dir: Path, since: datetime, final: bool = False, export: dict | None = None, roster=None,
          *, seminar: str, tz: timezone = IST, choices: dict | None = None) -> str:
    """Render the page, with every time shown in `tz`. final=True: no auto-reload, health pill "Final". If `export`
    is a dict it is filled with the tabular model: people (header+rows), chat, events, summary_html, plus here_now,
    zoom_people and listed (class-list counts) for live.json."""
    everything = datetime(2000, 1, 1, tzinfo=timezone.utc)
    panel_all = load(raw_dir / "panel.jsonl", everything)
    hosts = {ident_key(person(i)) for r in panel_all for i in r.get("items", []) if host_row(i)}
    panel_all = [meeting_only(r) for r in panel_all]
    tiles_all = load(raw_dir / "tiles.jsonl", everything)
    tiles_all = [{**r, "tiles": [t for t in r["tiles"] if person(t)]} if "tiles" in r else r for r in tiles_all]
    rooms_all = load(raw_dir / "rooms.jsonl", everything)
    # what wasn't recorded: between good reads, and from the Start to the first and from the last to the Stop
    meta = session_times(raw_dir)
    started = max(since, meta["started"]) if meta.get("started") else None
    rec_gaps, not_recorded_lines = not_recorded([r for r in panel_all if r["_ts"] >= since], started, meta.get("ended"),
                                            meta.get("slept"), tz)
    # "joined late" is measured from when the list was first read, if that was after `since`
    rec_start = min((r["_ts"] for r in panel_all if r["_ts"] >= since and good_read(r)), default=since)
    late_base = max(since, rec_start)
    rooms_reads = [(r["_ts"], record_rooms(r)) for r in rooms_all]
    rooms_reads = [(t, rm) for t, rm in rooms_reads if rm]

    def me_in_room(ts):
        for t, rm in reversed(rooms_reads):
            if t <= ts:
                return (ts - t).total_seconds() <= 600 and any(
                    re.search(r"\((?:[^()]*,\s*)?me\)", m["name"], re.I) for room in rm for m in room["members"])
        return False

    panel = [r for r in panel_all if r["_ts"] >= since and r.get("status") == "ok"]
    ok_reads = [r for r in panel if read_complete(r)]
    ok_ids = {id(x) for x in ok_reads}
    # Zoom's own header count (expected) is the truth even when the row read was partial; a read whose header
    # count could not be parsed has no trustworthy count and is left out of the series and the away detection.
    cpanel = [r for r in panel if r.get("expected") or "expected" not in r]
    counts = [(r["_ts"], r.get("expected") or len(r["items"])) for r in cpanel]
    drop_times = find_drops(counts)
    away_idx = away_reads(counts, me_in_room)
    away_ts = [cpanel[i]["_ts"] for i in sorted(away_idx)]
    away_set = set(away_ts)
    full = [r for r in ok_reads if r["_ts"] not in away_set]  # away reads = unknown, not absent
    partial = [r for r in panel if id(r) not in ok_ids]
    full, short, came, gone_by = settle_short(full, rec_gaps)

    def span(verb, a, b):
        return f"{verb} between {a.astimezone(tz):%H:%M} and {b.astimezone(tz):%H:%M}"

    def vague(times):  # both ends in one minute: that minute is the answer
        return {k: v for k, v in times.items()
                if k[1].astimezone(tz).strftime("%H:%M") != v.astimezone(tz).strftime("%H:%M")}

    came, gone_by = vague(came), vague(gone_by)
    tiles = [r for r in tiles_all if r["_ts"] >= since and r.get("status") == "ok"]

    stats = defaultdict(lambda: {"present": 0.0, "camera": 0.0, "unmuted": 0.0, "speak": 0.0, "turns": 0,
                                 "first": None, "last": None, "cam_spans": [], "pres_spans": [],
                                 "pres_iv": [], "cam_iv": [], "mic_iv": [],
                                 "mic_spans": [], "speak_spans": [], "hand_spans": [], "react": {}})

    def add_span(spans, start, end, bridge=BRIDGE_S):
        # Bridge holes up to `bridge` s (a skipped partial read is unknown, not "off").
        if spans and start <= spans[-1][1] + timedelta(seconds=bridge):
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])

    # Identity merge: one row per ident_key; a second device is counted once, camera/mic on if either is.
    variants = defaultdict(set)
    for r in panel_all + tiles_all:
        for t in r.get("items", []) + r.get("tiles", []):
            variants[ident_key(person(t))].add(person(t))

    def display(key):
        return min(variants[key], key=lambda v: (len(v) - len(SYM_STRIP_RE.sub("", v)), v))

    for r, dur in slots(full, MAX_PANEL_SLOT, rec_gaps):
        end = r["_ts"] + timedelta(seconds=dur)
        by_key = defaultdict(list)
        for item in r["items"]:
            by_key[ident_key(person(item))].append(item.lower())
        for key, lows in by_key.items():
            s = stats[key]
            s["devices"] = max(s.get("devices", 1), len(lows))
            cam = any("video on" in x for x in lows)
            mic = any("audio unmuted" in x for x in lows)
            s["present"] += dur
            add_span(s["pres_spans"], r["_ts"], end)
            s["pres_iv"].append((r["_ts"], end))
            if cam:
                add_span(s["cam_spans"], r["_ts"], end)
                s["cam_iv"].append((r["_ts"], end))
            if mic:
                add_span(s["mic_spans"], r["_ts"], end, bridge=5)
                s["mic_iv"].append((r["_ts"], end))
            s["camera"] += dur if cam else 0
            s["unmuted"] += dur if mic else 0
            s["first"] = s["first"] or r["_ts"]
            s["last"] = r["_ts"]
    for r, dur in slots(tiles, MAX_TILE_SLOT):
        spk = [ident_key(person(t)) for t in r["tiles"] if "active speaker" in t.lower()]
        if spk:
            s = stats[spk[0]]
            s["speak"] += dur
            add_span(s["speak_spans"], r["_ts"], r["_ts"] + timedelta(seconds=dur), bridge=6)
    for s in stats.values():
        s["turns"] = len(s["speak_spans"])

    # ---- raised hands & reactions (panel + tiles, union) ---------------------------
    hand_iv = defaultdict(list)    # person -> [(start, end)]
    react_iv = defaultdict(list)   # (person, reaction) -> [(start, end)]

    def parts_of(t):
        return [x.strip() for x in t.split(",")]

    def scan(texts, a, b):
        for t in texts:
            parts = parts_of(t)
            if "Hand raised" in parts:
                hand_iv[ident_key(person(t))].append((a, b))
            for x in parts:
                if x.startswith("Reaction:"):
                    react_iv[(ident_key(person(t)), x[9:].strip())].append((a, b))

    for r, dur in slots(panel, MAX_PANEL_SLOT, rec_gaps):  # partial reads still prove a hand/reaction
        scan(r["items"], r["_ts"], r["_ts"] + timedelta(seconds=dur))
    for r, dur in slots(tiles, MAX_TILE_SLOT):
        scan(r["tiles"], r["_ts"], r["_ts"] + timedelta(seconds=dur))

    def merge(ivs, gap=HAND_GAP_S):
        out = []
        for a, b in sorted(ivs):
            if out and (a - out[-1][1]).total_seconds() <= gap:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
        return out

    for name, ivs in hand_iv.items():
        stats[name]["hand_spans"] = merge(ivs)
    for (name, kind), ivs in react_iv.items():
        stats[name]["react"][kind] = len(merge(ivs))
    for s in stats.values():
        s["hand_n"] = len(s["hand_spans"])
        s["hand_t"] = sum((b - a).total_seconds() for a, b in s["hand_spans"])
        s["hand_ans"] = [any(c < b + timedelta(seconds=ANSWER_S) and d > a for c, d in s["speak_spans"])
                         for a, b in s["hand_spans"]]
    hand_up_now = set()
    lt = tiles[-1]["_ts"] if tiles else None
    if full and (lt is None or full[-1]["_ts"] > lt):
        hand_up_now = {ident_key(person(i)) for i in full[-1]["items"] if "Hand raised" in parts_of(i)}
    elif tiles:
        hand_up_now = {ident_key(person(i)) for i in tiles[-1]["tiles"] if "Hand raised" in parts_of(i)}
    hand_up_now = {display(k) for k in hand_up_now}
    # guests are named "Guest / Inviter"; a symbol they copy (e.g. "^") must neither make them team nor skew
    # what that symbol means for everyone else
    person_sym = {k: "" if any(rostermod.is_guest_name(v) for v in vs) else next((x for x in (lead_symbol(v) for v in sorted(vs)) if x), "")
                  for k, vs in variants.items()}
    roles = infer_symbol_roles(person_sym.values())
    for k, s in stats.items():
        s["sym"] = person_sym.get(k, "")
    stats = {display(k): s for k, s in stats.items()}
    for s in stats.values():
        s.setdefault("devices", 1)

    def headcount(r):  # a short read: Zoom's own count, not the rows
        return r["expected"] if r["_ts"] in short else len({ident_key(person(i)) for i in r["items"]})

    now_count = headcount(full[-1]) if full else 0
    expected = full[-1].get("expected") if full else None
    total_speak = sum(s["speak"] for s in stats.values()) or 1
    has_speech = any(s["speak"] > 0 for s in stats.values())
    n_spoke = sum(1 for s in stats.values() if s["speak"] > 0)
    n_seen = sum(1 for s in stats.values() if s["present"] > 0)
    cam_now = len({ident_key(person(i)) for i in (full[-1]["items"] if full else []) if "video on" in i.lower()})
    last_full_ts = full[-1]["_ts"] if full else None

    def fmt_t(dt):
        return dt.astimezone(tz).strftime("%H:%M") if dt else ""

    def mins(sec):
        return f"{sec / 60:.1f}"

    t0 = since
    t1 = max([full[-1]["_ts"] + timedelta(seconds=60)] if full else [since + timedelta(minutes=1)])
    span_total = max((t1 - t0).total_seconds(), 1)

    def fmt_s(dt):
        return dt.astimezone(tz).strftime("%H:%M:%S")

    def dur_txt(sec):
        sec = int(round(sec))
        return f"{sec // 60} min {sec % 60:02d} s" if sec >= 60 else f"{sec} s"

    def short_dur(sec):
        sec = int(round(sec))
        return f"{sec // 60}m {sec % 60:02d}s" if sec >= 60 else f"{sec}s"

    def esc(x):
        return html.escape(x, quote=True)

    LABELS = {"p": "Present", "c": "Camera on", "m": "Unmuted", "s": "Speaking", "h": "Hand raised"}

    def timeline(s, wide=False):
        segs = []
        for cls, spans in (("p", s["pres_spans"]), ("c", s["cam_spans"]), ("m", s["mic_spans"]),
                           ("s", s["speak_spans"]), ("h", s["hand_spans"])):
            for a, b in spans:
                left = 100 * (a - t0).total_seconds() / span_total
                width = max(0.5, 100 * (b - a).total_seconds() / span_total)
                tip = f"{LABELS[cls]} {fmt_s(a)}–{fmt_s(b)} ({dur_txt((b - a).total_seconds())})"
                segs.append(f"<i class={cls} title='{tip}' style='left:{left:.2f}%;width:{width:.2f}%'></i>")
        return f"<div class='tl{' wide' if wide else ''}'>{''.join(segs)}</div>"

    def ranges(spans):
        return ", ".join(f"{fmt_t(a)}–{fmt_t(b)}" for a, b in spans) or "—"

    def chips(spans, seconds=False):
        if not spans:
            return "<span class=none>none</span>"
        f = fmt_s if seconds else fmt_t
        return "".join(f"<span class=chip>{f(a)}–{f(b)} <em>{dur_txt((b - a).total_seconds())}</em></span>"
                       for a, b in spans)

    def tick_times():
        step = 5 * 60 if span_total <= 30 * 60 else 15 * 60 if span_total <= 2 * 3600 else 30 * 60
        tk = t0 + timedelta(seconds=(-t0.timestamp()) % step)
        while tk <= t1:
            yield tk
            tk += timedelta(seconds=step)

    axis = ("<div class='axis wide'>" + "".join(
        f"<b style='left:{100 * (tk - t0).total_seconds() / span_total:.2f}%'>{fmt_t(tk)}</b>"
        for tk in tick_times()) + "</div>")

    # ---- chat ----------------------------------------------------------------------
    chat_path = raw_dir / "chat.jsonl"
    chat_ok = chat_path.exists()
    chats = {}  # key -> {"name", "msgs": [(time, text)], "when": [datetime or None], "sort": (date, time)}
    for m in load(chat_path, everything):
        sender, text = m.get("sender"), m.get("text")
        if not isinstance(sender, str) or not isinstance(text, str) or not chat_key(sender):
            continue
        tm = m.get("time") or fmt_t(m["_ts"])
        if m.get("time_inferred"):
            tm = "~" + tm
        when = chat_time(tm, m["_ts"].astimezone(tz))
        sort = ((when or m["_ts"].astimezone(tz)).date(), tm.lstrip("~"))
        g = chats.setdefault(chat_key(sender), {"name": sender.strip(), "msgs": [], "when": [], "sort": sort})
        g["msgs"].append((tm, text))
        g["when"].append(when)
    chat_keys = set(chats)
    stat_keys = defaultdict(list)
    for name in stats:
        stat_keys[chat_key(name)].append(name)
    matched_keys = {k for k in chats if k in stat_keys}

    # ---- joins & leaves ------------------------------------------------------------
    sets = [{display(ident_key(person(i))) for i in r["items"]} for r in full]
    present_now = set(sets[-1]) if sets else set()
    no_chat_now = sorted(n for n in present_now if chat_key(n) not in chat_keys)
    n_chat_seen = sum(1 for k in matched_keys for n in stat_keys[k] if stats[n]["present"] > 0)
    events = []  # (ts, "join"|"rejoin"|"leave", name)
    seen_ever = set(sets[0]) if sets else set()
    for idx in range(1, len(full)):
        cur, prev = sets[idx], sets[idx - 1]
        before = sets[idx - 2] if idx >= 2 else set()
        for p in cur - prev:
            if p in before:  # one-read flicker, not a real leave/join
                continue
            events.append((full[idx]["_ts"], "rejoin" if p in seen_ever else "join", p))
        if idx + 1 < len(full):
            for p in prev - cur:
                if p not in sets[idx + 1]:
                    events.append((full[idx]["_ts"], "leave", p))
        seen_ever |= cur
    move_label = {}  # (name, ts) -> label of a synthetic breakout event
    came = {(display(k), t): v for (k, t), v in came.items()}
    gone_by = {(display(k), t): v for (k, t), v in gone_by.items()}
    before = {r["_ts"]: full[i]["_ts"] for i, r in enumerate(full[1:])}  # read -> the one before it
    for t, k, n in events:
        if k == "leave" and (n, before[t]) in gone_by:
            move_label[(n, t)] = span("left", before[t], gone_by[(n, before[t])])
    for t, k, n, label in breakout_events(away_ts, rooms_reads, [(r["_ts"], st) for r, st in zip(full, sets)],
                                          lambda x: display(ident_key(person(x))),
                                          [(t, n) for t, k, n in events if k == "leave"]):
        events.append((t, k, n))
        move_label[(n, t)] = label
    events.sort(key=lambda e: e[0])
    ev_by_name = defaultdict(list)
    for e in events:
        ev_by_name[e[2]].append(e)
    EV_TXT = {"join": ("▲", "joined"), "rejoin": ("▲", "rejoined"),
              "leave": ("▼", "left the room (Zoom or breakout)"), "back": ("▲", "← back from breakout")}

    # ---- breakout rooms: who was seen in which room, and when -----------------------
    room_spans = defaultdict(lambda: defaultdict(list))  # key -> room -> [[start, end]]
    for idx, (t, rm) in enumerate(rooms_reads):
        nxt = rooms_reads[idx + 1][0] if idx + 1 < len(rooms_reads) else t + timedelta(seconds=60)
        end = t + timedelta(seconds=min((nxt - t).total_seconds(), 90))
        for room in rm:
            for mem in room["members"]:
                if mem.get("joined", True) and chat_key(mem["name"]):
                    add_span(room_spans[chat_key(mem["name"])][room["room"]], t, end, bridge=90)

    for t, k, n in events:
        if k in ("join", "rejoin") and (n, t) in came:
            move_label[(n, t)] = span(EV_TXT[k][1], came[(n, t)], t)

    def leave_label(name, t):
        """'→ Room N' when seen in a room afterwards, 'left Zoom' when absent from expanded rooms reads within 10 min after, else generic."""
        if (name, t) in move_label:
            return move_label[(name, t)]
        later = [(tt, rm) for tt, rm in rooms_reads
                 if 0 <= (tt - t).total_seconds() <= 600 and any(room["members"] for room in rm)]
        if not later:
            return EV_TXT["leave"][1]
        key = chat_key(name)
        for _, rm in later:
            for room in rm:
                if any(chat_key(mem["name"]) == key for mem in room["members"]):
                    return f"→ {room_label(room['room'])}"
        complete = any(sum(len(room["members"]) for room in rm) >= 0.8 * sum(room["count"] for room in rm)
                       for _, rm in later)  # "left Zoom" only if the rooms were (nearly) all expanded
        return "left Zoom" if complete else EV_TXT["leave"][1]

    def chat_html(names):
        msgs = [(when, m) for k in dict.fromkeys(map(chat_key, names)) if k in chats
                for m, when in zip(chats[k]["msgs"], chats[k]["when"])]
        if not msgs:
            return "<span class=none>no chat</span>"
        return "".join(f"<div class=gm><span>{esc(tm)}</span><div class=gt>{esc(tx)}</div></div>"
                       for _, (tm, tx) in sorted(msgs, key=lambda m: m[0] or datetime.max.replace(tzinfo=tz)))

    def ev_chips(names):
        evs = sorted((e for n in names for e in ev_by_name.get(n, ())), key=lambda e: e[0])
        if not evs:
            return "<span class=none>none</span>"
        return "".join(f"<span class=chip>{EV_TXT[k][0]} "
                       f"{esc((leave_label(name, t) if k == 'leave' else move_label.get((name, t), EV_TXT[k][1])).split(' (')[0])} "
                       f"<em>{fmt_t(t)}</em></span>" for t, k, name in evs)

    def room_chips(names):
        rs = defaultdict(list)
        for k in dict.fromkeys(map(chat_key, names)):
            for room, spans in room_spans.get(k, {}).items():
                rs[room] += spans
        if not rs:
            return "<span class=none>none seen</span>"
        return "".join(f"<span class=chip>{esc(room_label(room))} <em>{fmt_t(a)}–{fmt_t(b)}</em></span>"
                       for room, spans in sorted(rs.items()) for a, b in _union_spans(spans, bridge=90))

    def hand_chips(s):
        if not s["hand_spans"]:
            return "<span class=none>none</span>"
        return "".join(f"<span class=chip>{fmt_s(a)}–{fmt_s(b)} <em>{dur_txt((b - a).total_seconds())}"
                       f"{' · answered' if ans else ''}</em></span>"
                       for (a, b), ans in zip(s["hand_spans"], s["hand_ans"]))

    def react_txt(s):
        if not s["react"]:
            return "<span class=none>none</span>"
        return esc(", ".join(f"{k} ×{v}" for k, v in sorted(s["react"].items(), key=lambda kv: (-kv[1], kv[0]))))

    def details(name, s, names):
        cam_pct = 100 * s["camera"] / s["present"] if s["present"] else 0
        return (
            f"<div class=det><div class=dh><b>{html.escape(name)}</b> · first seen {fmt_t(s['first'])} · "
            f"last seen {fmt_t(s['last'])}</div>"
            f"{axis}{timeline(s, wide=True)}"
            f"<div class=legend><i class=p></i>present <i class=c></i>camera on <i class=m></i>unmuted "
            f"<i class=s></i>speaking <i class=h></i>hand raised</div>"
            f"<dl><dt>Present <small>{mins(s['present'])} min</small></dt><dd>{chips(s['pres_spans'])}</dd>"
            f"<dt>Camera on <small>{mins(s['camera'])} min · {cam_pct:.0f}%</small></dt><dd>{chips(s['cam_spans'])}</dd>"
            f"<dt>Unmuted <small>{mins(s['unmuted'])} min</small></dt><dd>{chips(s['mic_spans'])}</dd>"
            f"<dt>Speaking <small>{dur_txt(s['speak'])} · {s['turns']} turns · "
            f"{100 * s['speak'] / total_speak:.0f}% of talk</small></dt><dd>{chips(s['speak_spans'], seconds=True)}</dd>"
            f"<dt>Hand raised <small>{s['hand_n']} raises · {dur_txt(s['hand_t'])}</small></dt><dd>{hand_chips(s)}</dd>"
            f"<dt>Reactions</dt><dd>{react_txt(s)}</dd>"
            f"<dt>Chat</dt><dd>{chat_html(names)}</dd>"
            f"<dt>Joins &amp; leaves</dt><dd>{ev_chips(names)}</dd>"
            f"<dt>Breakout room</dt><dd>{room_chips(names)}</dd>"
            f"</dl></div>")

    # ---- per-person classification -------------------------------------------------
    dup_names = {n for n, s in stats.items() if s["devices"] > 1}
    dup_groups = sorted(dup_names)
    late_cut = late_base + timedelta(minutes=10)
    for name, s in stats.items():
        pct = 100 * s["camera"] / s["present"] if s["present"] else 0
        s["pct"] = pct
        tags = []
        if s["speak"] > 0:
            tags.append("spoke")
        elif s["present"] and pct >= 80:
            tags.append("listen")
        if s["present"] and 20 <= pct < 80:
            tags.append("partly")
        if s["present"] and s["camera"] == 0:
            tags.append("never")
        # first seen after a gap that began early: they may have been there in time
        if s["first"] and came.get((name, s["first"]), s["first"]) > late_cut:
            tags.append("late")
        if s["last"] and last_full_ts and (last_full_ts - s["last"]).total_seconds() > 180:
            tags.append("early")
        if s["hand_n"]:
            tags.append("raised")
        if left_waiting(s):
            tags.append("unans")
        if name in dup_names:
            tags.append("dup")
        if chat_key(name) in chat_keys:
            tags.append("chat")
        if name in present_now and chat_key(name) not in chat_keys:
            tags.append("nochat")
        s["tags"] = tags
        s["eng"] = engagement(s["speak"], pct)
    seg_count = defaultdict(int)
    for s in stats.values():
        for t in s["tags"]:
            seg_count[t] += 1

    order = sorted(stats.items(), key=lambda kv: (-kv[1]["speak"], -kv[1]["present"], kv[0].lower()))
    zoom = zoom_list(order, roles, hosts)
    found = attendance.summarise(zoom, roster, choices or attendance.no_choices())
    gm = group_model(roster, order, chats, chat_key, found) if roster else None
    kinds = {z: p["kind"] for p in merge_people(order, gm, roster, roles, hosts, found) for z in p["zoom"]}
    # ---- series for charts/sparklines ---------------------------------------------
    series = [(r["_ts"], headcount(r),
               len({ident_key(person(i)) for i in r["items"] if "video on" in i.lower()})) for r in full]
    peak = max(series, key=lambda x: x[1]) if series else None

    def spark(vals, color):
        if len(vals) < 2:
            return ""
        hi = max(vals) or 1
        n = len(vals) - 1
        pts = " ".join(f"{100 * i / n:.1f},{26 - 24 * v / hi:.1f}" for i, v in enumerate(vals))
        return (f"<svg viewBox='0 0 100 28' preserveAspectRatio='none' aria-hidden=true>"
                f"<polyline points='{pts}' fill=none stroke='var(--{color})' stroke-width=1.5 "
                f"vector-effect='non-scaling-stroke'/></svg>")

    # ---- KPI tiles -----------------------------------------------------------------
    ranked = [(n, s) for n, s in order if s["speak"] > 0]
    top = ranked[0] if ranked else None
    top_share = 100 * top[1]["speak"] / total_speak if top else 0
    top3 = 100 * sum(s["speak"] for _, s in ranked[:3]) / total_speak if ranked else 0
    dq_pct = 100 * len(ok_reads) / len(panel) if panel else None
    last_partial = fmt_t(partial[-1]["_ts"]) if partial else ""
    since_txt = f"{since.astimezone(tz):%H:%M}"
    pct_now = f"{100 * cam_now / now_count:.0f}% of present" if now_count else ""

    raisers = [(n, s) for n, s in order if s["hand_n"]]
    n_raised = len(raisers)
    n_raises = sum(s["hand_n"] for _, s in raisers)
    unanswered = [(n, s) for n, s in raisers if "unans" in s["tags"]]

    kpi_rows = []

    def kpi(val, label, ctx, extra=""):
        kpi_rows.append([plain(label), plain(str(val)), plain(ctx)])
        return f"<div class='card k'><div class=v>{val}</div><div class=l>{label}</div><div class=c>{ctx}</div>{extra}</div>"

    kpis = "".join([
        kpi((f"{now_count}" + (f" <small>of {expected}</small>" if expected else "")) if full else "—",
            "In meeting now", f"peak {peak[1]} at {fmt_t(peak[0])}" if peak else "no list read yet",
            spark([x[1] for x in series], "blue")),
        kpi(f"{cam_now}" if full else "—", "Camera on now", esc(pct_now) or "&nbsp;",
            spark([x[2] for x in series], "aqua")),
        kpi(f"{n_spoke}" if (full or tiles) else "—", "Spoke so far",
            f"{100 * n_spoke / n_seen:.0f}% of everyone seen" if n_seen else "&nbsp;"),
        kpi(f"{top_share:.0f}%" if top else "—", "Talk concentration",
            f"{esc(top[0])} leads; top 3 = {top3:.0f}%" if top else "no speech yet"),
        kpi(f"{dq_pct:.0f}%" if dq_pct is not None else "—", "Data quality",
            (f"of list reads complete since {since_txt} · last partial " + (last_partial or "none"))
            if panel else "no list reads yet"),
        kpi(f"{len(chats)}" if chat_ok else "—", "Wrote in chat",
            (f"{100 * n_chat_seen / n_seen:.0f}% of everyone seen" if n_seen else "&nbsp;")
            if chat_ok else "Chat not captured yet"),
        kpi(f"{n_raised}" if (full or tiles) else "—", "Hands raised",
            f"{len(hand_up_now)} up now" if (full or tiles) else "&nbsp;"),
    ])

    # ---- insights ------------------------------------------------------------------
    ins = []
    ins_txt = []
    last_items = full[-1]["items"] if full else []
    speaker_gap_rng = speaker_gap(
        [(r["_ts"], any("active speaker" in t.lower() for t in r["tiles"])) for r in tiles],
        any("audio unmuted" in i.lower() for i in last_items))

    def add(id_, glyph, text, cls=""):
        ins_txt.append(plain(f"{glyph} {text}"))
        ins.append(f"<li id='{id_}'" + (f" class={cls}" if cls else "") + f"><i>{glyph}</i>{text}</li>")

    def btn(seg_id):
        return f"<button data-go='{seg_id}'>Show them</button>"

    if panel_all and panel_all[-1].get("status") == "panel_collapsed":
        add("ins-collapsed", "⚠", "Participants panel filtered or collapsed — list reads are being skipped.")
    if away_ts:
        add("ins-away", "⚠", f"Observer appears to be in a breakout room — main-room presence paused "
            f"({fmt_t(away_ts[0])}–{fmt_t(away_ts[-1])}; those reads are treated as unknown, not absent).")
    for dt in drop_times:
        add("ins-drop-" + fmt_t(dt).replace(":", ""), "▼",
            f"Possible breakout at {fmt_t(dt)} — open Breakout Rooms and expand every room.")
    if speaker_gap_rng:
        add("ins-speaker", "⚠", f"No Active-speaker label from {fmt_t(speaker_gap_rng[0])} to "
            f"{fmt_t(speaker_gap_rng[1])} while people are unmuted — un-pin or show the video strip.")
    if peak:
        add("ins-attendance", "▲",
            f"Attendance peaked at <b>{peak[1]}</b> at <b>{fmt_t(peak[0])}</b>; <b>{now_count}</b> now.")
        if seg_count["late"]:
            add("ins-late", "▲", f"<b>{seg_count['late']}</b> joined after {fmt_t(late_cut)}. {btn('late')}")
        if seg_count["early"]:
            add("ins-early", "▼", f"<b>{seg_count['early']}</b> left before now. {btn('early')}")
        if now_count:
            txt = f"<b>{100 * cam_now / now_count:.0f}%</b> have camera on now."
            if seg_count["never"]:
                txt += f" <b>{seg_count['never']}</b> people have never turned their camera on. {btn('never')}"
            add("ins-camera", "●", txt)
    if has_speech and top:
        txt = (f"<b>{esc(top[0])}</b> has <b>{top_share:.0f}%</b> of talk time; "
               f"<b>{n_spoke - 1}</b> other people spoke.")
        if top_share > 60:
            txt += " Talk is concentrated — consider calling on others."
        add("ins-speak", "◆", txt)
    elif panel or tiles:
        add("ins-speak", "◆", "No speaking detected yet.")
    if seg_count["listen"]:
        add("ins-engage", "◆",
            f"<b>{seg_count['listen']}</b> listeners kept camera on ≥ 80% without speaking — "
            f"good candidates to invite in. {btn('listen')}")
    if dup_groups:
        shown = ", ".join(esc(n) for n in dup_groups[:3])
        more = " …" if len(dup_groups) > 3 else ""
        add("ins-dup", "●",
            f"<b>{len(dup_groups)}</b> people are on 2 devices (merged into one row): {shown}{more} {btn('dup')}")
    if raisers:
        up = sorted(hand_up_now)
        txt = (f"<b>{n_raised}</b> people raised a hand (<b>{n_raises}</b> raises); <b>{len(up)}</b> hands are up now"
               + (": " + ", ".join(esc(n) for n in up) if up else "") + ".")
        add("ins-hands", "✋", txt)
        if unanswered:
            add("ins-unans", "✋", f"<b>{len(unanswered)}</b> raised hands went unanswered for 2+ min: "
                + ", ".join(esc(n) for n, _ in unanswered) + f" {btn('unans')}")
    if chat_ok:
        txt = f"<b>{len(chats)}</b> people wrote in chat"
        if full:
            txt += f"; <b>{len(no_chat_now)}</b> present people haven't."
            if no_chat_now:
                txt += f" {btn('nochat')}"
        add("ins-chat", "✎", txt)
    add("ins-caveat", "●",
        "Speaking = Zoom's Active-speaker label (±3 s); people sharing one mic count as that account. "
        "Presence uses complete list reads only.", "cav")
    insights = f"<div class='card ins'><h2>Insights</h2><ul>{''.join(ins)}</ul></div>"

    # ---- health ---------------------------------------------------------------------
    now = datetime.now(timezone.utc)
    newest = max((r["_ts"] for r in panel_all + tiles_all), default=None)
    full_all = [r for r in panel_all if r.get("status") == "ok" and read_complete(r)]
    last_full_any = full_all[-1]["_ts"] if full_all else None
    last_tile_ok = max((r["_ts"] for r in tiles_all if r.get("status") == "ok"), default=None)
    last_panel_status = panel_all[-1].get("status") if panel_all else None
    lr = f"last list read {fmt_s(last_full_any)}" if last_full_any else "no list read yet"
    if newest is None or (now - newest).total_seconds() > 180:
        pill = ("bad", "■ Recorder stopped")
    elif last_panel_status == "panel_collapsed":
        pill = ("warn", "⚠ Participants panel filtered or collapsed")
    elif away_ts and panel and panel[-1]["_ts"] == away_ts[-1]:
        pill = ("warn", "⚠ Observer in a breakout room — main-room presence paused")
    elif last_panel_status != "ok" or last_full_any is None or (now - last_full_any).total_seconds() > 150:
        pill = ("warn", "⚠ Participants panel not readable")
    elif last_tile_ok is None or (now - last_tile_ok).total_seconds() > 30:
        pill = ("warn", "⚠ Speaker tiles delayed")
    elif speaker_gap_rng:
        pill = ("warn", "⚠ Speaker not visible — un-pin or show the video strip")
    else:
        pill = ("ok", "● Recording")
    now_local = datetime.now(tz)
    gen = now_local.strftime("%H:%M:%S")
    tz_name = zone_label(tz)
    date_txt = since.astimezone(tz).strftime("%Y-%m-%d")

    rooms_html = ""
    if rooms_reads:
        rt, rm = rooms_reads[-1]
        blocks = []
        for room in rm:
            names = [m["name"] + ("" if m.get("joined", True) else " (not joined)") for m in room["members"]]
            blocks.append(f"<div class=gi><b>{esc(room_label(room['room']))}</b> · {room['count']} participants"
                          + (f"<div class=gt>{esc(', '.join(names))}</div>" if names else
                             "<div class=none>members not expanded</div>") + "</div>")
        rooms_html = (f"<div class=none>read {fmt_t(rt)} {tz_name} · {sum(room['count'] for room in rm)} people in {len(rm)} rooms</div>"
                      f"<div class=glist>{''.join(blocks)}</div>")

    fm = None
    people = merge_people(order, gm, roster, roles, hosts, found)
    places, place_meta = breakout_places(rooms_reads, people) if rooms_reads else ({}, {})
    if gm and places:  # breakout-room membership overrides the roster group for this session
        gm = apply_breakouts(gm, people, places, place_meta)
    last_ts = full[-1]["_ts"] if full else since
    breakout = detect_breakout(away_ts, [(t, n) for t, n, _ in series], panel_all, last_ts, rooms_reads)
    main_end = breakout[0] if breakout else last_ts
    main_series = [(t, n) for t, n, _ in series if not (breakout and breakout[0] <= t <= breakout[1])]
    peak_m = max(main_series, key=lambda x: x[1]) if main_series else None
    numbers = final_numbers(people, gm, (main_end - since).total_seconds(), peak_m, fmt_t, found)
    z2p = {z: q for q in people for z in q["zoom"]}
    in_now = {z2p[z]["key"] for z in present_now if z in z2p}
    waits, cam_now_p = {}, set()
    if final:
        kpi_rows = [[t["label"], f"{t['value']} {t['unit']}".strip(), t["ctx"]] for t in numbers["tiles"]]
        ins_txt = []
    else:  # live: who is in the latest complete read, who waits with a hand up, who left
        cam_names = {display(ident_key(person(i))) for i in (full[-1]["items"] if full else []) if "video on" in i.lower()}
        cam_now_p = {z2p[z]["key"] for z in cam_names if z in z2p} & in_now
        ref_ts = max([r["_ts"] for r in (full[-1:] + tiles[-1:])], default=since)
        waits = {}
        for z in hand_up_now:
            q = z2p.get(z)
            if q:
                spans = stats[z]["hand_spans"]
                start = spans[-1][0] if spans else ref_ts
                waits[q["key"]] = (q, max(waits[q["key"]][1], (ref_ts - start).total_seconds())
                                   if q["key"] in waits else (ref_ts - start).total_seconds())
        observer_away = bool(away_ts and panel and panel[-1]["_ts"] == away_ts[-1])
        gone = []
        for q in people:
            if (not q["joined"] or q["staff"] or q["present"] <= 0 or q["key"] in in_now or not q["last"]
                    or observer_away or not full):
                continue
            if breakout and breakout[1] >= last_ts - timedelta(seconds=180):
                continue
            if breakout and breakout[0] <= q["last"] < breakout[1]:
                continue
            gone.append((q, q["last"]))
        numbers = live_numbers(numbers, gm, in_now, cam_now_p, list(waits.values()), gone, peak_m, fmt_t)
    def group_text(p):
        if p["roster"] and not p.get("placed"):
            return "Staff" if p["staff"] else rostermod.person_groups(roster, p["roster"])[1]
        return p["glabel"]

    room_last = {}
    for t, rm in rooms_reads:
        for room in rm:
            for mem in room["members"]:
                if mem.get("joined", True):
                    room_last[chat_key(mem["name"])] = max(t, room_last.get(chat_key(mem["name"]), t))

    def last_seen(p):
        return max((room_last[k] for k in [chat_key(z) for z in p["zoom"]] + [chat_key(p["name"])] if k in room_last),
                   default=None)

    jl = join_leave(people, late_base, breakout, in_now, final, last_seen, last_full_ts, group_text, fmt_t,
                    not_read=rec_gaps, came=came, gone_by=gone_by)

    rows = table_rows(people, gm, jl, in_now, final, {k: w for k, (_, w) in waits.items()}, cam_now_p,
                      lambda q: details(q["primary"], q["stats"], q["zoom"]), fmt_t, found)
    ev_li = "".join(
        f"<li><span class=tm>{fmt_t(t)}</span><b>{esc(n)}</b><span>"
        f"{esc(leave_label(n, t) if k == 'leave' else move_label.get((n, t), EV_TXT[k][1]))}</span></li>" for t, k, n in events)
    if chat_ok and chats:
        chat_note = f"{sum(len(g['msgs']) for g in chats.values())} chat messages."
        chat_list = "".join(
            f"<div class=gi><b>{esc(g['name'])}</b>"
            + "".join(f"<div class=gm><span>{esc(tm)}</span><div class=gt>{esc(tx)}</div></div>"
                      for tm, tx in g["msgs"])
            + "</div>" for _, g in sorted(chats.items(), key=lambda kv: kv[1]["sort"]))
        chat_list = f"<div class=glist>{chat_list}</div>"
    else:
        chat_note, chat_list = "Chat was not recorded this session.", ""
    incomplete = f"Last incomplete read at {last_partial}." if partial else "No incomplete reads."
    team = {k: sorted((q["name"] for q in people if q["joined"] and q["kind"] == k and q["cat"] != "skipped"),
                      key=str.casefold)
            for k in ("leader", "host", "communicator", "assistant")}
    fm = dict(
        seminar=seminar, team=team, notes=attendance.notes(found), not_recorded=not_recorded_lines,
        date=date_txt, date_long=date_long(since.astimezone(tz).date()), tz=tz_name,
        sub=(f"{fmt_t(since)} – {fmt_t(last_ts)} {tz_name}" if final
             else f"since {fmt_t(since)} · updated {gen} {tz_name}")
            + (f" · breakout rooms from {fmt_t(breakout[0])}" if breakout else ""),
        pill=pill, lr=lr, gen=gen,
        numbers=numbers, breakout=breakout,
        svg=attendance_svg(main_series, since, max(last_ts, breakout[1]) if breakout else last_ts, breakout, fmt_t),
        jl=jl, fmt_t=fmt_t, groups_note=(f"Groups are taken from breakout rooms (read {fmt_t(rooms_reads[0][0])}–"
                            f"{fmt_t(rooms_reads[-1][0])}).") if gm and places else "",
        rows=rows, nums=number_buttons(rows, final, gm is not None), gchips=group_chips(gm, rows), n_events=len(events),
        events_html=f"<ul>{ev_li}</ul>" if events else "No joins or leaves recorded.",
        dups=dup_groups, quality=(f"{dq_pct:.0f}% of reads complete" if dq_pct is not None else "no list reads"),
        quality_html=f"{esc(incomplete)} {esc(chat_note)}{chat_list}", rooms_html=rooms_html,
        built=now_local.strftime("%Y-%m-%d %H:%M"), stamp=download_stamp(now_local, since.astimezone(tz).date()))

    persons = []
    for p in people:
        keys = {chat_key(z) for z in p["zoom"]}
        persons.append(dict(
            p, messages=sum(len(chats[k]["msgs"]) for k in keys if k in chats),
            rooms="; ".join(dict.fromkeys(room_label(room) for k in sorted(keys)
                                          for room in sorted(room_spans.get(k, {}))))))
    persons.sort(key=lambda p: ((gm and gm["info"].get(p["primary"]) or ((2000, 0),))[0], p["name"].casefold()))

    if export is not None:
        cell = csv_text
        rows_out = []
        for p in persons:
            s = p["stats"]
            rows_out.append([cell(p["name"]), s["devices"], fmt_t(s["first"]), fmt_t(s["last"]), mins(s["present"]),
                             mins(s["camera"]), f"{s['pct']:.0f}", mins(s["unmuted"]), mins(s["speak"]), s["turns"],
                             f"{100 * s['speak'] / total_speak:.0f}", s["hand_n"], mins(s["hand_t"]),
                             cell("; ".join(f"{k} x{v}" for k, v in sorted(s["react"].items(), key=lambda kv: (-kv[1], kv[0])))),
                             p["messages"], cell(p["rooms"]), COUNTED_AS.get(p["cat"], ""), cell("; ".join(p["zoom"]))]
                            + ([cell(v) for v in group_cols(gm, p["primary"])] if gm else []))
        export["here_now"] = (now_count if full[-1]["_ts"] in short else len(in_now)) if full else None  # never read is not nobody
        export["not_recorded"] = not_recorded_lines
        export["listed"] = None
        if gm:
            came = len(found.attended)
            export["listed"] = {"joined": came, "total": came + len(found.not_joined)}
        export["zoom_people"] = [dict(p, kind=kinds[p["name"]]) for p in zoom]  # "kind" may come from the class list
        export["built"] = attendance.counted(found)
        export["people_header"] = ["name", "devices", "first_seen", "last_seen", "present_min", "camera_min",
                                   "camera_pct", "unmuted_min", "talk_min", "turns", "talk_share_pct", "raises",
                                   "hand_up_min", "reactions", "chat_messages", "rooms", "counted_as",
                                   "zoom_names"] + (
                                       ["group", "communicator"] if gm else [])
        export["people"] = rows_out
        export["groups"] = gm
        export["chat"] = [[cell(g["name"]), tm, cell(tx)] for _, g in sorted(chats.items(), key=lambda kv: kv[1]["sort"])
                          for tm, tx in g["msgs"]]
        export["events"] = [[fmt_s(t), cell(n), cell(leave_label(n, t) if k == "leave" else move_label.get((n, t), EV_TXT[k][1]))]
                            for t, k, n in events]
        if final:
            export["summary_html"] = (
                f"<h1>{esc(seminar)} — Seminar report {since.astimezone(tz):%Y-%m-%d}</h1>"
                + "".join(f"<p><b>{esc(a)}</b>: {esc(b)} — {esc(c)}</p>" for a, b, c in kpi_rows)
                + "".join(f"<p>{esc(f['title'])}: {len(f['rows'])}</p>" for f in numbers["follow"]))
        else:
            export["summary_html"] = (f"<h1>Seminar report — {since.astimezone(tz):%Y-%m-%d}</h1>"
                                      f"<div style='display:grid;gap:8px'>{kpis}</div>{insights}")
    xlsx_bytes = make_workbook(dict(
        date=date_txt, since=since, since_txt=since_txt, last_read=lr, gen=gen, t0=t0, t1=t1, final=final,
        follow=fm["numbers"]["follow"] if final else None,
        jl=jl, ist_fmt=fmt_t, tz=tz,
        seminar=seminar, kinds=kinds,
        kpis=kpi_rows, insights=ins_txt, order=order, groups=gm, persons=persons, notes=fm["notes"], total_speak=total_speak, chats=chats,
        stat_keys=stat_keys, events=events, room_spans=room_spans,
        rooms_last=rooms_reads[-1] if rooms_reads else None,
        leave_label=leave_label, ev_text=lambda k, n, t: move_label.get((n, t), EV_TXT[k][1]), room_label=room_label, chat_key=chat_key))
    xlsx_b64 = base64.b64encode(xlsx_bytes).decode("ascii")
    if export is not None:
        export["xlsx"] = xlsx_bytes
        export["xlsx_b64_len"] = len(xlsx_b64)
    fm["xlsx_b64"] = xlsx_b64
    if export is not None and final:
        export["email_html"] = final_page(dict(fm, email_safe=True))
    return final_page(fm, live=not final)


def stop_requested(path) -> bool:
    """True when the STOP file exists (created by tools/stop_session.ps1 or by hand)."""
    return Path(path).exists()


def write_csv(path: Path, header, rows) -> None:
    with path.open("w", encoding="utf-8-sig", errors="replace", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def write_live(folder: Path, export: dict, tz: timezone) -> None:
    """Write <folder>/live.json from a build() export. A failure (a reader may hold the file) only warns."""
    live = {"updated": datetime.now(tz).isoformat(timespec="seconds"), "here_now": export["here_now"],
            "zoom_people": export["zoom_people"], "listed": export["listed"], "built": export["built"],
            "not_recorded": export["not_recorded"]}
    try:
        store.write_json(folder / "live.json", live)
    except OSError as e:
        print(f"live.json not written: {e}", file=sys.stderr)


def _now() -> datetime:
    return datetime.now(IST)


def download_stamp(now: datetime, session_day) -> str:
    """Download-button file stamp: the seminar's date (+ HHMM of the data when built that day)."""
    return f"{now:%Y-%m-%d-%H%M}" if session_day == now.date() else f"{session_day:%Y-%m-%d}"


def dated_report_name(now: datetime, session_day=None) -> str:
    """report-<session date>-<HHMM generated>.html; a report rebuilt on a later day is named ...-final.html."""
    if session_day is None or session_day == now.date():
        return f"report-{now:%Y-%m-%d-%H%M}.html"
    return f"report-{session_day:%Y-%m-%d}-final.html"


def should_send(email_flag: bool, no_email: bool, config: str) -> bool:
    """--no-email always wins; --email forces; otherwise send only if config.toml exists with email.auto true."""
    if no_email:
        return False
    if email_flag:
        return True
    if not Path(config).exists():
        return False
    from zt.config import ConfigError, load_config
    try:
        return bool(load_config(config).email.auto)
    except ConfigError:
        return False


def _email_cfg(config: str, to: str | None):
    import dataclasses
    from zt.config import load_config
    ecfg = load_config(config).email
    if to:
        recipients = tuple(x.strip() for x in to.split(",") if x.strip())
        if recipients:
            ecfg = dataclasses.replace(ecfg, to=recipients)
    return ecfg


def run_test_email(config: str, to: str | None) -> int:
    from zt.config import ConfigError
    from zt.emailer import EmailError, send_report
    try:
        ecfg = _email_cfg(config, to)
        send_report(ecfg, f"{ecfg.subject_prefix} Test email",
                    "<p>Zoom tracker test email — setup works</p>", [])
    except (ConfigError, EmailError) as e:
        print(f"test email not sent: {e}")
        return 1
    print("test email sent to " + ", ".join(ecfg.to))
    return 0


def saved_choices(data: Path, seminar: str) -> dict:
    """What was decided on the web page. A damaged file is said and left alone; one that can't be read raises."""
    try:
        return attendance.read_choices(data, seminar)
    except attendance.Damaged as e:
        print(f"saved choices not used, {e} is damaged", file=sys.stderr)
        return attendance.no_choices()


def run_final(raw_dir: Path, since: datetime, out_dir: Path, email: bool, config: str,
              to: str | None = None, no_email: bool = False, roster=None, *, seminar: str, tz: timezone = IST) -> int:
    export: dict = {}
    unread = False
    try:
        choices = saved_choices(raw_dir.parent.parent, seminar)
    except OSError as e:  # a report without them beats no report; the page then offers Rebuild
        print(f"warning: the saved choices can't be read ({e}); built without them and not emailed by itself",
              file=sys.stderr)
        choices, unread = attendance.no_choices(), True
    page = build(raw_dir, since, final=True, export=export, roster=roster, seminar=seminar, tz=tz, choices=choices)
    out_dir.mkdir(parents=True, exist_ok=True)
    now = _now().astimezone(tz)
    report = out_dir / "report.html"
    report.write_text(page, encoding="utf-8", errors="replace")
    dated = out_dir / dated_report_name(now, since.astimezone(tz).date())
    dated.write_text(page, encoding="utf-8", errors="replace")
    dated.with_suffix(".xlsx").write_bytes(export["xlsx"])
    email_copy = dated.with_name(dated.stem + "-email.html")  # Gmail-safe: no embedded workbook or download script
    email_copy.write_text(export["email_html"], encoding="utf-8", errors="replace")
    write_csv(out_dir / "people.csv", export["people_header"], export["people"])
    write_csv(out_dir / "chat.csv", ["name", "time", "message"], export["chat"])
    write_csv(out_dir / "events.csv", ["time", "name", "event"], export["events"])
    write_live(out_dir, export, tz)
    print(report)
    if not should_send(email, no_email, config) or (unread and not email):
        return 0
    from zt.config import ConfigError
    from zt.emailer import EmailError, send_report
    xlsx = dated.with_suffix(".xlsx")
    body = export["summary_html"] + (f"<p>Full report attached: {html.escape(email_copy.name)}"
                                     f" (open in a browser) and {html.escape(xlsx.name)}</p>")
    try:
        ecfg = _email_cfg(config, to)
        send_report(ecfg, f"{ecfg.subject_prefix} Seminar report {now:%Y-%m-%d %H:%M}", body, [email_copy, xlsx])
    except (ConfigError, EmailError) as e:
        print(f"email not sent: {e}")
        return 1
    print("email sent to " + ", ".join(ecfg.to))
    return 0


def _run(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None,
                    help="HH:MM or ISO with offset (default: the session's start; 19:40 for an old date folder)")
    ap.add_argument("--date", default=datetime.now(IST).strftime("%Y-%m-%d"),
                    help="an old date folder, else the only session of that date")
    ap.add_argument("--session", default=None, help="session id (a folder name in <raw>)")
    ap.add_argument("--raw", default="data/raw")
    ap.add_argument("--loop", type=float, default=0, help="regenerate every N seconds (0 = once)")
    ap.add_argument("--until", default="22:10", help="end of --loop: HH:MM (next one after --since) or ISO")
    ap.add_argument("--stop-file", default="data/STOP", help="exit cleanly when this file exists")
    ap.add_argument("--final", action="store_true", help="write report.html + CSVs to <raw>/../reports/<folder>")
    ap.add_argument("--out", default=None, help="--final output dir (default: <raw>/../reports/<folder>)")
    ap.add_argument("--email", action="store_true", help="with --final: email the report (even if email.auto is off)")
    ap.add_argument("--no-email", action="store_true", help="with --final: never email")
    ap.add_argument("--to", default=None, help="comma-separated recipients (overrides config email.to)")
    ap.add_argument("--test-email", action="store_true", help="send a test message and exit")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--seminar", help="seminar name (default: the session's)")
    ap.add_argument("--roster", default=None,
                    help="roster CSV (relative paths are from the repo root); default <raw>/../rosters/<seminar>.csv")
    args = ap.parse_args(argv)
    if args.test_email:
        return run_test_email(args.config, args.to)
    data = Path(args.raw).parent
    session = None
    if args.session:
        try:
            session = store.load(data, args.session)
        except ValueError:
            pass
        if session is None:
            print(f"no such session: {args.session}", file=sys.stderr)
            return 2
    elif not (Path(args.raw) / args.date).is_dir():  # not an old date folder
        same_day = [s.id for s in store.list_sessions(data) if s.id.startswith(f"{args.date}-")]
        if len(same_day) > 1:
            print(f"several sessions on {args.date}; pick one with --session: {', '.join(same_day)}", file=sys.stderr)
            return 2
        if same_day:
            session = store.load(data, same_day[0])
    seminar = args.seminar or (session.seminar if session else "")
    if not seminar.strip():
        ap.error("--seminar is required")
    roster, roster_line = resolve_roster(seminar, args.roster, data=data)
    print(roster_line)
    folder = session.id if session else args.date
    raw_dir = Path(args.raw) / folder
    tz = zone(session.utc_offset_min) if session else IST
    default_since = session.started if session and not session.legacy else "19:40"
    since = parse_since(args.since or default_since, date.fromisoformat(folder[:10]), tz)
    if args.final:
        out_dir = Path(args.out) if args.out else data / "reports" / folder
        return run_final(raw_dir, since, out_dir, args.email, args.config, args.to, args.no_email, roster,
                         seminar=seminar, tz=tz)
    until = parse_until(args.until, since)
    out = raw_dir / "dashboard.html"
    while True:
        try:  # re-read the class list, so a new match shows on the next refresh
            roster, line = resolve_roster(seminar, args.roster, data=data)
            if line != roster_line:
                roster_line = line
                print(line)
        except Exception:  # half-saved or locked: keep the last good one
            traceback.print_exc()
        try:
            export: dict = {}
            page = build(raw_dir, since, export=export, roster=roster, seminar=seminar, tz=tz,
                         choices=saved_choices(data, seminar))
            out.write_text(page, encoding="utf-8", errors="replace")
            write_live(raw_dir, export, tz)
        except Exception:  # keep the live page alive through a bad read or a locked file
            traceback.print_exc()
            if not args.loop:
                return 1
        if not args.loop or datetime.now(IST) >= until:
            break
        if stop_requested(args.stop_file):
            print("stopped by STOP file")
            break
        time.sleep(args.loop)
    print(out)
    return 0


def main(argv=None) -> int:
    try:
        return _run(argv)
    except KeyboardInterrupt:
        print("stopped by Ctrl+C")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
