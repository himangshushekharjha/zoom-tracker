"""Emergency raw recorder (read-only) for a live session, before the full zt pipeline exists.

Every --interval seconds it appends one JSON line to panel.jsonl (in --session-dir, else data/raw/<IST date>) with the
accessible text of every Participants-list row; while a Zoom window titled "*Breakout*" is open
it appends one line every --rooms-interval seconds to rooms.jsonl with that window's named rows.
It only scrolls the participant list if Zoom exposes fewer rows than "Participants (N)", and puts
the scroll position back afterwards. It never clicks or types.

Usage (repo root):  .venv\\Scripts\\python tools\\record_raw.py --until 22:05
Stop early with Ctrl+C. Test one read with --once.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import re
import sys
import threading
import time
from collections import Counter
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import uiautomation as auto

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rawnames import CHAT_LIST_RE, far_fewer, has_av, in_meeting, meeting_rows, parse_rooms, person, waiting  # noqa: E402
from timeutil import recorder_until  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30), "IST")
HEADER_RE = r"^Participants\s*\(\d+\)"
MEETING_TITLES = ("Zoom Meeting", "Zoom Webinar")
HOME_TITLES = {"Zoom", "Zoom Workplace"}


def stop_requested(path) -> bool:
    """True when the STOP file exists (created by tools/stop_session.ps1 or by hand)."""
    return Path(path).exists()


def zoom_windows():
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("zoom")}
    return [w for w in auto.GetRootControl().GetChildren() if w.ProcessId in pids]


def window_problem(windows) -> str | None:
    """Why the list can't be read, from the window titles alone: "minimised", "ended" (no sign of a meeting), or
    None if neither is sure. Looks only; touches nothing."""
    titles = [w.Name or "" for w in windows]
    inside = [w for w, t in zip(windows, titles)
              if any(m in t for m in MEETING_TITLES) or t.startswith("Participants")]
    if any(auto.IsIconic(w.NativeWindowHandle) for w in inside):
        return "minimised"
    return "ended" if all(not t or t in HOME_TITLES for t in titles) else None


def list_items(lst):
    return [c.Name or "" for c in lst.GetChildren() if c.ControlTypeName == "ListItemControl"]


_known_lists: set = set()  # lists this run has read as the Participants list


def _list_id(lst):
    try:
        return tuple(lst.GetRuntimeId())
    except Exception:
        return None


def _first_list(win):
    """The window's first list that isn't Chat, or None. A chat row can read like a person's ("..., audio is
    breaking, ..."), so the chat is told by its name: it is never read, remembered or scrolled as Participants."""
    for index in range(1, 6):
        lst = win.ListControl(searchDepth=20, **({"foundIndex": index} if index > 1 else {}))
        if not lst.Exists(maxSearchSeconds=0):
            return None
        if not re.match(CHAT_LIST_RE, getattr(lst, "Name", None) or ""):
            return lst
    return None


def read_panel(windows, scroll: bool = True) -> dict:
    """The Participants list. scroll=False reads only the rows Zoom exposes and leaves the list where it is."""
    for win in windows:
        if "breakout" in (win.Name or "").lower():
            continue
        lst = _first_list(win)
        if not lst:
            continue
        items = list_items(lst)
        list_id, unsure = _list_id(lst), False
        if items and not any("audio" in i.lower() or "video" in i.lower() or not in_meeting(i) for i in items):
            # Some other list, unless it is the Participants list left scrolled among bare invitee names: its own
            # window says so, or it was read before. A header alone doesn't: docked, the first list can be Chat
            unsure = re.match(r"\s*Participants\s*\(\d+\)", win.Name or "") or list_id in _known_lists
            if not unsure:
                continue
        header = win.TextControl(searchDepth=20, RegexName=HEADER_RE)
        header_text = header.Name if header.Exists(maxSearchSeconds=0) else ""
        # Docked panel: count is in a "Participants (N)" text; popped out: in the window title.
        m = re.search(r"Participants\s*\((\d+)\)", header_text) or re.search(r"Participants\s*\((\d+)\)", win.Name or "")
        total = int(m.group(1)) if m else None
        joined = meeting_rows(items)[1]
        expected = total if joined is None else joined  # "Participants (N)" may count the waiting room too
        scrolled, attempts = False, 1
        # a screen with no audio or video at all may be invitees, their heading scrolled out of sight
        if scroll and expected and (len(set(meeting_rows(items)[0])) < expected or not any(map(has_av, items))):
            best = None
            for attempts in range(1, MAX_ATTEMPTS + 1):
                got, scrolled = wheel_collect(win, lst, items, expected)
                if best is None or len(meeting_rows(got)[0]) > len(meeting_rows(best)[0]):
                    best = got
                joined = meeting_rows(best)[1]  # now that the heading has been seen
                expected = total if joined is None else joined
                found = len(meeting_rows(best)[0])  # try again while anyone seems missed
                if not expected or found >= expected - 3 or (expected >= 10 and found <= 3):
                    break
            items = best
        if any(map(has_av, items)):
            if list_id:
                _known_lists.add(list_id)
        elif unsure and scroll:
            continue  # it could not be scrolled up to the meeting: those names must not count as people
        _, joined, collapsed = meeting_rows(items)
        expected = total if joined is None else joined
        state = classify_panel(expected, len(meeting_rows(items)[0]), len({_person(i) for i in items}))
        if collapsed:
            state = "panel_collapsed"
        return {"status": "panel_collapsed" if state == "panel_collapsed" else "ok", "partial": state == "partial",
                "window": win.Name, "header": header_text, "expected": expected,
                "scrolled": scrolled, "attempts": attempts, "items": items}
    return {"status": "no_list", "items": []}


WM_MOUSEWHEEL = 0x020A


def post_wheel(win, lst, notches: int) -> None:
    """Scroll the list by posting a wheel message to the Zoom window (no cursor movement).
    Positive notches scroll down, negative scroll up."""
    r = lst.BoundingRectangle
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    # Zoom scrolls a fixed ~1 row per message whatever the delta, so send one message per notch.
    delta = (-120 if notches > 0 else 120) & 0xFFFF
    for _ in range(abs(notches)):
        ctypes.windll.user32.PostMessageW(win.NativeWindowHandle, WM_MOUSEWHEEL, delta << 16,
                                          ((y & 0xFFFF) << 16) | (x & 0xFFFF))


def _person(item: str) -> str:
    """Comma-aware display name of a list row (shared with the dashboard), so "Raghavan, Sarala" and
    "Raghavan, Ravi" stay two people."""
    return person(item)


def _unique(items) -> set:
    """The people in the meeting among these rows."""
    return {_person(i) for i in meeting_rows(items)[0]}


def _row_key(item: str):
    """For keeping each row once: someone waiting or invited and someone in the meeting are never the same row."""
    return in_meeting(item), has_av(item), _person(item)


MAX_ATTEMPTS = 3  # first pass + 2 immediate retries


def classify_panel(expected, rows: int, visible: int) -> str:
    """'panel_collapsed' (list filtered/collapsed), 'partial' (far fewer rows than the header count) or 'ok'.
    Rows, not names: two people or devices with one name are two rows."""
    if expected and expected >= 10 and visible <= 3:
        return "panel_collapsed"
    if expected and far_fewer(rows, expected):
        return "partial"
    return "ok"


def wait_rows_change(lst, before, timeout=0.5, poll=0.05) -> list:
    """Poll the visible rows until they differ from `before` or `timeout` elapses."""
    deadline = time.monotonic() + timeout
    while True:
        page = list_items(lst)
        if page != before or time.monotonic() >= deadline:
            return page
        time.sleep(poll)


def wheel_collect(win, lst, first_page, expected):
    """Scroll from the top to the bottom in steps, then return to the top. Each name is kept as often as it was
    seen in one screenful, so two people with one name stay two and the overlap between screens isn't counted."""
    out, kept = [], Counter()
    step = max(1, len(first_page) // 2)

    def to_top():
        def deeper(page):  # only waiting people or invitees in sight, their heading out of it
            return any(map(waiting, page)) or not any(map(has_av, page))

        prev, deep = None, deeper(list_items(lst))
        for _ in range(20):
            post_wheel(win, lst, -(expected + 20))
            time.sleep(0.6)
            page = list_items(lst)
            if page == prev or any(i.startswith("Waiting room (") for i in page):
                break
            # once deep in such a section, audio or video in sight may be the middle of the meeting: on to the top
            deep = deep or deeper(page)
            if not deep:
                break
            prev = page

    try:
        to_top()
        prev = None
        for _ in range(120):
            page = list_items(lst)
            fresh = [i for i in page if _row_key(i) not in kept]
            on_page = Counter()
            for item in page:
                key = _row_key(item)
                on_page[key] += 1
                if on_page[key] > kept[key]:
                    out.append(item)
                    kept[key] += 1
            joined = meeting_rows(page)[1]
            expected = expected if joined is None else joined
            if page == prev or len(meeting_rows(out)[0]) >= expected:
                break
            # adapt the step: keep some overlap between pages so nobody is skipped
            if page and not fresh and prev is not None:
                step = min(step * 2, 60)
            elif page and len(fresh) == len(page) and prev is not None:
                step = max(1, step // 2)
            prev = page
            post_wheel(win, lst, step)
            wait_rows_change(lst, page)
    finally:
        try:
            to_top()
        except Exception:
            pass
    return out, True


def read_tiles(windows) -> dict:
    """Video tiles in the meeting window: 'Name, Computer audio unmuted,Video on[, Active speaker]'."""
    tiles = []
    for win in windows:
        if "breakout" in (win.Name or "").lower():
            continue
        for c, _ in auto.WalkControl(win, maxDepth=6):
            name = c.Name or ""
            if c.ControlTypeName == "PaneControl" and "audio" in name.lower() and "video" in name.lower():
                tiles.append(name)
    return {"status": "ok", "tiles": tiles}


def read_rooms(windows) -> dict | None:
    for win in windows:
        try:
            title = win.Name or ""
        except Exception:
            return {"status": "window_closed", "nodes": [], "rooms": []}
        if "breakout" not in title.lower():
            continue
        try:
            nodes = [[d, c.ControlTypeName, c.Name] for c, d in auto.WalkControl(win, maxDepth=12)
                     if c.Name and c.ControlTypeName in ("TreeItemControl", "ListItemControl", "TextControl",
                                                         "ButtonControl")]
            if not win.Exists(maxSearchSeconds=0):
                return {"status": "window_closed", "window": title, "nodes": [], "rooms": []}
        except Exception:
            if not win.Exists(maxSearchSeconds=0):
                return {"status": "window_closed", "window": title, "nodes": [], "rooms": []}
            raise
        return {"status": "ok", "window": title, "nodes": nodes, "rooms": parse_rooms(nodes)}
    return None


_append_lock = threading.Lock()


def append(path: Path, record: dict) -> bool:
    """Append one JSON line; an OSError (disk full, file locked) is logged, not fatal."""
    try:
        with _append_lock:
            with open(path, "a", encoding="utf-8", errors="replace") as f:  # half an emoji: "?"
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()
        return True
    except (OSError, ValueError) as e:
        print(f"{datetime.now(IST):%H:%M:%S} append to {path.name} failed: {type(e).__name__}: {e}", flush=True)
        return False


def _now_ts() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def tiles_step(out_dir: Path, verbose: bool) -> list:
    """One tiles read (appended to tiles.jsonl). Returns the Zoom windows for reuse."""
    start = time.monotonic()
    ts = _now_ts()
    try:
        windows = zoom_windows()
        tiles = read_tiles(windows)
    except Exception as e:
        windows, tiles = [], {"status": "error", "error": f"{type(e).__name__}: {e}", "tiles": []}
    tiles.update(ts=ts, read_s=round(time.monotonic() - start, 3))
    append(out_dir / "tiles.jsonl", tiles)
    if verbose:
        print(f"tiles: {len(tiles['tiles'])} (active speaker: {[t for t in tiles['tiles'] if 'Active speaker' in t]})")
    return windows


def rooms_step(windows, out_dir: Path, verbose: bool) -> None:
    try:
        rooms = read_rooms(windows)
    except Exception:
        rooms = {"status": "error", "error": traceback.format_exc()}
    if rooms:
        rooms["ts"] = _now_ts()
        append(out_dir / "rooms.jsonl", rooms)
        if verbose:
            print(f"rooms {rooms['status']} window {rooms.get('window')!r}: {len(rooms.get('nodes', []))} named nodes")


def tiles_loop(out_dir: Path, tiles_interval: float, rooms_interval: float, stop: threading.Event) -> None:
    """Thread body: tiles every tiles_interval, rooms every rooms_interval, independent of list reads."""
    with auto.UIAutomationInitializerInThread():
        next_rooms = 0.0
        while not stop.is_set():
            start = time.monotonic()
            try:
                windows = tiles_step(out_dir, False)
                if windows and time.monotonic() >= next_rooms:
                    rooms_step(windows, out_dir, False)
                    next_rooms = time.monotonic() + rooms_interval
            except Exception:  # never let the tiles thread die silently
                print(f"{datetime.now(IST):%H:%M:%S} tiles thread error:\n{traceback.format_exc()}", flush=True)
            stop.wait(max(0.0, tiles_interval - (time.monotonic() - start)))


def panel_step(out_dir: Path, verbose: bool, last_status):
    p_start = time.monotonic()
    ts = _now_ts()
    windows = []
    try:
        windows = zoom_windows()
        panel = read_panel(windows)
    except Exception as e:
        panel = {"status": "error", "error": f"{type(e).__name__}: {e}", "items": []}
    if not panel.get("items"):  # a list that was found says more than the window titles
        try:
            if why := window_problem(windows or zoom_windows()):
                panel["zoom"] = why
        except Exception:  # windows come and go: the read is kept without a reason
            pass
    panel.update(ts=ts, read_s=round(time.monotonic() - p_start, 3))
    append(out_dir / "panel.jsonl", panel)
    if panel["status"] != last_status or verbose:
        print(f"{datetime.now(IST):%H:%M:%S} panel {panel['status']}: {len(panel['items'])} rows "
              f"of {panel.get('expected')} (read {panel['read_s']}s, attempts {panel.get('attempts', 1)}) "
              f"{panel.get('error', '')}")
    return panel["status"]


def _run() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--until", default="22:05", help="HH:MM IST (if already past: stop at once, or tomorrow with --session-dir), or ISO with offset")
    ap.add_argument("--interval", type=float, default=10.0)
    ap.add_argument("--rooms-interval", type=float, default=30.0)
    ap.add_argument("--tiles-interval", type=float, default=3.0)
    ap.add_argument("--out", default="data/raw")
    ap.add_argument("--session-dir", default=None, help="record into this folder (default: <out>/<today>)")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--stop-file", default="data/STOP", help="exit cleanly when this file exists")
    args = ap.parse_args()

    now = datetime.now(IST)
    end = recorder_until(args.until, now, tomorrow=bool(args.session_dir)).astimezone(IST)
    out_dir = Path(args.session_dir) if args.session_dir else Path(args.out) / now.strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"recording to {out_dir} until {end:%H:%M} IST (Ctrl+C to stop)")

    if args.once:
        windows = tiles_step(out_dir, True)
        panel_step(out_dir, True, None)
        if windows:
            rooms_step(windows, out_dir, True)
        print("done")
        return 0

    stop = threading.Event()
    thread = threading.Thread(target=tiles_loop, args=(out_dir, args.tiles_interval, args.rooms_interval, stop),
                              daemon=True, name="tiles")
    thread.start()
    last_status = None
    try:
        while True:
            start = time.monotonic()
            if not thread.is_alive():  # tiles_loop has a catch-all, so this is a last resort
                print(f"{datetime.now(IST):%H:%M:%S} tiles thread died; restarting", flush=True)
                thread = threading.Thread(target=tiles_loop, args=(out_dir, args.tiles_interval, args.rooms_interval, stop),
                                          daemon=True, name="tiles")
                thread.start()
            last_status = panel_step(out_dir, False, last_status)
            if datetime.now(IST) >= end:
                break
            if stop_requested(args.stop_file):
                print("stopped by STOP file")
                break
            time.sleep(max(0.0, args.interval - (time.monotonic() - start)))
    finally:
        stop.set()
        thread.join(timeout=10)
    print("done")
    return 0


def main() -> int:
    try:
        return _run()
    except KeyboardInterrupt:
        print("stopped by Ctrl+C")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
