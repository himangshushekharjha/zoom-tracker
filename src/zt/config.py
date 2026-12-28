"""Load config.toml. Relative paths resolve against the config file's folder.
Schedule times are IST wall-clock HH:MM on the session date (no midnight crossing)."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import time
from pathlib import Path


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class EmailConfig:
    to: tuple[str, ...]
    subject_prefix: str = "[Seminar tracker]"
    host: str = "smtp.gmail.com"
    port: int = 465
    auto: bool = False


@dataclass(frozen=True)
class Config:
    data_dir: Path
    observer: str
    room: str
    session_room: str
    sample_interval_s: float
    max_cycle_gap_s: float
    turn_merge_cycles: int
    room_move_merge_s: float
    silent_min: float
    roster_csv: Path | None
    session_start: time
    breakout_start: time
    breakout_end: time
    breakout_tolerance_s: float
    stop_sampling: time
    report_at: time
    scribe_csv_url: str
    email: EmailConfig
    reader: dict
    rooms: dict


def load_config(path: Path | str) -> Config:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    base = path.parent
    sched = raw.get("schedule", {})
    email = raw.get("email", {})
    scribe = raw.get("scribe", {})

    def resolve(value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else base / p

    def hhmm(key: str, default: str) -> time:
        try:
            return time.fromisoformat(sched.get(key, default))
        except (TypeError, ValueError) as e:
            raise ConfigError(f"schedule.{key} must be HH:MM (24-hour IST)") from e

    to = email.get("to") or []
    if isinstance(to, str):
        to = [to]
    try:
        cfg = Config(
            data_dir=resolve(raw.get("data_dir", "data")),
            observer=str(raw.get("observer", "laptop-1")),
            room=str(raw.get("room", "session")),
            session_room=str(raw.get("session_room", "session")),
            sample_interval_s=float(raw.get("sample_interval_s", 5)),
            max_cycle_gap_s=float(raw.get("max_cycle_gap_s", 60)),
            turn_merge_cycles=int(raw.get("turn_merge_cycles", 1)),
            room_move_merge_s=float(raw.get("room_move_merge_s", 120)),
            silent_min=float(raw.get("silent_min", 10)),
            roster_csv=resolve(raw["roster_csv"]) if raw.get("roster_csv") else None,
            session_start=hhmm("session_start", "19:00"),
            breakout_start=hhmm("breakout_start", "21:15"),
            breakout_end=hhmm("breakout_end", "22:00"),
            breakout_tolerance_s=float(sched.get("breakout_tolerance_s", 600)),
            stop_sampling=hhmm("stop_sampling", "22:00"),
            report_at=hhmm("report_at", "22:10"),
            scribe_csv_url=str(scribe.get("csv_url", "")),
            email=EmailConfig(
                to=tuple(str(x) for x in to),
                subject_prefix=str(email.get("subject_prefix", "[Seminar tracker]")),
                auto=bool(email.get("auto", False)),
            ),
            reader=dict(raw.get("reader", {})),
            rooms=dict(raw.get("rooms", {})),
        )
    except (TypeError, ValueError) as e:
        if isinstance(e, ConfigError):
            raise
        raise ConfigError(f"bad value in {path}: {e}") from e
    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    if cfg.sample_interval_s <= 0:
        raise ConfigError("sample_interval_s must be > 0")
    if cfg.max_cycle_gap_s < cfg.sample_interval_s:
        raise ConfigError("max_cycle_gap_s must be >= sample_interval_s")
    if not (cfg.session_start < cfg.breakout_start < cfg.breakout_end):
        raise ConfigError("schedule must satisfy session_start < breakout_start < breakout_end")
    if not (cfg.session_start < cfg.stop_sampling <= cfg.report_at):
        raise ConfigError("schedule must satisfy session_start < stop_sampling <= report_at")
    if not cfg.email.to:
        raise ConfigError("email.to must list at least one recipient")
