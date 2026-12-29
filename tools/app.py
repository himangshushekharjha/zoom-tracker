"""What the Zoom Tracker icon runs: the local server and the browser page, one copy at a time.

Meant for pythonw, so there is no console: a failure to start is shown in a message box.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import http.client
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

MUTEX_NAME = "Local\\ZoomTracker"
IDLE_LIMIT = 600.0  # s without a request, and nothing recording, before the app closes
JOIN_FOR = 10.0     # s to wait for the running copy to answer
_ALREADY_EXISTS = 183


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes, k.CreateMutexW.restype = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR], wt.HANDLE
    k.CloseHandle.argtypes, k.CloseHandle.restype = [wt.HANDLE], wt.BOOL
    return k


def _claim(name: str):
    """A handle that holds the mutex, or None if a copy already holds it."""
    k = _kernel32()
    handle = k.CreateMutexW(None, False, name)
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    if error == _ALREADY_EXISTS:
        k.CloseHandle(handle)
        return None
    return handle


def _release(handle) -> None:
    _kernel32().CloseHandle(handle)


def _page(port: int, token: str) -> str:
    return f"http://127.0.0.1:{port}/?t={token}"


def _running_page(root: Path) -> str | None:
    """The page of the copy in app.json, if it answers as Zoom Tracker: the token goes to nothing else."""
    try:
        saved = json.loads((root / "app.json").read_text(encoding="utf-8"))
        port, token = int(saved["port"]), str(saved["token"])
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)  # no system proxy
        try:
            connection.request("GET", "/ping")
            answer = json.loads(connection.getresponse().read(1000))
        finally:
            connection.close()
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None
    return _page(port, token) if answer == {"app": "zoom-tracker"} else None


def _open(open_browser, url: str) -> None:
    if not open_browser(url):
        raise RuntimeError("No web browser could be opened.")


def _serve(root: Path, make_checker, open_browser, idle_limit: float, tick: float) -> None:
    import recording
    import session_store as store
    import web_app
    if make_checker is None:
        from zoom_check import Checker as make_checker

    saved = root / "app.json"
    saved.unlink(missing_ok=True)  # an earlier copy's: a second launch must not use it
    checker = make_checker()
    token = secrets.token_urlsafe(32)
    server = web_app.make_app(root, recording.Recorder(root), checker, token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        checker.start()  # after make_app, which pauses it if something is recording
        thread.start()
        store.write_json(saved, {"port": server.server_port, "token": token})
        _open(open_browser, _page(server.server_port, token))
        while thread.is_alive():  # until /api/quit
            thread.join(tick)
            if time.monotonic() - server.last_request > idle_limit and not server.busy():
                break
    finally:
        if thread.is_alive():
            server.shutdown()
        server.server_close()
        checker.stop()
        saved.unlink(missing_ok=True)


def _message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, "Zoom Tracker", 0x10)  # 0x10: the error icon


def main(root: Path | None = None, *, mutex: str = MUTEX_NAME, make_checker=None, open_browser=webbrowser.open,
         message_box=_message_box, idle_limit: float = IDLE_LIMIT, tick: float = 1.0) -> int:
    try:
        if root is None:
            import session_store
            root = session_store.data_root()
        root = Path(root).resolve()
        deadline = time.monotonic() + JOIN_FOR
        while not (handle := _claim(mutex)):
            url = _running_page(root)
            if url:
                _open(open_browser, url)
                return 0
            if time.monotonic() > deadline:  # it may still be starting, or closing: that was waited out
                raise RuntimeError("Zoom Tracker is already running but isn't answering. "
                                   "Restart your PC and try again.")
            time.sleep(0.2)
        try:
            root.mkdir(parents=True, exist_ok=True)
            os.chdir(root)  # uiautomation writes its log to the current folder
            _serve(root, make_checker, open_browser, idle_limit, tick)
        finally:
            _release(handle)
    except Exception as e:
        message_box(f"Zoom Tracker couldn't start.\n\n{e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
