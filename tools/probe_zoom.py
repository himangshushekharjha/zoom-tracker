"""Read-only probe: does Zoom's Windows desktop app expose the Participants list
(names, mic, camera, speaking) to Windows UI Automation?

It only reads. It never clicks, types or changes anything in Zoom.

Usage (PowerShell, repo root, Zoom in a meeting, Participants popped out):
    .venv\Scripts\python tools\probe_zoom.py
Writes the full UI tree to zoom_uia_dump.txt (real names; stays local and is
gitignored) and prints a summary with names and IDs masked, safe to share.
"""
from __future__ import annotations

import argparse
import re
import time

STATE_WORDS = re.compile(r"mute|unmute|video|camera|speak|talk|audio", re.I)
KEEP_WORDS = {
    "host", "co", "me", "guest", "computer", "phone", "on", "off", "audio", "video",
    "camera", "muted", "unmuted", "speaking", "talking", "participants", "in", "the",
    "meeting", "waiting", "room",
}
VERDICT_TEXT = {
    "GOOD": "rows include names and mic/camera state as text; the sampler will be simple.",
    "PARTIAL": "names are readable but states sit in child elements; workable.",
    "NO": "names/states are not exposed as text; switch to screenshots and OCR (needs its own plan).",
}


def mask(text: str) -> str:
    out = []
    for tok in re.split(r"(\W+)", text):
        if not tok or not tok[0].isalnum():
            out.append(tok)
        elif tok.isdigit():
            out.append("#" * len(tok))
        elif tok.lower() in KEEP_WORDS or STATE_WORDS.search(tok):
            out.append(tok)
        else:
            out.append(tok[0] + "*" * (len(tok) - 1))
    return "".join(out)


def verdict(items: list[tuple[str, list[str]]]) -> str:
    """items: (accessible name, [child names]) for every ListItem found."""
    named = [(name, kids) for name, kids in items if name.strip()]
    if not named:
        return "NO"
    half = len(named) / 2
    if sum(bool(STATE_WORDS.search(name)) for name, _ in named) >= half:
        return "GOOD"
    if sum(any(STATE_WORDS.search(k) for k in kids) for _, kids in named) >= half:
        return "PARTIAL"
    return "NO"


def expected_count(titles: list[str]) -> int | None:
    for title in titles:
        m = re.search(r"\((\d+)\)", title)
        if m and "participant" in title.lower():
            return int(m.group(1))
    return None


def _list_items(auto, list_control):
    return [
        (ctrl.Name or "", [c.Name or "" for c in ctrl.GetChildren()])
        for ctrl, _ in auto.WalkControl(list_control, maxDepth=3)
        if ctrl.ControlTypeName == "ListItemControl"
    ]


def _time_list_read(auto, windows) -> float | None:
    for win in windows:
        if "participant" not in (win.Name or "").lower():
            continue
        lst = win.ListControl(searchDepth=12)
        if lst.Exists(maxSearchSeconds=1):
            t0 = time.perf_counter()
            _list_items(auto, lst)
            return time.perf_counter() - t0
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Zoom UI Automation probe")
    parser.add_argument("--out", default="zoom_uia_dump.txt")
    parser.add_argument("--max-depth", type=int, default=25)
    args = parser.parse_args(argv)

    import psutil
    import uiautomation as auto

    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("zoom")}
    if not pids:
        print("Zoom is not running. Join a meeting first.")
        return 2
    windows = [w for w in auto.GetRootControl().GetChildren() if w.ProcessId in pids]
    titles = [w.Name or "" for w in windows]

    items: list[tuple[str, list[str]]] = []
    room_nodes: list[tuple[int, str, str]] = []  # (depth, control type, name) in a Breakout Rooms window
    lists = 0
    t0 = time.perf_counter()
    with open(args.out, "w", encoding="utf-8") as dump:
        for win in windows:
            is_rooms = "breakout" in (win.Name or "").lower()
            for ctrl, depth in auto.WalkControl(win, includeTop=True, maxDepth=args.max_depth):
                kind = ctrl.ControlTypeName
                dump.write(f"{'  ' * depth}{kind} name={ctrl.Name!r} class={ctrl.ClassName!r} aid={ctrl.AutomationId!r}\n")
                if is_rooms and kind in ("TreeItemControl", "ListItemControl", "TextControl") and ctrl.Name:
                    room_nodes.append((depth, kind, ctrl.Name))
                elif kind == "ListControl":
                    lists += 1
                elif kind == "ListItemControl":
                    items.append((ctrl.Name or "", [c.Name or "" for c in ctrl.GetChildren()]))
    walk_s = time.perf_counter() - t0
    list_s = _time_list_read(auto, windows)

    expected = expected_count(titles)
    v = verdict(items)
    speaking_seen = any(re.search(r"speak|talk", " ".join([n, *k]), re.I) for n, k in items)
    print(f"Zoom windows: {len(windows)} -> {[mask(t) for t in titles]}")
    print(f"List controls: {lists}   List items: {len(items)}   Participants in title: {expected}")
    if expected is None:
        print("Only visible rows exposed? unknown (no 'Participants (N)' title found)")
    else:
        print(f"Only visible rows exposed? {'yes - the sampler must scroll' if len(items) < expected else 'no'}")
    print(f"Full tree walk: {walk_s:.2f} s   List-only read: {'n/a' if list_s is None else f'{list_s:.2f} s'}")
    print(f"Speaking state seen in any row: {'yes' if speaking_seen else 'no'}")
    print("Sample rows (masked):")
    for name, kids in items[:8]:
        print(f"  {mask(name)!r}  children={[mask(k) for k in kids]}")
    print(f"VERDICT: {v} - {VERDICT_TEXT[v]}")
    if any("breakout" in t.lower() for t in titles):
        print(f"Breakout Rooms window: {len(room_nodes)} named rows/texts. First 20 (depth, type, masked name):")
        for depth, kind, name in room_nodes[:20]:
            print(f"  {depth:2d} {kind:16s} {mask(name)!r}")
    else:
        print("Breakout Rooms window: not open (open it and re-run to check room membership).")
    print(f"Full tree saved to {args.out} (contains real names; do not share it unblurred).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
