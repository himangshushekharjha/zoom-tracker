"""web_app.py: a real server on a free port, a stand-in checker and stand-in runners. No Zoom, no outside network."""
import base64
import http.client
import json
import re
import os
import shutil
import socket
import textwrap
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil
import pytest

from test_recording import RECORD_CHAT, RECORD_RAW, TOOLS, WAIT, make_session, state, wait_until
import live_dashboard
import recording
import session
import session_store as store
import web_app

TOKEN = "made-up-token-0123456789"
# the final report: a page and a workbook where the real one puts them
DASHBOARD = """
if "--final" not in sys.argv:
    out = Path(arg("--raw")) / arg("--session") / "dashboard.html"
    out.write_text("<p>live page</p>", encoding="utf-8")
    wait_for_stop()
    raise SystemExit
data = Path(arg("--raw")).parent
deadline = time.monotonic() + 60
while (data / "hold").exists() and time.monotonic() < deadline:
    time.sleep(0.05)
out = data / "reports" / arg("--session")
out.mkdir(parents=True, exist_ok=True)
(out / "report.html").write_text("<p>final report</p>", encoding="utf-8")
(out / "report-2026-01-07-1500.html").write_text("<p>final report</p>", encoding="utf-8")
(out / "report-2026-01-07-1500-email.html").write_text("<p>email copy</p>", encoding="utf-8")
(out / "report-2026-01-07-1500.xlsx").write_bytes(b"workbook")
"""


class StandInChecker:
    def __init__(self):
        self.paused, self.calls = False, []

    def pause(self, on):
        self.paused = on
        self.calls.append(on)

    def latest(self):
        return {"state": "ready", "message": "Zoom is ready."}


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    @property
    def json(self):
        return json.loads(self.body)


class Client:
    def __init__(self, server, recorder, checker, root):
        self.server, self.recorder, self.checker, self.root = server, recorder, checker, root
        self.thread = None
        self.port = server.server_port
        self.host = f"127.0.0.1:{self.port}"
        self.cookie = f"zt{self.port}={TOKEN}"
        self.base = getattr(server, "base", "/")

    def send(self, method, path, body=None, headers=None):
        """`path` is below the server's own random folder; /ping is at the root."""
        return self.send_to(method, path if path == "/ping" else self.base + path[1:], body, headers)

    def send_to(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            connection.request(method, path, body, headers if headers is not None else {"Cookie": self.cookie})
            r = connection.getresponse()
            return Reply(r.status, dict(r.getheaders()), r.read())
        finally:
            connection.close()

    def get(self, path, **headers):
        return self.send("GET", path, headers={"Cookie": self.cookie, **headers})

    def post(self, path, payload=None, **headers):
        sent = {"Cookie": self.cookie, "X-Zoom-Tracker": "1", "Content-Type": "application/json", **headers}
        body = payload if isinstance(payload, bytes) else json.dumps(payload or {}).encode()
        return self.send("POST", path, body, {k: v for k, v in sent.items() if v is not None})

    def log(self):
        path = self.root / "logs" / "app.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def tools(tmp_path):
    folder = tmp_path / "tools"
    folder.mkdir()
    for name in ("session", "session_store", "timeutil"):
        shutil.copy(TOOLS / f"{name}.py", folder)
    for name, body in (("record_raw", RECORD_RAW), ("record_chat", RECORD_CHAT), ("live_dashboard", DASHBOARD)):
        (folder / f"{name}.py").write_text(WAIT + textwrap.dedent(body), encoding="utf-8")
    return folder


@pytest.fixture
def serve(tmp_path, tools):
    """serve() -> a Client on a running server over <tmp>/data."""
    root = tmp_path / "data"
    root.mkdir()
    made = []

    def make():
        recorder = recording.Recorder(root, runner=tools / "session.py")
        checker = StandInChecker()
        server = web_app.make_app(root, recorder, checker, TOKEN)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        made.append((server, recorder, thread))
        client = Client(server, recorder, checker, root)
        client.thread = thread
        return client

    yield make
    (root / "hold").unlink(missing_ok=True)
    for s in store.list_sessions(root):  # only runners these tests started ("alive" ones borrow this process)
        if s.runner_pid != os.getpid() and store.runner_alive(s):
            try:
                psutil.Process(s.runner_pid).kill()
            except psutil.NoSuchProcess:
                pass
    for server, recorder, thread in made:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
        for proc in recorder._procs:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture
def app(serve):
    return serve()


def finished(app, sid="2026-01-07-1500-demo-seminar"):
    """A finished session with its files, made without running anything."""
    raw, out = store.raw_dir(app.root, sid), store.report_dir(app.root, sid)
    raw.mkdir(parents=True)
    out.mkdir(parents=True)
    store.save(app.root, store.Session(id=sid, seminar="Demo Seminar", utc_offset_min=330,
                                       started="2026-01-07T09:30:00+00:00", state="done"))
    (raw / "dashboard.html").write_text("<p>live</p>", encoding="utf-8")
    (out / "report.html").write_text("<p>newest</p>", encoding="utf-8")
    (out / "report-2026-01-07-1500.html").write_text("<p>older</p>", encoding="utf-8")
    (out / "report-2026-01-07-1500-email.html").write_text("<p>email copy</p>", encoding="utf-8")
    (out / "report-2026-01-07-1500.xlsx").write_bytes(b"workbook")
    return sid


# ---- who is let in ------------------------------------------------------------------------------------

def test_no_cookie_wrong_host_wrong_origin_are_refused(app):
    for headers in ({}, {"Cookie": f"zt{app.port}=wrong"}, {"Cookie": f"zt{app.port + 1}={TOKEN}"},
                    {"Cookie": f"zt{app.port}=t\xe9"}):
        for path in ("/api/state", "/", "/app.js", "/report/2026-01-07/html"):
            r = app.send("GET", path, headers=headers)
            assert r.status == 403 and b"Open Zoom Tracker from its icon." in r.body, (path, headers)
    assert app.send("GET", "/?t=wrong", headers={}).status == 403
    for host in (f"localhost:{app.port}", "127.0.0.1", f"evil.example:{app.port}"):
        assert app.get("/api/state", Host=host).status == 403
        assert app.send("GET", "/ping", headers={"Host": host}).status == 403
        assert app.send("GET", f"/?t={TOKEN}", headers={"Host": host}).status == 403
        assert app.post("/api/start", {"seminar": "Demo Seminar"}, Host=host).status == 403
    assert app.post("/api/start", {"seminar": "Demo Seminar"}, Cookie=None).status == 403
    for origin in ("http://evil.example", "null", f"http://localhost:{app.port}", f"https://{app.host}"):
        assert app.post("/api/start", {"seminar": "Demo Seminar"}, Origin=origin).status == 403, origin
    assert store.list_sessions(app.root) == []
    assert app.post("/api/class-list/preview", {"text": "Ann Demo"}, Origin=f"http://{app.host}").status == 200
    assert app.get("/api/state").status == 200
    assert app.send("GET", "/ping", headers={}).json == {"app": "zoom-tracker"}
    assert app.get("/api/state", Cookie=f"other=1; bad cookie;;{app.cookie}").status == 200


def test_post_needs_header_and_json(app):
    payload = {"seminar": "Demo Seminar"}
    for headers in ({"X-Zoom-Tracker": None}, {"X-Zoom-Tracker": "0"}, {"Content-Type": None},
                    {"Content-Type": "text/plain"}, {"Content-Type": "application/x-www-form-urlencoded"}):
        assert app.post("/api/start", payload, **headers).status == 403, headers
    assert store.list_sessions(app.root) == []
    for body in (b"not json", b"[1]", b"\xff\xfe", b"[" * 100_000):
        assert app.post("/api/start", body).status == 400, body[:10]


def status_of(app, extra: str) -> bytes:
    """The answer to a POST whose headers claim a body that is never sent."""
    with socket.create_connection(("127.0.0.1", app.port), timeout=30) as s:
        s.sendall((f"POST {app.base}api/class-list/preview HTTP/1.1\r\nHost: {app.host}\r\nCookie: {app.cookie}\r\n"
                   f"X-Zoom-Tracker: 1\r\nContent-Type: application/json\r\n{extra}\r\n").encode())
        return s.recv(65536)


def test_bodies_are_bounded(app):
    over = status_of(app, f"Content-Length: {web_app.MAX_BODY + 1}\r\n")
    assert over.startswith(b"HTTP/1.0 413")
    for extra in ("", "Content-Length: -1\r\n", "Content-Length: ten\r\n", "Transfer-Encoding: chunked\r\n"):
        assert status_of(app, extra).startswith((b"HTTP/1.0 400", b"HTTP/1.0 411")), extra


def test_a_stalled_client_holds_nothing_up(app):
    assert web_app.Handler.timeout and web_app.Handler.timeout <= 30
    with socket.create_connection(("127.0.0.1", app.port), timeout=30) as s:
        s.sendall(b"GET /api/state HTTP/1.1\r\n")
        assert app.get("/api/state").status == 200


def test_token_link_sets_cookie_and_leaves_the_url(app):
    r = app.send("GET", f"/?t={TOKEN}", headers={})
    assert (r.status, r.headers["Location"]) == (302, app.base)
    cookie = r.headers["Set-Cookie"].split("; ")
    assert cookie[0] == f"zt{app.port}={TOKEN}" and {"HttpOnly", "SameSite=Strict", f"Path={app.base}"} <= set(cookie)


def test_everything_is_under_a_folder_nobody_can_guess(serve):
    """A browser sends a cookie for 127.0.0.1 to every port on it. Only its path keeps it from another program's
    page: that page can't know the folder, so it can't ask for it."""
    app, second = serve(), serve()
    assert re.fullmatch(r"/[A-Za-z0-9_-]{22}/", app.base) and app.base != second.base
    refusal = app.send_to("GET", "/nothing", headers={})
    assert refusal.status == 403 and b"Open Zoom Tracker from its icon." in refusal.body
    with_cookie = {"Cookie": app.cookie}
    for path in ("/", "/api/state", "/app.js", "/app.css", "/favicon.ico", f"/?t={TOKEN}", app.base[:-1],
                 f"{app.base[:-1]}?t={TOKEN}", second.base, "/report/2026-01-07-1500-demo-seminar/html"):
        r = app.send_to("GET", path, headers=with_cookie)
        assert (r.status, r.body) == (403, refusal.body), path
        assert "Location" not in r.headers and "Set-Cookie" not in r.headers, path
    posted = app.send_to("POST", "/api/quit", b"{}", {**with_cookie, "X-Zoom-Tracker": "1",
                                                     "Content-Type": "application/json"})
    assert posted.status == 403 and app.thread.is_alive()
    ping = app.send("GET", "/ping", headers={})
    assert ping.json == {"app": "zoom-tracker"} and app.base.strip("/") not in str(ping.headers) + str(ping.body)

def test_every_answer_has_the_safety_headers_and_no_banner(app):
    answers = [app.get("/api/state"), app.send("GET", "/api/state", headers={}), app.get("/nothing"),
               app.send("PUT", "/api/state"), app.send("OPTIONS", "/api/start"), app.send("HEAD", "/"),
               app.send("GET", "/ping", headers={}), app.send("GET", f"/?t={TOKEN}", headers={})]
    assert [r.status for r in answers] == [200, 403, 404, 501, 501, 501, 200, 302]
    for r in answers:
        assert r.headers["X-Content-Type-Options"] == "nosniff" and r.headers["Cache-Control"] == "no-store"
        assert r.headers["Referrer-Policy"] == "no-referrer" and r.headers["X-Frame-Options"] == "DENY"
        assert r.headers["Content-Security-Policy"] == web_app.PAGE_CSP
        assert "Server" not in r.headers and "Access-Control-Allow-Origin" not in r.headers
    assert app.server.server_address[0] == "127.0.0.1"


def test_page_files_are_served_when_they_exist(app, tmp_path):
    app.server.web = tmp_path / "web"
    assert app.get("/").status == app.get("/app.js").status == 404
    app.server.web.mkdir()
    for name in ("index.html", "app.css", "app.js", "secret.txt"):
        (app.server.web / name).write_text(f"stand-in {name}", encoding="utf-8")
    for path, kind in (("/", "text/html"), ("/app.css", "text/css"), ("/app.js", "text/javascript")):
        r = app.get(path)
        assert r.status == 200 and r.headers["Content-Type"].startswith(kind) and r.body.startswith(b"stand-in")
    assert app.get("/secret.txt").status == app.get("/index.html").status == 404


# ---- reports ------------------------------------------------------------------------------------------

def test_report_routes_serve_the_newest_files(app):
    sid = finished(app)
    html = app.get(f"/report/{sid}/html")
    assert (html.status, html.body) == (200, b"<p>newest</p>")
    assert html.headers["Content-Security-Policy"] == web_app.REPORT_CSP
    assert app.get(f"/report/{sid}/live").body == b"<p>live</p>"
    xlsx = app.get(f"/report/{sid}/xlsx")
    assert xlsx.body == b"workbook"
    assert xlsx.headers["Content-Disposition"] == f'attachment; filename="{sid}.xlsx"'
    (store.report_dir(app.root, sid) / "report.html").unlink()
    assert app.get(f"/report/{sid}/html").body == b"<p>older</p>"  # never the email copy
    listed = app.get("/api/sessions").json["sessions"]
    assert listed == [{"id": sid, "seminar": "Demo Seminar", "date": "2026-01-07", "time": "15:00",
                       "state": "done", "files": {"html": True, "xlsx": True, "live": True, "email": True}, "notes": []}]


def test_report_paths_cannot_escape(app):
    sid = finished(app)
    (app.root / "secret.html").write_text("secret", encoding="utf-8")
    for path in ("/report/../secret/html", "/report/%2e%2e/html", f"/report/{sid}/../../secret.html",
                 "/report/..%5csecret/html", "/report/..\\secret/html", f"/report/{sid}/pdf",
                 f"/report/{sid}%2f/html", f"/report/{sid}", "/report/", "/reports", "/raw/", "/report/2026-01-07/html",
                 f"/report/{sid}/html/", "/report/2026-01-07-" + "a" * 300 + "/html", "/%2e%2e/secret.html"):
        r = app.get(path)
        assert r.status in (400, 404) and b"secret" not in r.body, path
    for body in ({"id": "../.."}, {"id": "2026-01-07-" + "a" * 300}, {"id": 7}, {}):
        for route in ("/api/stop", "/api/session/rebuild", "/api/session/delete"):
            assert app.post(route, body).status == 400, (route, body)
    assert not (app.root / "STOP").exists()


def test_html_in_names_is_escaped_in_report(app):
    """The real report builder, over a made-up recording with markup for a name."""
    name = "<img src=x onerror=alert(1)>"
    s = make_session(app.root, runner=None, state="done", seminar="</title><script>alert(2)</script>")
    raw = store.raw_dir(app.root, s.id)
    start = datetime.fromisoformat(s.started)
    reads = [{"ts": (start + timedelta(seconds=30 * i)).isoformat(), "status": "ok",
              "items": [f"{name}, Video off, Audio muted"], "expected": 1} for i in range(3)]
    (raw / "panel.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reads), encoding="utf-8")
    (raw / "chat.jsonl").write_text(json.dumps({"ts": reads[1]["ts"], "sender": name, "text": name,
                                                "time": "19:46"}) + "\n", encoding="utf-8")
    out = store.report_dir(app.root, s.id)
    assert live_dashboard.run_final(raw, start, out, email=False, config="none.toml", no_email=True,
                                    seminar=s.seminar) == 0
    (raw / "dashboard.html").write_text(live_dashboard.build(raw, start, seminar=s.seminar), encoding="utf-8")
    for kind in ("html", "live"):
        page = app.get(f"/report/{s.id}/{kind}").body.decode()
        assert "&lt;img src=x onerror" in page, kind
        assert "<img src=x" not in page and "<script>alert(2)" not in page, kind


# ---- class lists --------------------------------------------------------------------------------------

def test_class_list_preview_saves_nothing(app):
    r = app.post("/api/class-list/preview", {"text": "Name\tGroup\nAnn Demo\t1\nAnn Demo\t1\n\t2"})
    assert r.status == 200 and r.json["rows"][0]["name"] == "Ann Demo"
    assert (r.json["columns"], r.json["duplicates"], r.json["skipped"]) == (["group", "name"], 1, 1)
    upload = {"filename": "list.csv", "data_b64": base64.b64encode(b"name\nAnn Demo\n").decode()}
    assert app.post("/api/class-list/preview", upload).json["rows"][0]["name"] == "Ann Demo"
    assert not (app.root / "rosters").exists()
    for bad in ({}, {"text": 5}, {"filename": "a.csv", "data_b64": "***"}, {"filename": "a.pdf", "data_b64": ""},
                {"text": 'name,group\n"never closed'}):
        r = app.post("/api/class-list/preview", bad)
        assert r.status == 400 and r.json["error"], bad


def test_class_list_save_and_names(app):
    rows = [{"name": "Ann Demo", "group": "1"}]
    r = app.post("/api/class-list", {"seminar": " Demo  Seminar ", "rows": rows, "columns": ["name", "group"]})
    assert r.json == {"saved": 1, "seminar": "Demo Seminar"}
    got = app.get("/api/class-list?seminar=Demo%20Seminar").json
    assert got["seminar"] == "Demo Seminar" and got["rows"][0]["group"] == "1"
    (app.root / "rosters" / "demo-seminar.20260107-000000.bak.csv").write_text("name\nX Demo\n", encoding="utf-8")
    (app.root / "rosters" / "by-hand.csv").write_text("name\nBo Demo\n", encoding="utf-8")
    found = app.get("/api/state").json
    assert found["seminars"] == ["by-hand", "Demo Seminar"] and found["last_seminar"] is None
    finished(app)
    found = app.get("/api/state").json
    assert found["seminars"] == ["Demo Seminar", "by-hand"] and found["last_seminar"] == "Demo Seminar"
    good = {"seminar": "Demo Seminar", "rows": rows, "columns": ["name"]}
    for change in ({"seminar": " "}, {"seminar": "--data"}, {"seminar": "a\u0000b"}, {"seminar": "a\ud800"},
                   {"seminar": "a" * 101}, {"seminar": 3}, {"rows": "Ann"}, {"rows": ["Ann"]}, {"rows": []},
                   {"rows": [{"name": "Ann Demo"}] * 5001}, {"columns": "name"}, {"columns": [1]}):
        r = app.post("/api/class-list", {**good, **change})
        assert r.status == 400 and r.json["error"], change
    assert app.get("/api/class-list").status == 400


# ---- recording ----------------------------------------------------------------------------------------

def test_full_flow_with_stand_in_recorder(app):
    preview = app.post("/api/class-list/preview", {"text": "Ann Demo\nBo Demo"}).json
    assert app.post("/api/class-list", {"seminar": "Demo Seminar", "rows": preview["rows"],
                                        "columns": preview["columns"]}).json["saved"] == 2
    empty = app.get("/api/state").json
    assert empty == {"zoom": {"state": "ready", "message": "Zoom is ready."}, "active": None,
                     "stopped": False, "seminars": ["Demo Seminar"], "last_seminar": None, "carries": None}
    assert not app.checker.paused
    started = app.post("/api/start", {"seminar": "Demo Seminar", "until": None})
    assert started.status == 200
    sid = started.json["id"]
    assert app.checker.paused
    active = app.get("/api/state").json["active"]
    assert (active["id"], active["state"], active["seminar"]) == (sid, "recording", "Demo Seminar")
    wait_until(lambda: app.get("/api/sessions").json["sessions"][0]["files"]["live"])
    assert app.post("/api/stop", {"id": sid}).json == {"ok": True}
    wait_until(lambda: state(app.root, sid) == "done")
    wait_until(lambda: app.get("/api/state").json["active"] is None)
    assert app.get(f"/report/{sid}/html").body == b"<p>final report</p>"
    assert app.get(f"/report/{sid}/xlsx").body == b"workbook"
    wait_until(lambda: not app.checker.paused)          # the watcher, once nothing is recording


def test_two_starts_second_is_409(app):
    sid = app.post("/api/start", {"seminar": "Demo Seminar", "until": ""}).json["id"]
    r = app.post("/api/start", {"seminar": "Other Seminar", "until": None})
    assert (r.status, r.json) == (409, {"error": "already recording Demo Seminar"})
    assert app.checker.paused
    assert app.post("/api/session/rebuild", {"id": sid}).status == 409
    assert app.post("/api/session/delete", {"id": sid}).status == 409
    for bad in ({"seminar": "Demo Seminar", "until": "25:00"}, {"seminar": "Demo Seminar", "until": "soon"},
                {"seminar": "Demo Seminar", "until": 5}, {"seminar": ""}):
        assert app.post("/api/start", bad).status == 400, bad
    assert app.post("/api/stop", {"id": "2026-01-07-1500-none"}).status == 400


def test_a_start_that_fails_tells_the_user_why(app, tmp_path):
    (tmp_path / "broken.py").write_text("print('no Zoom here')\nraise SystemExit(1)", encoding="utf-8")
    app.recorder.runner = tmp_path / "broken.py"
    r = app.post("/api/start", {"seminar": "Demo Seminar"})
    assert (r.status, r.json) == (409, {"error": "no Zoom here"})
    wait_until(lambda: not app.checker.paused)


def test_server_that_starts_during_a_recording_keeps_the_check_paused(serve, tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    make_session(tmp_path / "data", runner="alive")
    app = serve()
    assert app.checker.calls == [True]                   # before the caller can start the checker


def test_locked_session_is_never_shown_as_not_recording(serve, tmp_path, monkeypatch):
    s = make_session(tmp_path / "data", runner="alive")
    real = Path.read_text

    def locked(self, *a, **kw):
        if self.name == "session.json" and self.parent.name == s.id:
            raise PermissionError("locked")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", locked)
    monkeypatch.setattr(store, "_TRIES", 2)              # no need to wait a second for each read
    app = serve()
    assert app.checker.paused
    for path in ("/api/state", "/api/sessions"):
        r = app.get(path)
        assert r.status == 503 and r.json["retry"] is True, path
    assert app.post("/api/quit").status == 503
    assert app.post("/api/start", {"seminar": "Other Seminar"}).status == 409
    assert app.checker.paused
    for route in ("/api/session/rebuild", "/api/session/delete"):
        assert app.post(route, {"id": s.id}).status == 503, route
    assert app.post("/api/stop", {"id": s.id}).status == 200       # Stop must not wait for the file
    assert (app.root / "STOP").exists()


def test_interrupted_and_failed_sessions_can_be_finished(app):
    s = make_session(app.root)
    assert app.get("/api/sessions").json["sessions"][0]["state"] == "interrupted"
    (app.root / "hold").touch()
    assert app.post("/api/session/rebuild", {"id": s.id}).json == {"ok": True}
    assert app.get("/api/sessions").json["sessions"][0]["state"] == "finishing"
    assert app.post("/api/session/rebuild", {"id": s.id}).status == 409
    assert app.post("/api/session/delete", {"id": s.id}).status == 409
    assert app.post("/api/quit").status == 409 and app.server.busy()
    (app.root / "hold").unlink()
    wait_until(lambda: app.get("/api/sessions").json["sessions"][0]["state"] == "done")
    failed = make_session(app.root, state="failed", seminar="Other Seminar")
    assert app.post("/api/session/rebuild", {"id": failed.id, "seminar": "Named Seminar"}).status == 200
    wait_until(lambda: state(app.root, failed.id) == "done")
    assert store.load(app.root, failed.id).seminar == "Named Seminar"
    assert app.post("/api/session/rebuild", {"id": failed.id, "seminar": "-x"}).status == 400


def panel(app, s, ago=timedelta()):
    """One good read of the Participants list, `ago` old, added as the recorder adds it."""
    at = (datetime.now(timezone.utc) - ago).isoformat()
    with open(store.raw_dir(app.root, s.id) / "panel.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": at, "status": "ok", "items": [], "expected": 1}) + "\n")


def test_a_start_that_recorded_nothing_is_not_listed(app, tmp_path):
    (tmp_path / "broken.py").write_text("raise SystemExit(1)", encoding="utf-8")
    app.recorder.runner = tmp_path / "broken.py"
    assert app.post("/api/start", {"seminar": "Demo Seminar"}).status == 409
    assert app.get("/api/sessions").json == {"sessions": []}
    assert app.get("/api/state").json["stopped"] is False
    kept = make_session(app.root, state="failed")        # its report failed, but there is a recording
    panel(app, kept)
    assert [x["id"] for x in app.get("/api/sessions").json["sessions"]] == [kept.id]


def test_a_recording_that_stopped_by_itself_is_flagged_while_recent(app, tmp_path):
    def stopped():
        return app.get("/api/state").json["stopped"]

    s = make_session(app.root, age=timedelta(hours=2))
    panel(app, s, ago=timedelta(minutes=5))
    assert stopped() is True
    (tmp_path / "broken.py").write_text("raise SystemExit(1)", encoding="utf-8")
    app.recorder.runner = tmp_path / "broken.py"
    assert app.post("/api/start", {"seminar": "Demo Seminar"}).status == 409
    assert stopped() is True                              # a failed try to carry on doesn't clear it
    listed = app.get("/api/sessions").json["sessions"]
    assert [(x["id"], x["state"]) for x in listed] == [(s.id, "interrupted")]
    panel(app, s, ago=timedelta(hours=1, minutes=1))
    assert stopped() is False                             # long ago
    panel(app, s)
    newer = make_session(app.root, age=timedelta(minutes=1), state="done", seminar="Other Seminar")
    panel(app, newer)
    assert stopped() is False                             # something was recorded since


def test_the_name_box_is_filled_with_the_seminar_the_alert_is_about(app, tmp_path):
    cut = make_session(app.root, age=timedelta(hours=2))
    panel(app, cut, ago=timedelta(minutes=5))
    (tmp_path / "broken.py").write_text("raise SystemExit(1)", encoding="utf-8")
    app.recorder.runner = tmp_path / "broken.py"
    assert app.post("/api/start", {"seminar": "Other Seminar"}).status == 409
    state = app.get("/api/state").json
    assert state["stopped"] is True and state["last_seminar"] == "Demo Seminar"


def test_a_recording_cut_off_after_stop_is_not_flagged(app):
    s = make_session(app.root, state="finishing")
    panel(app, s)
    assert app.get("/api/state").json["stopped"] is False
    assert [x["state"] for x in app.get("/api/sessions").json["sessions"]] == ["interrupted"]


# ---- deleting -----------------------------------------------------------------------------------------

def test_delete(app):
    sid = finished(app)
    assert app.post("/api/session/delete", {"id": sid}).json == {"ok": True}
    assert not store.raw_dir(app.root, sid).exists() and not store.report_dir(app.root, sid).exists()
    assert app.post("/api/session/delete", {"id": sid}).status == 400


def test_delete_refuses_what_may_still_be_recording(app):
    starting = make_session(app.root, runner=None, age=timedelta(seconds=5))
    old = app.root / "raw" / "2026-01-07"          # an older command-line run: no session.json
    old.mkdir()
    (old / "panel.jsonl").write_text("", encoding="utf-8")
    for sid in (starting.id, old.name):
        r = app.post("/api/session/delete", {"id": sid})
        assert r.status == 409 and "may still be recording" in r.json["error"], sid
        assert (app.root / "raw" / sid).exists()
    hour_ago = time.time() - 3600
    os.utime(old / "panel.jsonl", (hour_ago, hour_ago))
    (old / "logs").mkdir()                          # what a rebuild leaves: not a raw file
    assert app.post("/api/session/delete", {"id": old.name}).status == 200


def test_delete_can_be_retried_after_closing_an_open_report(app):
    sid = finished(app)
    with (store.report_dir(app.root, sid) / "report-2026-01-07-1500.xlsx").open("rb"):  # as Excel would
        r = app.post("/api/session/delete", {"id": sid})
        assert r.status == 409 and "open" in r.json["error"]
    assert (store.raw_dir(app.root, sid) / "session.json").exists()
    assert [x["id"] for x in app.get("/api/sessions").json["sessions"]] == [sid]
    assert app.post("/api/session/delete", {"id": sid}).status == 200
    assert not store.raw_dir(app.root, sid).exists() and not store.report_dir(app.root, sid).exists()


def test_the_list_answers_while_a_start_is_waiting(app):
    finished(app)
    answers = []
    with app.recorder._lock:  # start() holds it until the runner shows up
        thread = threading.Thread(target=lambda: answers.append(app.get("/api/sessions")), daemon=True)
        thread.start()
        thread.join(timeout=5)
        answered = list(answers)
    thread.join(timeout=10)
    assert answered and answered[0].status == 200


# ---- the rest -----------------------------------------------------------------------------------------

def test_open_data_and_quit(app):
    opened = []
    app.server.open_folder = opened.append
    assert app.post("/api/open-data").json == {"ok": True} and opened == [app.root]
    assert app.post("/api/quit").json == {"ok": True}
    wait_until(lambda: not app.thread.is_alive(), 10)    # serve_forever returned


def test_quit_refused_while_recording(app):
    app.post("/api/start", {"seminar": "Demo Seminar"})
    r = app.post("/api/quit")
    assert r.status == 409 and "Stop" in r.json["error"]
    assert app.get("/api/state").status == 200 and app.server.busy()


def test_error_does_not_leak_or_log_the_body(app, monkeypatch):
    def broken(*_a, **_kw):
        raise KeyError("Zelda Madeup")

    monkeypatch.setattr(web_app.class_list, "parse_text", broken)
    r = app.post("/api/class-list/preview", {"text": "Zelda Madeup"})
    assert (r.status, r.json) == (500, {"error": "Something went wrong. Details are in the log."})
    log = app.log()
    assert "KeyError" in log and "/api/class-list/preview" in log
    assert "Zelda" not in log and TOKEN not in log


def test_the_log_rotates(app):
    handler = app.server.log.handlers[0]
    assert (handler.maxBytes, handler.backupCount) == (1024 * 1024, 1)


# ---- things that vanish between being listed and being read --------------------------------------------

def test_a_session_deleted_while_it_is_listed_is_skipped(app, monkeypatch):
    sid = finished(app)
    ghost = store.Session(id="2026-01-07-1400-gone", seminar="Gone Seminar", utc_offset_min=330,
                          started="2026-01-07T08:30:00+00:00")   # "recording", no runner, no folder
    real = session.readable_sessions
    monkeypatch.setattr(session, "readable_sessions", lambda root: [ghost, *real(root)])
    state_now = app.get("/api/state")
    assert state_now.status == 200 and state_now.json["active"] is None
    listed = app.get("/api/sessions")
    assert listed.status == 200 and [x["id"] for x in listed.json["sessions"]] == [sid]
    monkeypatch.setattr(app.recorder, "active", lambda: ghost)     # gone before its status was read
    state_now = app.get("/api/state")
    assert state_now.status == 200 and state_now.json["active"] is None


def test_a_report_file_deleted_while_it_is_looked_for_is_skipped(app, monkeypatch):
    sid = finished(app)
    real = Path.stat

    def gone(self, *a, **kw):
        if self.suffix == ".xlsx":
            raise FileNotFoundError(self.name)
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "stat", gone)
    listed = app.get("/api/sessions")
    assert listed.status == 200 and listed.json["sessions"][0]["files"]["xlsx"] is False
    assert app.get(f"/report/{sid}/xlsx").status == 404


# what a finished row says, and what Start would do -------------------------------------------------------

def stopped_session(app, **kwargs):
    s = make_session(app.root, state="done")
    for key, value in kwargs.items():
        setattr(s, key, value)
    store.save(app.root, s)
    out = store.report_dir(app.root, s.id)
    out.mkdir(parents=True)
    (out / "report.html").write_text("<p>final report</p>", encoding="utf-8")
    (store.raw_dir(app.root, s.id) / "panel.jsonl").write_text("", encoding="utf-8")
    return s, out


def test_a_finished_row_says_what_was_not_recorded(app):
    s, out = stopped_session(app, utc_offset_min=330, gave_up={"record_chat": "2026-01-07T14:10:00+00:00"})
    (out / "live.json").write_text(json.dumps({"not_recorded": ["Not recorded: 19:40-20:00."]}), encoding="utf-8")
    assert app.get("/api/sessions").json["sessions"][0]["notes"] == [
        "Not recorded: 19:40-20:00.", "Chat stopped recording at 19:40."]


@pytest.mark.parametrize("gave_up,notes", [
    ({"record_raw": "2026-01-07T14:10:00+00:00"}, ["The Participants list stopped recording at 19:40."]),
    ({"live_dashboard": "2026-01-07T14:10:00+00:00"}, []),    # the report is built from the raw files anyway
    (None, []),
])
def test_a_row_only_mentions_what_was_lost(app, gave_up, notes):
    stopped_session(app, utc_offset_min=330, gave_up=gave_up)
    assert app.get("/api/sessions").json["sessions"][0]["notes"] == notes


@pytest.mark.parametrize("ago,carries", [(10, True), (70, False)])
def test_the_page_is_told_that_start_would_carry_on(app, ago, carries):
    s, _ = stopped_session(app, ended=(datetime.now(timezone.utc) - timedelta(minutes=ago)).isoformat())
    assert app.get("/api/state?seminar=demo++seminar").json["carries"] == ("demo seminar" if carries else None)
    assert app.get("/api/state?seminar=Other").json["carries"] is None
    assert app.get("/api/state").json["carries"] is None


# one per way the page failed; every field is covered in test_session_store.py. None: a list, not an object
@pytest.mark.parametrize("damage", [{"launched": 5}, {"state": 5}, {"seminar": 5}, None])
def test_one_damaged_session_leaves_the_page_working_for_the_others(app, damage):
    bad = make_session(app.root, seminar="Broken Seminar")
    path = store.raw_dir(app.root, bad.id) / "session.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps([data] if damage is None else {**data, **damage}), encoding="utf-8")
    (path.parent / "panel.jsonl").write_text("", encoding="utf-8")  # something was recorded: it is shown
    before = path.read_bytes()
    cut_off = make_session(app.root, age=timedelta(hours=20), seminar="Old Seminar")

    def states():
        reply = app.get("/api/sessions")
        assert reply.status == 200, app.log()
        return {s["id"]: s["state"] for s in reply.json["sessions"]}

    assert states() == {bad.id: "failed", cut_off.id: "interrupted"}
    assert app.get("/api/state").status == 200, app.log()
    assert app.post("/api/session/rebuild", {"id": cut_off.id}).status == 200, app.log()
    wait_until(lambda: states()[cut_off.id] == "done")
    started = app.post("/api/start", {"seminar": "Demo Seminar"})
    assert started.status == 200, app.log()
    sid = started.json["id"]
    assert app.get("/api/state").json["active"]["id"] == sid
    assert app.post("/api/stop", {"id": sid}).status == 200
    wait_until(lambda: states()[sid] == "done")
    assert path.read_bytes() == before


def test_a_report_runs_no_handler_written_into_it():
    assert "script-src-attr 'none'" in web_app.REPORT_CSP
