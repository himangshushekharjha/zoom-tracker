import http.client
import importlib.util
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def load(name):
    spec = importlib.util.spec_from_file_location(f"tools_{name}", TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


session = load("session")
serve_file = load("serve_file")


def test_find_tunnel_url():
    text = ("INF Requesting new quick Tunnel on trycloudflare.com...\n"
            "ERR failed https://api.trycloudflare.com/tunnel\n"
            "INF |  https://random-words-1234.trycloudflare.com  |\n"
            "INF https://other.trycloudflare.com\n")
    assert session.find_tunnel_url(text) == "https://random-words-1234.trycloudflare.com"
    assert session.find_tunnel_url("nothing here") is None
    assert session.find_tunnel_url("https://api.trycloudflare.com") is None


def test_share_deadline():
    t = datetime(2026, 11, 5, 22, 5, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert session.share_deadline(t, 60) == t + timedelta(hours=1)
    assert session.share_deadline(t, 0.5) == t + timedelta(seconds=30)


def test_resolve_cloudflared(monkeypatch, tmp_path):
    assert session.resolve_cloudflared("X:/cf.exe") == "X:/cf.exe"
    monkeypatch.setattr(session.shutil, "which", lambda n: "C:/bin/cloudflared.exe")
    assert session.resolve_cloudflared() == "C:/bin/cloudflared.exe"
    monkeypatch.setattr(session.shutil, "which", lambda n: None)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert session.resolve_cloudflared() is None
    (tmp_path / "tools-bin").mkdir()
    exe = tmp_path / "tools-bin" / "cloudflared.exe"
    exe.write_text("x")
    assert session.resolve_cloudflared() == str(exe)


def test_newest_report(tmp_path):
    assert session.newest_report(tmp_path) is None
    for n in ("report.html", "report-2026-11-05-0914.html", "report-2026-11-05-2210.html"):
        (tmp_path / n).write_text(n)
    assert session.newest_report(tmp_path).name == "report-2026-11-05-2210.html"


def test_serve_file(tmp_path):
    a, b, ptr = tmp_path / "a.html", tmp_path / "b.html", tmp_path / "ptr.txt"
    a.write_text("<p>dash</p>")
    b.write_text("<p>final</p>")
    ptr.write_text(str(a))
    server = serve_file.make_server(ptr, 0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        for path in ("/", "/index.html", "/dashboard.html", "/?x=1"):
            with urllib.request.urlopen(base + path) as r:
                assert r.read() == b"<p>dash</p>"
                assert r.headers["Cache-Control"] == "no-store"
                assert r.headers["X-Robots-Tag"] == "noindex, nofollow"
                assert r.headers["Content-Type"] == "text/html; charset=utf-8"
        for path in ("/ptr.txt", "/a.html", "/../a.html", "/data/x"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(base + path)
            assert e.value.code == 404
        ptr.write_text(str(b))  # pointer switch needs no restart
        with urllib.request.urlopen(base + "/") as r:
            assert r.read() == b"<p>final</p>"
        b.unlink()
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/")
        assert e.value.code == 503
    finally:
        server.shutdown()
        server.server_close()


# ---- the shared page is this one, and only for the names it is shared under ------------------------------

def serving(server):
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    return server.server_address[1]


def ask(port, path="/", host=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path, headers={"Host": host} if host else {})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def page_pointer(tmp_path):
    page, pointer = tmp_path / "a.html", tmp_path / "ptr.txt"
    page.write_text("<p>dash</p>")
    pointer.write_text(str(page))
    return pointer


def test_serve_file_answers_only_to_its_own_names(tmp_path):
    server = serve_file.make_server(page_pointer(tmp_path), 0)
    port = serving(server)
    try:
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", "random-words-12.trycloudflare.com"):
            assert ask(port, host=host) == (200, b"<p>dash</p>"), host
        for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}",
                     "trycloudflare.com", "a.trycloudflare.com.evil.example", "evil.example/.trycloudflare.com"):
            status, body = ask(port, host=host)
            assert status == 403 and b"dash" not in body, host
    finally:
        server.shutdown()
        server.server_close()


def test_serve_file_shows_its_marker_and_shares_its_port_with_nobody(tmp_path):
    server = serve_file.make_server(page_pointer(tmp_path), 0, "made-up-marker")
    port = serving(server)
    try:
        assert ask(port, "/_marker") == (200, b"made-up-marker")
        assert not server.allow_reuse_address
        with pytest.raises(OSError):
            serve_file.make_server(page_pointer(tmp_path), port)
    finally:
        server.shutdown()
        server.server_close()


class Sharing:
    """Share.start with the real page server and a stand-in for cloudflared."""

    def __init__(self, tmp_path, monkeypatch, port=0):
        self.said, self.tunnels = [], []
        (tmp_path / "raw" / "s").mkdir(parents=True)
        (tmp_path / "raw" / "s" / "dashboard.html").write_text("<p>dash</p>")
        real = session._spawn

        def spawn(cmd, log_path, cwd):
            if cmd[0] != "cloudflared-stand-in":
                return real(cmd, log_path, cwd)
            self.tunnels.append(cmd)
            return real([sys.executable, "-c", "import time; print('https://demo-words.trycloudflare.com', flush=True); "
                                               "time.sleep(30)"], log_path, cwd)

        monkeypatch.setattr(session, "_spawn", spawn)
        self.args = SimpleNamespace(cloudflared="cloudflared-stand-in", python=sys.executable, share_port=port,
                                    raw=str(tmp_path / "raw"))
        self.dir = tmp_path / "raw" / "s"
        self.share = session.Share()

    def start(self):
        return self.share.start(self.args, self.dir, self.dir, threading.Event(), timeout=20, say=self.said.append)


def test_the_tunnel_leads_to_the_port_its_own_server_took(tmp_path, monkeypatch):
    sharing = Sharing(tmp_path, monkeypatch)
    try:
        assert sharing.start(), sharing.said
        port = int(sharing.tunnels[0][-1].rsplit(":", 1)[1])
        assert port != 0 and ask(port) == (200, b"<p>dash</p>")
    finally:
        sharing.share.close()


class Other(BaseHTTPRequestHandler):
    """Another program's page. It repeats what it is asked."""

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"someone else's page " + self.path.encode())

    def log_message(self, fmt, *args):
        pass


def test_a_port_another_program_holds_gets_no_tunnel(tmp_path, monkeypatch):
    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    port = serving(other)
    sharing = Sharing(tmp_path, monkeypatch, port)
    try:
        assert not sharing.start()
        assert not sharing.tunnels and sharing.share.url is None and not sharing.share.procs
        assert any(f"port {port}" in line and "another program" in line for line in sharing.said), sharing.said
    finally:
        sharing.share.close()
        other.shutdown()
        other.server_close()


def test_no_tunnel_when_something_else_answers_for_the_server(tmp_path, monkeypatch):
    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    port = serving(other)
    sharing = Sharing(tmp_path, monkeypatch)
    spawn = session._spawn

    def claims_the_port(cmd, log_path, cwd):  # a server that says it has the port which the other program answers
        if "--marker" in cmd:
            cmd = [sys.executable, "-c", f"import time; print('serving on http://127.0.0.1:{port}', flush=True); "
                                         "time.sleep(30)"]
        return spawn(cmd, log_path, cwd)

    monkeypatch.setattr(session, "_spawn", claims_the_port)
    try:
        assert not sharing.start()
        assert not sharing.tunnels and any("didn't answer" in line for line in sharing.said), sharing.said
    finally:
        sharing.share.close()
        other.shutdown()
        other.server_close()
