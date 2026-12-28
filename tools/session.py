r"""One-command live-session runner: starts the raw recorder, chat recorder and live dashboard as
child processes, waits for --until / the STOP file / Ctrl+C, stops them, then writes the final report.

Usage (repo root):  .venv\Scripts\python tools\session.py --seminar "My Seminar" --until 22:05 [--since HH:MM] [--email]
Stop early:         powershell -File tools\stop_session.ps1   (or Ctrl+C in this window)

--since defaults to the earliest record already in today's raw files (so restarting this script does
not truncate the report), else now. Children run in their own process group: Ctrl+C reaches only this
script, which asks them to stop through the STOP file and then ignores further Ctrl+C until the final
report is written. A child that dies is restarted (at most 3 times) and reported here.

Sharing (default on, --no-share to disable): the dashboard is also published through a free Cloudflare quick
tunnel (anyone with the link can see it). After the final report the link switches to that report and stays
up for --share-after minutes after the session stopped; a new STOP file or Ctrl+C closes it early.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30), "IST")
TOOLS = Path(__file__).resolve().parent
# Children get their own process group, so the console's Ctrl+C reaches only session.py, which then
# stops them cleanly through the STOP file (the chat recorder finishes its final pass).
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
MAX_RESTARTS = 3


def child_commands(args) -> list[tuple[str, list[str]]]:
    """(name, argv) for each long-running child process."""
    base = [args.python, "-u"]
    common = ["--until", args.until, "--stop-file", args.stop_file]
    return [
        ("record_raw", base + [str(TOOLS / "record_raw.py")] + common),
        ("record_chat", base + [str(TOOLS / "record_chat.py")] + common + ["--interval", "1200"]),
        ("live_dashboard", base + [str(TOOLS / "live_dashboard.py"), "--loop", f"{args.loop:g}",
                                   "--since", args.since, "--raw", args.raw,
                                   "--seminar", args.seminar] + common),
    ]


def final_command(args) -> list[str]:
    cmd = [args.python, "-u", str(TOOLS / "live_dashboard.py"), "--final", "--since", args.since,
           "--raw", args.raw, "--config", args.config, "--seminar", args.seminar]
    if getattr(args, "email", False):
        cmd.append("--email")
    if getattr(args, "no_email", False):
        cmd.append("--no-email")
    if getattr(args, "to", None):
        cmd += ["--to", args.to]
    return cmd


TUNNEL_URL_RE = re.compile(r"https://([a-z0-9][a-z0-9-]*)\.trycloudflare\.com", re.I)


def find_tunnel_url(text: str):
    """First quick-tunnel URL in cloudflared output (ignoring the api.trycloudflare.com endpoint), or None."""
    for m in TUNNEL_URL_RE.finditer(text):
        if m.group(1).lower() != "api":
            return m.group(0)
    return None


def share_deadline(stopped_at: datetime, minutes: float) -> datetime:
    return stopped_at + timedelta(minutes=minutes)


def resolve_cloudflared(explicit=None):
    """Path of the cloudflared executable, or None. Order: --cloudflared, PATH, %USERPROFILE%/tools-bin."""
    if explicit:
        return explicit
    found = shutil.which("cloudflared")
    if found:
        return found
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    cand = Path(home) / "tools-bin" / "cloudflared.exe"
    return str(cand) if cand.exists() else None


def newest_report(reports_dir):
    """Newest report-*.html in a dated reports dir (names embed the timestamp), or None."""
    files = sorted(p for p in Path(reports_dir).glob("report-*.html") if not p.name.endswith("-email.html"))
    return files[-1] if files else None


def _spawn(cmd, log_path):
    log = open(log_path, "a", encoding="utf-8")
    log.write(f"\n--- {datetime.now(IST):%Y-%m-%d %H:%M:%S} IST: {' '.join(cmd)}\n")
    log.flush()
    return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, creationflags=NEW_GROUP), log


class Share:
    """The dashboard server plus the cloudflared quick tunnel. start() never raises."""

    def __init__(self):
        self.procs = []  # (Popen, log)
        self.url = None
        self.pointer = None

    def start(self, args, day_dir, log_dir, interrupted, timeout=60.0, say=print) -> bool:
        exe = resolve_cloudflared(args.cloudflared)
        if not exe:
            say("WARNING: cloudflared not found (PATH or %USERPROFILE%\\tools-bin); continuing without a share link")
            return False
        try:
            pointer = day_dir / "share_pointer.txt"
            self.set_target(pointer, day_dir / "dashboard.html")
            srv = _spawn([args.python, "-u", str(TOOLS / "serve_file.py"), "--pointer", str(pointer),
                          "--port", str(args.share_port)], log_dir / "serve.log")
            self.procs.append(srv)
            cf_log = log_dir / "cloudflared.log"
            offset = cf_log.stat().st_size if cf_log.exists() else 0  # ignore URLs from earlier runs
            cf, _ = cfp = _spawn([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{args.share_port}"],
                                 cf_log)
            self.procs.append(cfp)
            self.pointer = pointer
            end = time.monotonic() + timeout
            while time.monotonic() < end and not interrupted.is_set():
                if cf.poll() is not None:
                    break
                with cf_log.open("rb") as f:
                    f.seek(offset)
                    url = find_tunnel_url(f.read().decode("utf-8", "replace"))
                if url:
                    self.url = url
                    (day_dir / "share_url.txt").write_text(url + "\n", encoding="utf-8")
                    say(f"share link: {url}")
                    return True
                time.sleep(0.5)
            say(f"WARNING: no tunnel URL from cloudflared within {timeout:.0f} s; continuing without a share link"
                f" (see {cf_log})")
        except Exception as e:
            say(f"WARNING: share failed to start ({type(e).__name__}: {e}); continuing without a share link")
        self.close()
        return False

    @staticmethod
    def set_target(pointer, target) -> None:
        tmp = Path(str(pointer) + ".tmp")
        tmp.write_text(str(Path(target).resolve()), encoding="utf-8")
        os.replace(tmp, pointer)

    def close(self) -> None:
        for proc, _ in self.procs:
            if proc.poll() is None:
                proc.terminate()
        for proc, log in self.procs:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
        self.procs = []


def earliest_record_time(day_dir, files=("panel.jsonl", "tiles.jsonl", "rooms.jsonl")):
    """Earliest record timestamp (aware datetime) in the day's raw files, or None. The files are
    append-only, so the first parseable line of each is its earliest."""
    best = None
    for name in files:
        path = Path(day_dir) / name
        if not path.exists():
            continue
        try:
            with path.open(encoding="utf-8") as f:
                for line in f:
                    try:
                        ts = datetime.fromisoformat(json.loads(line)["ts"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if best is None or ts < best:
                        best = ts
                    break
        except OSError:
            continue
    return best


def default_since(day_dir, now: datetime) -> str:
    """HH:MM IST for --since: the earliest record already recorded today, else now."""
    first = earliest_record_time(day_dir)
    first = first.astimezone(IST) if first else None
    t = first if first and first.date() == now.date() else now
    return f"{t:%H:%M}"


class Child:
    """A supervised child process and its restart bookkeeping."""

    def __init__(self, name, cmd, log_path, proc=None, log=None):
        self.name, self.cmd, self.log_path, self.proc, self.log = name, cmd, log_path, proc, log
        self.restarts = 0
        self.retry_at = None
        self.gave_up = False


def _start(name, cmd, log_dir):
    log = open(log_dir / f"{name}.log", "a", encoding="utf-8")
    log.write(f"\n--- {datetime.now(IST):%Y-%m-%d %H:%M:%S} IST: {' '.join(cmd)}\n")
    log.flush()
    proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, creationflags=NEW_GROUP)
    return proc, log


def supervise(children, start, now, max_restarts=MAX_RESTARTS, backoff=5.0, say=print) -> None:
    """One supervision tick. A child that exited is reported with its exit code and log path, then
    restarted after a backoff (at most `max_restarts` times). `start(child)` -> (proc, log)."""
    for c in children:
        if c.gave_up:
            continue
        if c.retry_at is not None:
            if now >= c.retry_at:
                c.proc, c.log = start(c)
                c.retry_at = None
                say(f"{c.name} restarted (pid {c.proc.pid}, restart {c.restarts}/{max_restarts})")
            continue
        rc = c.proc.poll()
        if rc is None:
            continue
        say(f"{c.name} exited unexpectedly (rc {rc}); see the tail of {c.log_path}")
        if c.log:
            c.log.close()
        if c.restarts >= max_restarts:
            c.gave_up = True
            say(f"{c.name}: giving up after {max_restarts} restarts")
        else:
            c.restarts += 1
            c.retry_at = now + backoff * c.restarts


def any_alive(children) -> bool:
    return any(not c.gave_up and (c.retry_at is not None or c.proc.poll() is None) for c in children)


def _stop_children(children, grace: float = 150.0, say=print) -> None:
    # children exit on their own at until/STOP and the chat recorder then does a final full
    # pass, so give them time to finish before terminating
    t0 = time.monotonic()
    end = t0 + grace
    next_say = t0 + 10
    for c in children:
        c.retry_at = None  # no restarts while stopping
    while time.monotonic() < end:
        running = [c.name for c in children if not c.gave_up and c.proc.poll() is None]
        if not running:
            break
        if time.monotonic() >= next_say:
            say(f"waiting for {', '.join(running)} to finish... {time.monotonic() - t0:.0f} s")
            next_say += 10
        time.sleep(0.5)
    for c in children:
        if not c.gave_up and c.proc.poll() is None:
            c.proc.terminate()
    deadline = time.monotonic() + 10
    for c in children:
        if c.gave_up or c.proc is None:
            continue
        try:
            c.proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            c.proc.kill()
        if c.log:
            c.log.close()


def _run() -> int:
    now = datetime.now(IST)
    ap = argparse.ArgumentParser()
    ap.add_argument("--until", default="22:05", help="HH:MM IST")
    ap.add_argument("--since", default=None,
                    help="report start HH:MM IST (default: earliest record already in today's raw files, else now)")
    ap.add_argument("--raw", default="data/raw")
    ap.add_argument("--seminar", required=True, help="seminar name (picks data/rosters/<name>.csv)")
    ap.add_argument("--loop", type=float, default=60.0, help="dashboard refresh seconds")
    ap.add_argument("--stop-file", default="data/STOP")
    ap.add_argument("--email", action="store_true", help="email the final report")
    ap.add_argument("--no-email", action="store_true", help="never email the final report")
    ap.add_argument("--to", default=None, help="comma-separated recipients (overrides config)")
    ap.add_argument("--config", default="config.toml")
    ap.add_argument("--share", dest="share", action="store_true", default=True,
                    help="publish the dashboard via a Cloudflare quick tunnel (default)")
    ap.add_argument("--no-share", dest="share", action="store_false", help="no server, no tunnel")
    ap.add_argument("--share-port", type=int, default=8765)
    ap.add_argument("--share-after", type=float, default=60.0, help="minutes the link stays up after the stop")
    ap.add_argument("--cloudflared", default=None,
                    help="path to cloudflared (default: PATH, then %%USERPROFILE%%\\tools-bin)")
    args = ap.parse_args()
    args.python = sys.executable
    if args.since is None:
        args.since = default_since(Path(args.raw) / f"{now:%Y-%m-%d}", now)
        print(f"--since {args.since} (earliest record today, else now)")
    interrupted = threading.Event()
    # repeated Ctrl+C must never abort the shutdown or the final report
    signal.signal(signal.SIGINT, lambda *_: interrupted.set())

    stop = Path(args.stop_file)
    if stop.exists():
        stop.unlink()
        print(f"removed stale {stop}")
    hh, mm = map(int, args.until.split(":"))
    end = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    log_dir = Path(args.raw) / f"{now:%Y-%m-%d}" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    children: list[Child] = []
    for name, cmd in child_commands(args):
        proc, log = _start(name, cmd, log_dir)
        children.append(Child(name, cmd, log_dir / f"{name}.log", proc, log))
        print(f"started {name} (pid {proc.pid}) -> {log_dir / (name + '.log')}")
    share = Share()
    try:
        return _session(args, now, end, stop, log_dir, children, interrupted, share)
    finally:
        share.close()


def _session(args, now, end, stop, log_dir, children, interrupted, share) -> int:
    reason = "until time reached"
    if args.share:
        share.start(args, log_dir.parent, log_dir, interrupted)
    print(f"running until {end:%H:%M} IST; stop with stop_session.ps1 or Ctrl+C")
    while datetime.now(IST) < end:
        if interrupted.is_set():
            reason = "Ctrl+C"
            break
        if stop.exists():
            reason = "STOP file"
            break
        supervise(children, lambda c: _start(c.name, c.cmd, log_dir), time.monotonic())
        if not any_alive(children):
            reason = "all children exited"
            break
        time.sleep(1.0)
    print(f"stopping: {reason}")
    if reason == "Ctrl+C":  # every child honours the STOP file; further Ctrl+C is ignored
        stop.parent.mkdir(parents=True, exist_ok=True)
        stop.write_text("stop requested by session.py Ctrl+C\n")
        print("stop requested; letting the recorders finish (further Ctrl+C is ignored)")
    _stop_children(children)
    stopped_at = datetime.now(IST)
    # the STOP file that ended the session is consumed; a NEW one now closes the share
    try:
        stop.unlink()
    except OSError:
        pass

    print("writing final report (live_dashboard.py --final)")
    rc = 1
    try:
        with open(log_dir / "final.log", "a", encoding="utf-8") as log:
            rc = subprocess.run(final_command(args), stdout=log, stderr=subprocess.STDOUT,
                                creationflags=NEW_GROUP).returncode
    except Exception as e:
        print(f"final report could not run: {type(e).__name__}: {e}")
    if rc != 0:
        print(f"final report failed (exit {rc}); see {log_dir / 'final.log'}")
    if share.url:
        print(f"share link: {share.url}")
        interrupted.clear()  # Ctrl+C during the final report was ignored; a new one now closes the share
        _hold_share(args, share, log_dir, stop, interrupted, stopped_at)
    return 0


def _hold_share(args, share, log_dir, stop, interrupted, stopped_at) -> None:
    report = newest_report(Path(args.raw).parent / "reports" / log_dir.parent.name)
    if report:
        share.set_target(share.pointer, report)
    deadline = share_deadline(stopped_at, args.share_after)
    print(f"share link stays up until {deadline:%H:%M} IST (run stop_session.ps1 or Ctrl+C to close it early)")
    while datetime.now(IST) < deadline:
        if interrupted.is_set():
            print("Ctrl+C: closing share")
            break
        if stop.exists():
            print("STOP file: closing share")
            stop.unlink(missing_ok=True)
            break
        time.sleep(1.0)
    share.close()
    print("share link closed")


def main() -> int:
    try:
        return _run()
    except KeyboardInterrupt:  # only possible before the handler is installed
        print("stopped by Ctrl+C")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
