"""Is Zoom ready to be recorded? Read-only: says what to fix, never touches Zoom."""
from __future__ import annotations

import contextlib
import sys
import threading
from pathlib import Path

import psutil
import uiautomation as auto

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record_raw import read_panel, zoom_windows  # noqa: E402

MESSAGES = {
    "no_zoom": "Open the Zoom app and join your meeting.",
    "no_meeting": "Zoom is open, but you're not in a meeting yet.",
    "minimised": "Zoom is minimised. Bring its window back; it can sit behind other windows.",
    "panel_closed": "In Zoom, click Participants so the list is showing.",
    "language": "Zoom is open, but its text can't be read. Zoom's language must be English.",
    "ready": "Zoom is ready.",
}
MEETING_TITLES = ("Zoom Meeting", "Zoom Webinar")
HOME_TITLES = {"Zoom", "Zoom Workplace"}


def _is_meeting(title: str) -> bool:
    return any(t in title for t in MEETING_TITLES)


def classify(running: bool, titles: list[str], minimised: bool, panel: dict | None) -> str:
    """The MESSAGES key for what was seen; the first matching rule wins."""
    if not running:
        return "no_zoom"
    if minimised:
        return "minimised"
    if panel and panel.get("status") == "ok":
        return "ready"
    if any(_is_meeting(t) for t in titles):
        return "panel_closed"
    if all(t in HOME_TITLES for t in titles if t):
        return "no_meeting"
    return "language"


def read_zoom() -> tuple[bool, list[str], bool, dict | None]:
    """One look at Zoom, as the arguments of classify."""
    # The process list, not the windows: Zoom in the tray is running but has no window.
    if not any((p.info["name"] or "").lower().startswith("zoom") for p in psutil.process_iter(["name"])):
        return False, [], False, None
    windows = zoom_windows()
    titles = [w.Name or "" for w in windows]
    minimised = any(_is_meeting(t) and auto.IsIconic(w.NativeWindowHandle) for w, t in zip(windows, titles))
    panel = None if minimised else read_panel(windows, scroll=False)
    if panel and panel["status"] == "ok" and not panel["items"]:
        panel = None  # some empty list: the participant list always has at least you
    return True, titles, minimised, panel


class Checker:
    """Looks at Zoom on a background thread; latest() is the last answer and never waits."""

    def __init__(self, read=read_zoom, interval: float = 4.0):
        self._read, self._interval = read, interval
        self._state = "no_zoom"
        self._reading = threading.Lock()
        self._paused = threading.Event()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive() and not self._stop.is_set():
            return
        self._stop = threading.Event()  # a new one, so a thread still stuck in a read stays stopped
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True, name="zoom-check")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=2)

    def pause(self, on: bool) -> None:
        """Pausing also waits (up to 10 s) for a read in progress, so none overlaps the recorders."""
        if not on:
            self._paused.clear()
            self._wake.set()
            return
        self._paused.set()
        if self._reading.acquire(timeout=10):
            self._reading.release()

    def latest(self) -> dict:
        state = self._state
        return {"state": state, "message": MESSAGES[state]}

    def _run(self, stop: threading.Event) -> None:
        # COM is only needed by the real reader.
        com = auto.UIAutomationInitializerInThread() if self._read is read_zoom else contextlib.nullcontext()
        with com:
            while True:
                self._wake.clear()  # before the check, so a stop() from here on still cuts the wait short
                if stop.is_set():
                    break
                with self._reading:
                    if not self._paused.is_set():
                        try:
                            self._state = classify(*self._read())
                        except Exception:  # Zoom windows come and go mid-read: keep the last answer
                            pass
                self._wake.wait(self._interval)
