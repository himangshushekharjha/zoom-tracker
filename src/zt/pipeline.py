"""Build the session report from stored data, and deliver it by email.

deliver() always tries to send something: the report, or a failure notice if
building the report crashed. If sending fails, it writes email_failed.txt.
"""
from __future__ import annotations

import html
import re
import traceback
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import Config
from .emailer import send_report
from .identity import load_roster, resolve
from .intervals import build_intervals
from .metrics import MetricsConfig, compute
from .report import Coverage, ReportMeta, render_html, write_csv
from .schema import ALL_ROOMS, Cycle, at_ist, fmt_ist, utcnow
from .scribe import fetch_scribe_csv, parse_scribe_csv
from .store import load_session


@dataclass
class ReportResult:
    session: str
    subject: str
    html: str
    csv_path: Path
    html_path: Path
    warnings: list[str]
    partial: bool
    people: int


def metrics_config(cfg: Config, session: str) -> MetricsConfig:
    return MetricsConfig(
        session_room=cfg.session_room,
        breakout_start=at_ist(session, cfg.breakout_start),
        breakout_end=at_ist(session, cfg.breakout_end),
        breakout_tolerance_s=cfg.breakout_tolerance_s,
        room_move_merge_s=cfg.room_move_merge_s,
        silent_min=cfg.silent_min,
    )


ROOM_LIST_LABEL = "all rooms (Breakout Rooms list)"


def _label(room: str) -> str:
    return ROOM_LIST_LABEL if room == ALL_ROOMS else room


def _missing(c: Cycle) -> int | None:
    """N - M for an ok cycle flagged "short: read M of N", else None."""
    if c.status != "ok" or not c.error.startswith("short:"):
        return None
    try:
        m, n = re.fullmatch(r"short: read (\d+) of (\d+)", c.error).groups()
    except AttributeError:
        return 0
    return max(int(n) - int(m), 0)


def coverage(cycles: list[Cycle], since: datetime) -> list[Coverage]:
    """Per observer stream; missing-panel and failed reads count only from `since` (session start)."""
    groups: dict[tuple[str, str], list[Cycle]] = defaultdict(list)
    for c in cycles:
        groups[(c.observer, c.room)].append(c)
    out = []
    for (observer, room), cs in sorted(groups.items()):
        ok = [c for c in cs if c.status == "ok"]
        short = [m for c in cs if c.start_ts >= since and (m := _missing(c)) is not None]
        out.append(Coverage(
            observer, _label(room),
            min((c.start_ts for c in ok), default=None),
            max((c.end_ts for c in ok), default=None),
            len(ok),
            sum(1 for c in cs if c.status == "no_window" and c.start_ts >= since),
            sum(1 for c in cs if c.status == "error" and c.start_ts >= since),
            len(short), max(short, default=0),
        ))
    return out


def build_report(cfg: Config, session: str, now=utcnow, fetch=fetch_scribe_csv) -> ReportResult:
    out_dir = cfg.data_dir / "reports" / session
    out_dir.mkdir(parents=True, exist_ok=True)
    cycles, samples = load_session(cfg.data_dir, session)
    warnings: list[str] = []

    scribe_rows = []
    if cfg.scribe_csv_url:
        try:
            scribe_rows, scribe_warnings = parse_scribe_csv(fetch(cfg.scribe_csv_url, out_dir / "scribe.csv"), session)
            warnings += scribe_warnings
        except Exception as e:
            warnings.append(f"Scribe data unavailable: {e}")
    else:
        warnings.append("Scribe form is not configured; discussion rooms have no scribe data.")

    intervals, gaps = build_intervals(
        cycles, samples, cfg.max_cycle_gap_s, cfg.turn_merge_cycles,
        window_start=at_ist(session, cfg.session_start), window_end=at_ist(session, cfg.stop_sampling))
    roster = load_roster(cfg.roster_csv)
    identities = resolve({s.name for s in samples}, roster)
    if scribe_rows and identities and not any(i.id for i in identities.values()):
        warnings.append("Scribe rows use IDs, but no observed display name contains an ID (\"Name – ID\"), so "
                        "scribe marks could not be matched to observed people; they appear as separate (ID n) rows.")
    people = compute(intervals, samples, identities, scribe_rows, roster, metrics_config(cfg, session))

    cov = coverage(cycles, at_ist(session, cfg.session_start))
    if not cycles:
        warnings.insert(0, "No observer data was recorded for this session.")
    for c in cov:
        window = "Breakout Rooms list" if c.room == ROOM_LIST_LABEL else "Participants panel"
        if c.no_window:
            warnings.append(f"Observer {c.observer} ({c.room}): {window} not found in {c.no_window} reads.")
        if c.errors:
            warnings.append(f"Observer {c.observer} ({c.room}): {c.errors} reads failed.")
        if c.short:
            warnings.append(f"Observer {c.observer} ({c.room}): read fewer rows than the Participants header in "
                            f"{c.short} reads (up to {c.max_missing} people missing per read); "
                            "people outside the visible list are undercounted.")
    for g in gaps:
        warnings.append(f"Observer {g.observer} ({_label(g.room)}) has no data from {fmt_ist(g.start)} to "
                        f"{fmt_ist(g.end)} IST; presence then is unknown, not absent.")
    panel_rooms = {c.room for c in cycles if c.room != ALL_ROOMS}
    unreadable = sorted(panel_rooms - {s.room for s in samples if s.speaking != "unknown"})
    if unreadable:
        warnings.append(f"Speaking state was not readable in: {', '.join(unreadable)}; talk time shows n/a.")

    partial = not cycles or bool(gaps) or any(c.no_window or c.errors or c.short for c in cov)
    page = render_html(people, ReportMeta(session, cfg.session_room, now(), cov, warnings))
    csv_path, html_path = out_dir / "report.csv", out_dir / "report.html"
    write_csv(people, cfg.session_room, csv_path)
    html_path.write_text(page, encoding="utf-8")
    subject = f"{session}: {len(people)} participants" + (" (partial data)" if partial else "")
    return ReportResult(session, subject, page, csv_path, html_path, warnings, partial, len(people))


def deliver(cfg: Config, session: str, sender=send_report, now=utcnow, fetch=fetch_scribe_csv, log=print) -> bool:
    out_dir = cfg.data_dir / "reports" / session
    try:
        result = build_report(cfg, session, now=now, fetch=fetch)
        subject, body, attachments = result.subject, result.html, [result.csv_path]
    except Exception:
        tb = traceback.format_exc()
        log(tb)
        subject = f"{session}: report FAILED"
        body = ("<p>The report could not be built. Raw data is kept on the observer laptop; "
                "re-run <code>zt report --session " + html.escape(session) + "</code> after fixing.</p>"
                "<pre>" + html.escape(tb) + "</pre>")
        attachments = []
    try:
        sender(cfg.email, subject, body, attachments)
    except Exception as e:  # never crash on send; keep the report on disk and say so
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "email_failed.txt").write_text(f"{now().isoformat()} {e}\n", encoding="utf-8")
        log(f"email failed: {e}")
        return False
    log(f"report emailed: {subject}")
    return True
