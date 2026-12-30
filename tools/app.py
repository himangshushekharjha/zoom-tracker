"""What the Zoom Tracker icon runs: the local server and the browser page, one copy at a time.

Meant for pythonw, so there is no console: a failure to start is shown in a message box.
`app.py --quit` is for the installer: it closes an idle app, and says no while something records.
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
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

MUTEX_NAME = "Local\\ZoomTracker"
IDLE_LIMIT = 600.0  # s without a request, and nothing recording, before the app closes
JOIN_FOR = 10.0     # s to wait for the running copy to answer
_ALREADY_EXISTS = 183
# `--quit` and these exit codes must stay stable: a newer installer asks the older installed copy. They are also in
# packaging/installer.iss. Not 1: a crash exits 1.
SETUP_RECORDING = 3
SETUP_NOT_CLOSED = 4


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


def _page(port: int, path: str, token: str) -> str:
    return f"http://127.0.0.1:{port}{path}?t={token}"


def _running_page(root: Path) -> str | None:
    """The page of the copy in app.json, if it answers as Zoom Tracker: the token goes to nothing else."""
    try:
        saved = json.loads((root / "app.json").read_text(encoding="utf-8"))
        port, path, token = int(saved["port"]), str(saved["path"]), str(saved["token"])
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)  # no system proxy
        try:
            connection.request("GET", "/ping")
            answer = json.loads(connection.getresponse().read(1000))
        finally:
            connection.close()
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None
    return _page(port, path, token) if answer == {"app": "zoom-tracker"} else None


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
        store.write_json(saved, {"port": server.server_port, "path": server.base, "token": token})
        _open(open_browser, _page(server.server_port, server.base, token))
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


def _quit(url: str) -> int | None:
    """Ask the running copy to close: its answer's status, or None."""
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=15)  # quit waits for a Start
    try:
        connection.request("POST", parts.path + "api/quit", "{}", {
            "Cookie": f"zt{parts.port}={parts.query.removeprefix('t=')}", "X-Zoom-Tracker": "1",
            "Content-Type": "application/json"})
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def _runs_from(folder: Path) -> bool:
    """Another process's program is inside `folder`, so its files can't be replaced yet."""
    import psutil
    folder = os.path.normcase(folder.resolve()) + os.sep
    return any(os.path.normcase(p.info["exe"] or "").startswith(folder) and p.pid != os.getpid()
               for p in psutil.process_iter(["exe"]))


def close_for_setup(root: Path, *, mutex: str = MUTEX_NAME, program: Path | None = None,
                    wait: float = JOIN_FOR) -> int:
    """0 once nothing of an installed copy runs, so that it can be replaced or removed. Never stops a recording."""
    import session
    import session_store as store
    root = Path(root).resolve()
    try:  # the runner goes on without the app; any live one counts, such as one still sharing its link
        if session.busy(session.readable_sessions(root), None, datetime.now(timezone.utc)):
            return SETUP_RECORDING
    except Exception:  # a damaged or locked file: it may be recording
        return SETUP_RECORDING
    deadline = time.monotonic() + wait
    while True:
        try:
            handle = _claim(mutex)
        except OSError:  # held by a copy that may not be opened from here: started as administrator
            return SETUP_NOT_CLOSED
        if handle:
            break
        url = _running_page(root)
        if url and _quit(url) == 409:  # a recording just started, or a report is being built
            return SETUP_RECORDING
        if time.monotonic() > deadline:
            return SETUP_NOT_CLOSED
        time.sleep(0.2)
    _release(handle)
    # the mutex is given up before the process has ended
    while _runs_from(program or store.REPO / "python"):
        if time.monotonic() > deadline:
            return SETUP_NOT_CLOSED
        time.sleep(0.2)
    return 0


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
    if sys.argv[1:] == ["--quit"]:
        import session_store
        raise SystemExit(close_for_setup(session_store.data_root()))
    raise SystemExit(main())
