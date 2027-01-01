"""Read-only recorder for Zoom's in-meeting chat (sender, time, text) via UI Automation.

Appends each new message once to chat.jsonl in --session-dir (else data/raw/<IST date>):
  {"ts": "<UTC when first captured>", "sender": ..., "time": "HH:MM", "text": ...}
(+ "time_inferred": true when the row had no time and the previous message's time was carried over.)
Messages scroll out of view between reads, so every read is a full pass: scroll to the top (posted
wheel messages, no cursor move), walk down collecting every message, return to the bottom. One pass
at start, one every --interval (default 20 min), and one final pass when stopping (until time, STOP
file or Ctrl+C). It never clicks, types or sends anything. Between passes it only looks whether Chat is
open, says so in chat_state.json, and does a pass when it has been opened.

Usage (repo root):  .venv\\Scripts\\python tools\\record_chat.py --until 22:05 [--interval 1200]
"""
from __future__ import annotations

import argparse
import ctypes
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import uiautomation as auto

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_store as store  # noqa: E402
from rawnames import CHAT_LIST_RE  # noqa: E402
from timeutil import recorder_until  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30), "IST")
WM_MOUSEWHEEL = 0x020A
SETTLE_TIMEOUT_S = 0.8   # max wait for the list to re-render after a scroll
DEFAULT_INTERVAL = 1200.0  # every read is a full pass, so read rarely (20 min)
LOOK_EVERY, LOOK_AT_LEAST = 30.0, 60.0  # s between looks whether Chat is open; slower where a look is slow


def stop_requested(path) -> bool:
    """True when the STOP file exists (created by tools/stop_session.ps1 or by hand)."""
    return Path(path).exists()


def chat_list():
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower().startswith("zoom")}
    for w in auto.GetRootControl().GetChildren():
        if w.ProcessId not in pids:
            continue
        lst = w.ListControl(searchDepth=45, RegexName=CHAT_LIST_RE)
        if lst.Exists(maxSearchSeconds=0):
            return w, lst
    return None, None


def text_of(ctrl) -> str:
    try:
        vp = ctrl.GetValuePattern()
        if vp and vp.Value:
            return vp.Value
    except Exception:
        pass
    return ctrl.Name or ""


ROW_RE = re.compile(r"^(?P<sender>.+?), , (?P<text>.*?)(?:, (?P<time>\d{2}:\d{2}))?, ?$", re.S)
TIME_RE = re.compile(r"^\d{2}:\d{2}$")


def parse_row(name: str):
    """Parse a row's accessible name 'Sender, , text, HH:MM, ' (time may be missing); None if no match."""
    m = ROW_RE.match(name or "")
    if not m:
        return None
    return {"sender": m["sender"].strip(), "time": m["time"] or "",
            "text": m["text"].replace("\r\n", "\n").replace("\r", "\n").strip()}


def fill_times(msgs, last_time):
    """Carry the previous message's time into rows lacking one (flagged time_inferred).
    Returns (new msgs, last known time)."""
    out = []
    for m in msgs:
        m = dict(m)
        if m.get("time"):
            last_time = m["time"]
        else:
            m["time"] = last_time or ""
            m["time_inferred"] = True
        out.append(m)
    return out, last_time


def plan_step(now, end, stop, last_pass, interval):
    """Pure decision for one loop iteration -> actions: ['pass'], ['sleep'] or ['final_pass', 'exit']
    (until time or STOP file always ends with one last full pass)."""
    if stop or now >= end:
        return ["final_pass", "exit"]
    if last_pass is None or (now - last_pass).total_seconds() >= interval:
        return ["pass"]
    return ["sleep"]


def interrupt_actions():
    """Ctrl+C also does the final full pass before exiting."""
    return ["final_pass", "exit"]


def messages(lst):
    """Parse each row's accessible name (fast); walk the row's controls when the name doesn't match
    or lacks the time. Times still missing are filled later by fill_times()."""
    out = []
    for item in lst.GetChildren():
        if item.ControlTypeName != "ListItemControl":
            continue
        m = parse_row(item.Name or "")
        if m:
            if not m["time"]:
                for c, _ in auto.WalkControl(item, maxDepth=12):
                    if c.ControlTypeName == "TextControl" and TIME_RE.match(c.Name or ""):
                        m["time"] = c.Name
                        break
            out.append(m)
            continue
        sender, tm, text = "", "", ""
        for c, _ in auto.WalkControl(item, maxDepth=12):
            name = c.Name or ""
            if c.ControlTypeName == "ButtonControl" and name.endswith(" profile") and not sender:
                sender = name[: -len(" profile")]
            elif c.ControlTypeName == "TextControl" and TIME_RE.match(name) and not tm:
                tm = name
            elif c.ControlTypeName == "EditControl" and not text:
                text = text_of(c)
        if text:
            out.append({"sender": sender, "time": tm, "text": text.replace("\r", "\n").strip()})
    return out


def post_wheel(win, lst, notches):
    r = lst.BoundingRectangle
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    delta = (-120 if notches > 0 else 120) & 0xFFFF
    for _ in range(abs(notches)):
        ctypes.windll.user32.PostMessageW(win.NativeWindowHandle, WM_MOUSEWHEEL, delta << 16,
                                          ((y & 0xFFFF) << 16) | (x & 0xFFFF))


class Sink:
    def __init__(self, path: Path):
        self.path = path
        self.seen = set()
        if path.exists():
            for line in path.open(encoding="utf-8"):
                try:
                    self.seen.add(self.key(json.loads(line)))
                except (ValueError, KeyError):
                    pass

    @staticmethod
    def key(m):
        # an inferred time can differ between passes, so it is not part of the identity
        return (m["sender"], None if m.get("time_inferred") else m["time"], m["text"])

    def add(self, msgs) -> int:
        new = 0
        with self.path.open("a", encoding="utf-8") as f:
            for m in msgs:
                # half an emoji can't be written: "?", before the key, or a restart would add the message again
                m = {k: v.encode("utf-8", "replace").decode() if isinstance(v, str) else v for k, v in m.items()}
                key = self.key(m)
                if key in self.seen:
                    continue
                self.seen.add(key)
                m = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **m}
                f.write(json.dumps(m, ensure_ascii=False) + "\n")
                new += 1
        return new


def walk_pages(get_sig, read_page, scroll_down, add, wait, max_iter=300, stable=2) -> int:
    """Walk down a list page by page. `get_sig()` is a cheap signature of the visible rows, `wait(sig)`
    polls until it changes (or an adaptive timeout passes) and returns the new signature. Stops only
    after `stable` consecutive unchanged pages (each already waited out the settle timeout), so one
    slow re-render cannot end the walk early. Returns the sum of add() results."""
    total, prev, same = 0, None, 0
    sig = get_sig()
    for _ in range(max_iter):
        if sig == prev:
            same += 1
            if same >= stable:
                break
        else:
            same = 0
            total += add(read_page())
        prev = sig
        scroll_down()
        sig = wait(sig)
    return total


def bottom_page(page):
    """The visible (newest) page with times filled in; leading rows whose time can't be known are
    dropped (the walk down saves them with a real time)."""
    filled, _ = fill_times(page, None)
    i = 0
    while i < len(filled) and filled[i].get("time_inferred") and not filled[i]["time"]:
        i += 1
    return filled[i:]


def rows_sig(lst):
    return tuple(i.Name or "" for i in lst.GetChildren() if i.ControlTypeName == "ListItemControl")


def wait_sig_change(lst, before, timeout=SETTLE_TIMEOUT_S, poll=0.05):
    deadline = time.monotonic() + timeout
    while True:
        sig = rows_sig(lst)
        if sig != before or time.monotonic() >= deadline:
            return sig
        time.sleep(poll)


class Watch:
    """Whether Chat can be read, for the page (chat_state.json)."""

    def __init__(self, path: Path):
        self.path, self.closed_since, self.missed, self.read = path, None, 0, False

    def note(self, is_open: bool) -> bool:
        """True when Chat has just been opened after being closed, so there is a pass to do."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # one missed look is not "closed": every pass scrolls the user's chat
        opened = is_open and self.missed >= (2 if self.read else 1)
        self.missed = 0 if is_open else self.missed + 1
        self.read = self.read or is_open
        self.closed_since = None if is_open else self.closed_since or now
        try:
            store.write_json(self.path, {"closed_since": self.closed_since, "checked": now})
        except OSError:
            pass
        return opened


def full_pass(sink: Sink) -> int | None:
    """Newest page first (so a cut-off pass still has the latest messages), then scroll to the top,
    collect page by page downwards, and return to the bottom. Returns new messages saved, None if Chat is closed."""
    win, lst = chat_list()
    if not lst:
        return None
    total = sink.add(bottom_page(messages(lst)))
    state = {"last_time": None}

    def add(page):
        filled, state["last_time"] = fill_times(page, state["last_time"])
        return sink.add(filled)

    try:
        post_wheel(win, lst, -400)  # to the top
        time.sleep(1.0)
        total += walk_pages(lambda: rows_sig(lst), lambda: messages(lst), lambda: post_wheel(win, lst, 3), add,
                            lambda before: wait_sig_change(lst, before))
    finally:
        post_wheel(win, lst, 400)  # back to the newest messages
    return total


def _safe_pass(sink: Sink, label: str) -> bool | None:
    """Was Chat open? None if that isn't known."""
    t0 = time.monotonic()
    try:
        n = full_pass(sink)
        is_open, state = n is not None, "ok" if n is not None else "chat not open"
    except Exception as e:  # keep going through UIA hiccups
        n, is_open, state = 0, None, f"error {type(e).__name__}: {e}"
    print(f"{datetime.now(IST):%H:%M:%S} {label} {state}; +{n or 0} new, {len(sink.seen)} total "
          f"({time.monotonic() - t0:.0f}s)", flush=True)
    return is_open


def _run() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--until", default="22:05", help="HH:MM IST (if already past: stop at once, or tomorrow with --session-dir), or ISO with offset")
    ap.add_argument("--interval", type=float, default=DEFAULT_INTERVAL, help="seconds between full passes")
    ap.add_argument("--out", default="data/raw")
    ap.add_argument("--session-dir", default=None, help="record into this folder (default: <out>/<today>)")
    ap.add_argument("--backfill", action="store_true", help="(no-op: every pass is a full pass)")
    ap.add_argument("--stop-file", default="data/STOP", help="exit cleanly when this file exists")
    args = ap.parse_args()
    now = datetime.now(IST)
    end = recorder_until(args.until, now, tomorrow=bool(args.session_dir)).astimezone(IST)
    out_dir = Path(args.session_dir) if args.session_dir else Path(args.out) / now.strftime("%Y-%m-%d")
    out_dir.mkdir(parents=True, exist_ok=True)
    sink = Sink(out_dir / "chat.jsonl")
    print(f"chat -> {sink.path} until {end:%H:%M} IST every {args.interval:g}s; "
          f"{len(sink.seen)} already saved", flush=True)
    watch = Watch(out_dir / "chat_state.json")
    last_pass, look_at = None, time.monotonic() + LOOK_EVERY
    reason = "until time"
    try:
        while True:
            stop = stop_requested(args.stop_file)
            acts = plan_step(datetime.now(IST), end, stop, last_pass, args.interval)
            if "exit" in acts:
                if stop:
                    reason = "STOP file"
                break
            if "pass" in acts:
                is_open = _safe_pass(sink, "pass")
                last_pass = datetime.now(IST)
                if is_open is not None:
                    watch.note(is_open)
                continue
            began = time.monotonic()
            if began >= look_at:
                try:
                    opened = watch.note(chat_list()[1] is not None)
                except Exception:  # a window went while looking
                    opened = False
                took = time.monotonic() - began
                look_at = time.monotonic() + min(LOOK_AT_LEAST, max(LOOK_EVERY, 20 * took))
                if opened:
                    last_pass = None
                    continue
            time.sleep(1.0)
    except KeyboardInterrupt:
        acts, reason = interrupt_actions(), "Ctrl+C"
    print(f"stopped by {reason}" if reason != "until time" else "until time reached", flush=True)
    if "final_pass" in acts:
        try:
            _safe_pass(sink, "final pass")
        except KeyboardInterrupt:
            print("final pass interrupted")
    print("done")
    return 0


def main() -> int:
    return _run()


if __name__ == "__main__":
    raise SystemExit(main())
