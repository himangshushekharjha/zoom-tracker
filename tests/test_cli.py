from datetime import time

from factories import SESSION, FakeClock, Outbox, ScriptedReader, make_cfg

from zt import cli
from zt.schema import RowState, at_ist
from zt.store import load_session


def test_run_samples_then_waits_and_emails(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    clock = FakeClock(at_ist(SESSION, time(21, 59, 45)))
    reader = ScriptedReader(clock, [[RowState("Asha - 5", mic="off", camera="on", speaking="no")]])
    out = Outbox()
    code = cli.cmd_run(cfg, clock=clock, sleep=clock.sleep, reader_factory=lambda c: reader,
                       sender=out, log=lambda m: None)
    assert code == 0
    assert clock.now >= at_ist(SESSION, cfg.report_at)
    cycles, samples = load_session(cfg.data_dir, SESSION)
    assert len(cycles) == 3 and {s.name for s in samples} == {"Asha - 5"}
    assert out.sent[0][0] == "2026-11-04: 1 participants"


def test_run_with_room_list_records_both_streams(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="", extra="[rooms]\nenabled = true\nsample_interval_s = 15\n")
    clock = FakeClock(at_ist(SESSION, time(21, 59, 30)))
    panel = ScriptedReader(clock, [[RowState("Ravi", mic="off", camera="off", speaking="no")]])
    rooms = ScriptedReader(clock, [[RowState("Asha - 5", room="room-7"), RowState("Ravi", room="session")]])
    out = Outbox()
    assert cli.cmd_run(cfg, clock=clock, sleep=clock.sleep, reader_factory=lambda c: panel,
                       rooms_reader_factory=lambda c: rooms, sender=out, log=lambda m: None) == 0
    cycles, samples = load_session(cfg.data_dir, SESSION)
    assert {c.observer for c in cycles} == {"laptop-1", "laptop-1-rooms"}
    assert ("Asha - 5", "room-7") in {(s.name, s.room) for s in samples}
    subject, html, _ = out.sent[0]
    assert subject == "2026-11-04: 2 participants"
    assert "room-7" in html and "Speaking state was not readable" not in html


def test_run_still_emails_when_reader_cannot_start(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    clock = FakeClock(at_ist(SESSION, time(18, 55)))

    def no_reader(c):
        raise ImportError("uiautomation missing")

    out, logs = Outbox(), []
    assert cli.cmd_run(cfg, clock=clock, sleep=clock.sleep, reader_factory=no_reader, sender=out, log=logs.append) == 0
    assert "partial data" in out.sent[0][0]
    assert any("uiautomation missing" in m for m in logs)


def test_report_without_email_writes_files(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    assert cli.cmd_report(cfg, SESSION, email=False, log=lambda m: None) == 0
    assert (cfg.data_dir / "reports" / SESSION / "report.csv").exists()


def test_main_reports_config_errors(tmp_path, capsys):
    bad = tmp_path / "config.toml"
    bad.write_text("[email]\nto = []\n", encoding="utf-8")
    assert cli.main(["--config", str(bad), "report", "--no-email"]) == 2
    assert "config error" in capsys.readouterr().err


def _raw_files(tmp_path):
    import json

    make_cfg(tmp_path)
    raw = tmp_path / "data" / "raw" / SESSION
    raw.mkdir(parents=True)
    (raw / "panel.jsonl").write_text(json.dumps({"status": "no_list", "ts": "2026-11-04T13:20:00.000+00:00"}) + "\n")
    (raw / "rooms.jsonl").write_text(json.dumps({"status": "no_list", "ts": "2026-11-04T15:50:00.000+00:00"}) + "\n")
    return str(tmp_path / "config.toml")


def test_import_raw_with_rooms_flag(tmp_path, capsys):
    cfg_path = _raw_files(tmp_path)
    assert cli.main(["--config", cfg_path, "import-raw", "--session", SESSION, "--with-rooms"]) == 0
    assert "1 panel reads and 1 room-list reads" in capsys.readouterr().out


def test_import_raw_skips_rooms_by_default(tmp_path, capsys):
    cfg_path = _raw_files(tmp_path)
    assert cli.main(["--config", cfg_path, "import-raw", "--session", SESSION]) == 0
    assert "1 panel reads and 0 room-list reads" in capsys.readouterr().out
