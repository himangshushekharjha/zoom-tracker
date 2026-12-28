"""Test data builders shared by the test modules (import as `from factories import ...`)."""
from datetime import datetime, timedelta, timezone

from zt.schema import Cycle, Sample

SESSION = "2026-11-04"
T0 = datetime(2026, 11, 4, 13, 30, tzinfo=timezone.utc)  # 19:00 IST

# One letter per cycle: (mic, camera, speaking), or None for "not in the list".
CODES = {
    "P": ("off", "off", "no"),    # present, muted, camera off
    "C": ("off", "on", "no"),     # camera on
    "U": ("on", "off", "no"),     # unmuted, not speaking
    "S": ("on", "off", "yes"),    # unmuted and speaking
    "?": ("unknown", "unknown", "unknown"),
    "_": None,
}


def t(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def cyc(n, start_s, dur_s=2, observer="laptop-1", room="session", status="ok", rows=0):
    return Cycle(SESSION, observer, room, n, t(start_s), t(start_s + dur_s), rows, status, "")


def smp(n, start_s, name, mic="off", camera="off", speaking="no", observer="laptop-1", room="session"):
    return Sample(SESSION, observer, room, n, t(start_s), name, mic, camera, speaking)


def timeline(codes_by_name, period_s=5, dur_s=2, observer="laptop-1", room="session", offset_s=0, first_cycle=0):
    """{"Asha - 5": "PPC_S"} -> (cycles, samples); one ok cycle per letter position."""
    n = max(len(v) for v in codes_by_name.values())
    cycles, samples = [], []
    for i in range(n):
        start = offset_s + i * period_s
        k = first_cycle + i
        cycles.append(cyc(k, start, dur_s, observer, room))
        for name, codes in codes_by_name.items():
            state = CODES[codes[i]] if i < len(codes) else None
            if state is None:
                continue
            mic, camera, speaking = state
            samples.append(smp(k, start, name, mic, camera, speaking, observer, room))
    return cycles, samples


class FakeClock:
    """Callable clock; sleep() advances it and records the duration."""

    def __init__(self, start):
        self.now = start
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += timedelta(seconds=seconds)


class ScriptedReader:
    """Each read advances the clock by read_s, then returns (or raises) the next
    script item; the last item repeats forever."""

    def __init__(self, clock, script, read_s=1.0):
        self.clock, self.script, self.read_s, self.calls = clock, list(script), read_s, 0

    def read(self):
        self.clock.now += timedelta(seconds=self.read_s)
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return list(item)


def make_cfg(tmp_path, scribe_url="https://example.invalid/pub?output=csv", extra=""):
    from zt.config import load_config

    path = tmp_path / "config.toml"
    path.write_text(
        f'data_dir = "data"\n\n[scribe]\ncsv_url = "{scribe_url}"\n\n[email]\nto = ["team@example.com"]\n\n{extra}',
        encoding="utf-8",
    )
    return load_config(path)


class Outbox:
    """Stands in for emailer.send_report(email_cfg, subject, html, attachments)."""

    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def __call__(self, email_cfg, subject, html, attachments):
        from zt.emailer import EmailError

        if self.fail:
            raise EmailError("smtp down")
        self.sent.append((subject, html, list(attachments)))
