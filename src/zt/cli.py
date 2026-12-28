"""Command line: zt [--config config.toml] run | sample | report."""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from dataclasses import replace
from datetime import time as dtime

from .config import Config, ConfigError, load_config
from .pipeline import build_report, deliver
from .sampler import Stream, run_streams
from .schema import ALL_ROOMS, at_ist, session_id, utcnow
from .store import SessionStore


def make_reader(cfg: Config):
    backend = cfg.reader.get("backend", "uia")
    if backend != "uia":
        raise ValueError(f"unknown reader backend {backend!r}")
    from .uia_reader import UiaReader  # Windows-only; needs the [windows] extra (Task 12)

    return UiaReader.from_config(cfg.reader)


def make_rooms_reader(cfg: Config):
    from .uia_reader import UiaRoomsReader  # Windows-only (Task 13)

    return UiaRoomsReader.from_config(cfg.rooms)


def _deliver(cfg, session, sender, log) -> bool:
    return deliver(cfg, session, log=log, **({"sender": sender} if sender else {}))


def _streams(cfg: Config, session: str, reader_factory, rooms_reader_factory, log) -> list[Stream]:
    """Panel stream always; room-list stream when [rooms] enabled. A reader that cannot
    start is logged and skipped so the other stream still runs."""
    specs = [(reader_factory, cfg.observer, cfg.room, cfg.sample_interval_s)]
    if cfg.rooms.get("enabled"):
        specs.append((rooms_reader_factory, cfg.observer + str(cfg.rooms.get("observer_suffix", "-rooms")),
                      ALL_ROOMS, float(cfg.rooms.get("sample_interval_s", 15))))
    streams = []
    for factory, observer, room, interval in specs:
        try:
            streams.append(Stream(factory(cfg), SessionStore(cfg.data_dir, session, observer), room, interval))
        except Exception:
            log(f"cannot start reader for {observer}:\n{traceback.format_exc()}")
    return streams


def cmd_run(cfg: Config, clock=utcnow, sleep=time.sleep, reader_factory=make_reader,
            rooms_reader_factory=make_rooms_reader, sender=None, log=print) -> int:
    session = session_id(clock())
    try:
        streams = _streams(cfg, session, reader_factory, rooms_reader_factory, log)
        if streams:
            stats = run_streams(streams, at_ist(session, cfg.stop_sampling), clock, sleep, log)
            log(f"sampling done: {stats}")
    except Exception:
        log("sampler stopped with an error; the report will still be sent:\n" + traceback.format_exc())
    wait = (at_ist(session, cfg.report_at) - clock()).total_seconds()
    if wait > 0:
        sleep(wait)
    return 0 if _deliver(cfg, session, sender, log) else 1


def cmd_sample(cfg: Config, room: str | None = None, until: dtime | None = None, clock=utcnow, sleep=time.sleep,
               reader_factory=make_reader, rooms_reader_factory=make_rooms_reader, log=print) -> int:
    session = session_id(clock())
    if room:
        cfg = replace(cfg, room=room)
    streams = _streams(cfg, session, reader_factory, rooms_reader_factory, log)
    stats = run_streams(streams, at_ist(session, until or cfg.stop_sampling), clock, sleep, log)
    log(f"sampling done: {stats}; data in {cfg.data_dir / 'sessions' / session}")
    return 0


def cmd_report(cfg: Config, session: str | None = None, email: bool = True, clock=utcnow, sender=None,
               log=print) -> int:
    session = session or session_id(clock())
    if email:
        return 0 if _deliver(cfg, session, sender, log) else 1
    result = build_report(cfg, session)
    log(f"{result.subject}\n{result.html_path}\n{result.csv_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")  # never crash logging a non-ASCII name
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="zt", description="Zoom seminar participation tracker")
    parser.add_argument("--config", default="config.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="sample until stop_sampling, then build and email the report")
    sp = sub.add_parser("sample", help="sample only (e.g. a team member in a discussion room)")
    sp.add_argument("--room", help="room label, e.g. room-7 (default: config room)")
    sp.add_argument("--until", help="HH:MM IST (default: schedule.stop_sampling)")
    rp = sub.add_parser("report", help="build (and email) the report for a session")
    rp.add_argument("--session", help="YYYY-MM-DD IST (default: today)")
    rp.add_argument("--no-email", action="store_true")
    ip = sub.add_parser("import-raw", help="import tools/record_raw.py output for a session")
    ip.add_argument("--session", required=True, help="YYYY-MM-DD (IST)")
    ip.add_argument("--raw-dir", default=None, help="default: <data_dir>/raw/<session>")
    ip.add_argument("--with-rooms", action="store_true",
                    help="also import rooms.jsonl (Breakout Rooms stream; off until its parsing is verified)")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if args.command == "run":
        return cmd_run(cfg)
    if args.command == "sample":
        return cmd_sample(cfg, room=args.room, until=dtime.fromisoformat(args.until) if args.until else None)
    if args.command == "import-raw":
        from .importer import import_raw
        from .rooms_parser import RoomPatterns
        from .row_parser import RowPatterns

        raw_dir = args.raw_dir or (cfg.data_dir / "raw" / args.session)
        panel_n, rooms_n = import_raw(raw_dir, cfg.data_dir, args.session, cfg.observer, cfg.room,
                                      RowPatterns.from_config(cfg.reader.get("patterns")),
                                      RoomPatterns.from_config(cfg.rooms),
                                      str(cfg.rooms.get("observer_suffix", "-rooms")),
                                      include_rooms=args.with_rooms)
        print(f"imported {panel_n} panel reads and {rooms_n} room-list reads for {args.session}")
        return 0
    return cmd_report(cfg, args.session, email=not args.no_email)
