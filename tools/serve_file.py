"""Serve exactly one file on 127.0.0.1; every other path is 404.

Usage: python tools/serve_file.py --pointer <txt> --port N
The pointer text file holds the absolute path of the file to serve and is re-read on every request,
so the served file can be switched (dashboard -> final report) without restarting.
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ALLOWED_PATHS = ("/", "/index.html", "/dashboard.html")


def make_handler(pointer: Path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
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


def make_server(pointer, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(Path(pointer)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pointer", required=True, help="text file containing the absolute path to serve")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    server = make_server(args.pointer, args.port)
    print(f"serving the file named in {args.pointer} on http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
