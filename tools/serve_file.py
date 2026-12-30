"""Serve exactly one file on 127.0.0.1; every other path is 404.

Usage: python tools/serve_file.py --pointer <txt> [--port N] [--marker TEXT]
The pointer text file holds the absolute path of the file to serve and is re-read on every request,
so the served file can be switched (dashboard -> final report) without restarting. Without --port it takes a free
port and prints it. /_marker answers with --marker: that is how session.py knows the port leads here.

Only requests for 127.0.0.1, localhost or a Cloudflare quick tunnel are answered, so a website that points its own
name at this PC gets nothing. (Another program on this PC can send any of these names.)
"""
from __future__ import annotations

import argparse
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ALLOWED_PATHS = ("/", "/index.html", "/dashboard.html")
# the tunnel's name isn't known until it has started; nobody can point a name under this domain at 127.0.0.1
TUNNEL_HOST_RE = re.compile(r"[a-z0-9-]+\.trycloudflare\.com", re.I)


def make_handler(pointer: Path, marker: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hosts = self.headers.get_all("Host") or []
            port = self.server.server_address[1]
            if len(hosts) != 1 or not (hosts[0] in (f"127.0.0.1:{port}", f"localhost:{port}")
                                       or TUNNEL_HOST_RE.fullmatch(hosts[0])):
                self.send_error(403)
                return
            if marker and self.path == "/_marker":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(marker)))
                self.end_headers()
                self.wfile.write(marker.encode("ascii"))
                return
            if self.path.split("?", 1)[0] not in ALLOWED_PATHS:
                self.send_error(404)
                return
            try:
                body = Path(pointer.read_text(encoding="utf-8").strip()).read_bytes()
            except (OSError, ValueError):
                self.send_error(503, "not ready")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows SO_REUSEADDR lets two programs hold the same port


def make_server(pointer, port: int, marker: str | None = None) -> ThreadingHTTPServer:
    return Server(("127.0.0.1", port), make_handler(Path(pointer), marker))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pointer", required=True, help="text file containing the absolute path to serve")
    ap.add_argument("--port", type=int, default=0, help="default: a free one")
    ap.add_argument("--marker", help="what /_marker answers")
    args = ap.parse_args()
    server = make_server(args.pointer, args.port, args.marker)
    print(f"serving the file named in {args.pointer} on http://127.0.0.1:{server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
