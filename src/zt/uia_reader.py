"""Windows UI Automation reader for Zoom's popped-out Participants window.

Read-only: it finds the window, reads list rows, and scrolls the list to reach
rows that a virtualized list does not expose. It never clicks or types.
"""
from __future__ import annotations

import ctypes
import re
import time

import psutil
import uiautomation as auto

from .row_parser import RowPatterns, collect_pages
from .rooms_parser import RoomPatterns, collect_room_pages
from .sampler import WindowNotFound


def _is_zoom(pid: int) -> bool:
    try:
        return psutil.Process(pid).name().lower().startswith("zoom")
    except (psutil.Error, ValueError):
        return False


HEADER_RE = r"^Participants\s*\(\d+\)"
COUNT_RE = re.compile(r"Participants\s*\((\d+)\)")
WM_MOUSEWHEEL = 0x020A
TOP_SETTLE_S = 0.6
SETTLE_TIMEOUT_S = 0.5
SETTLE_POLL_S = 0.05


def _post_message(hwnd, msg, wparam, lparam) -> None:
    ctypes.windll.user32.PostMessageW(hwnd, msg, wparam, lparam)


def _person(item_name: str) -> str:
    return item_name.split(",", 1)[0]


class UiaReader:
    """Finds the participant list in any Zoom window (docked in "Zoom Meeting" or popped out),
    except Breakout Rooms windows. Scrolls only when Zoom exposes fewer rows than the
    "Participants (N)" header says, and restores the scroll position afterwards."""

    def __init__(self, title_contains: str = "", patterns: RowPatterns | None = None,
                 max_pages: int = 120, scroll_pause_s: float = 0.15) -> None:
        self.title_contains = title_contains
        self.patterns = patterns or RowPatterns.from_config(None)
        self.max_pages = max_pages
        self.scroll_pause_s = scroll_pause_s
        self.expected: int | None = None  # N from the "Participants (N)" header at the last read

    @classmethod
    def from_config(cls, table: dict) -> "UiaReader":
        return cls(
            title_contains=str(table.get("window_title_contains", "")),
            patterns=RowPatterns.from_config(table.get("patterns")),
            max_pages=int(table.get("max_pages", 120)),
            scroll_pause_s=float(table.get("scroll_pause_s", 0.15)),
        )

    def read(self):
        win, lst = self._find_list()
        first = self._items(lst)
        header = win.TextControl(searchDepth=20, RegexName=HEADER_RE)
        header_text = header.Name if header.Exists(maxSearchSeconds=0) else ""
        # Docked panel: the count is in a "Participants (N)" text; popped out: in the window title.
        m = COUNT_RE.search(header_text) or COUNT_RE.search(win.Name or "")
        expected = int(m.group(1)) if m else None
        self.expected = expected
        if expected is None or len({name for name, _ in first}) >= expected:
            return collect_pages([first], self.patterns)
        return collect_pages(self._pages(win, lst, first, expected), self.patterns)

    def _find_list(self):
        wanted = self.title_contains.lower()
        for win in auto.GetRootControl().GetChildren():
            title = (win.Name or "").lower()
            if "breakout" in title or wanted not in title or not _is_zoom(win.ProcessId):
                continue
            lst = win.ListControl(searchDepth=20)
            if not lst.Exists(maxSearchSeconds=0):
                continue
            names = [name for name, _ in self._items(lst)]
            if any("audio" in n.lower() or "video" in n.lower() for n in names):
                return win, lst
        raise WindowNotFound("no Zoom participant list found; open the Participants panel in the meeting")

    @staticmethod
    def _items(lst):
        return [
            (ctrl.Name or "", [c.Name or "" for c in ctrl.GetChildren()])
            for ctrl in lst.GetChildren()
            if ctrl.ControlTypeName == "ListItemControl"
        ]

    def _pages(self, win, lst, first, expected):
        """Scroll from the top to the bottom by posting wheel messages (Zoom's list has no
        ScrollPattern), yielding each visible page; then return to the top."""
        seen: set[str] = set()
        step = max(1, len(first) // 2)
        try:
            self._wheel(win, lst, -(expected + 20))  # to the top
            time.sleep(TOP_SETTLE_S)
            prev = None
            for _ in range(max(self.max_pages, 1)):
                page = self._items(lst)
                yield page
                fresh = [n for n, _ in page if _person(n) not in seen]
                seen |= {_person(n) for n, _ in page}
                if page == prev or len(seen) >= expected:
                    break
                # adapt the step: keep some overlap between pages so nobody is skipped
                if page and prev is not None and not fresh:
                    step = min(step * 2, 60)
                elif page and prev is not None and len(fresh) == len(page):
                    step = max(1, step // 2)
                prev = page
                self._wheel(win, lst, step)
                self._wait_change(lst, page)
        finally:
            try:
                self._wheel(win, lst, -(expected + 20))  # put the user's view back at the top
            except Exception:
                pass

    @staticmethod
    def _wheel(win, lst, notches: int) -> None:
        """Post WM_MOUSEWHEEL to the Zoom window (no cursor movement, no focus). Positive
        notches scroll down. Zoom moves ~1 row per message whatever the delta, so one
        message per notch."""
        r = lst.BoundingRectangle
        x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        delta = (-120 if notches > 0 else 120) & 0xFFFF
        for _ in range(abs(notches)):
            _post_message(win.NativeWindowHandle, WM_MOUSEWHEEL, delta << 16,
                          ((y & 0xFFFF) << 16) | (x & 0xFFFF))

    def _wait_change(self, lst, before):
        """Poll the visible rows until they differ from `before` or the settle timeout elapses."""
        deadline = time.monotonic() + SETTLE_TIMEOUT_S
        while True:
            page = self._items(lst)
            if page != before or time.monotonic() >= deadline:
                return page
            time.sleep(SETTLE_POLL_S)


class UiaRoomsReader:
    """Reads the Breakout Rooms window (opened by hand; rooms expanded by hand if needed)."""

    ROW_TYPES = ("TreeItemControl", "ListItemControl")

    def __init__(self, title_contains: str = "Breakout Rooms", patterns: RoomPatterns | None = None,
                 max_pages: int = 20, scroll_pause_s: float = 0.15, max_depth: int = 12) -> None:
        self.title_contains = title_contains
        self.patterns = patterns or RoomPatterns.from_config(None)
        self.max_pages = max_pages
        self.scroll_pause_s = scroll_pause_s
        self.max_depth = max_depth

    @classmethod
    def from_config(cls, table: dict) -> "UiaRoomsReader":
        return cls(
            title_contains=str(table.get("window_title_contains", "Breakout Rooms")),
            patterns=RoomPatterns.from_config(table),
            max_pages=int(table.get("max_pages", 20)),
            scroll_pause_s=float(table.get("scroll_pause_s", 0.15)),
            max_depth=int(table.get("max_depth", 12)),
        )

    def read(self):
        win = self._find_window()
        return collect_room_pages(self._pages(win), self.patterns)

    def _find_window(self):
        wanted = self.title_contains.lower()
        for win in auto.GetRootControl().GetChildren():
            if wanted in (win.Name or "").lower() and _is_zoom(win.ProcessId):
                return win
        raise WindowNotFound(f"no Zoom window titled '*{self.title_contains}*'; open Breakout Rooms in the meeting")

    def _texts(self, win) -> list[str]:
        return [ctrl.Name for ctrl, _ in auto.WalkControl(win, maxDepth=self.max_depth)
                if ctrl.ControlTypeName in self.ROW_TYPES and ctrl.Name]

    def _pages(self, win):
        scroll = None
        for find in (win.TreeControl, win.ListControl):
            container = find(searchDepth=8)
            if container.Exists(maxSearchSeconds=0.5):
                scroll = container.GetPattern(auto.PatternId.ScrollPattern)
                break
        can_scroll = bool(scroll) and bool(scroll.VerticallyScrollable)
        if can_scroll:
            scroll.SetScrollPercent(-1, 0)
            time.sleep(self.scroll_pause_s)
        for _ in range(self.max_pages):
            yield self._texts(win)
            if not can_scroll or scroll.VerticalScrollPercent >= 99.5:
                return
            scroll.Scroll(auto.ScrollAmount.NoAmount, auto.ScrollAmount.LargeIncrement)
            time.sleep(self.scroll_pause_s)
