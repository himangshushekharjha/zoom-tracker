import importlib.util
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
