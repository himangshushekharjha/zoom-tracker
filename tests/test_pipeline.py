from dataclasses import replace

from factories import SESSION, Outbox, cyc, make_cfg, t, timeline

from zt import pipeline
from zt.store import SessionStore

SCRIBE = ("Timestamp,Session date,Room number,Your ID,IDs present,IDs who spoke,IDs with camera on\n"
          "x,2026-11-04,4,4,4,4,\n")


def fake_fetch(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(SCRIBE, encoding="utf-8")
    return dest


def record(cfg, observer, cycles, samples):
    store = SessionStore(cfg.data_dir, SESSION, observer)
    by_cycle = {}
    for s in samples:
        by_cycle.setdefault(s.cycle, []).append(s)
    for c in cycles:
        store.append_cycle(c, by_cycle.get(c.cycle, []))


def test_end_to_end_report_and_email(tmp_path):
    cfg = make_cfg(tmp_path)
    c1, s1 = timeline({"Asha Rao – 5": "PCCS", "Ravi": "PPPP"}, period_s=60, first_cycle=1)
    c2, s2 = timeline({"Asha Rao – 5": "PP"}, period_s=60, offset_s=400, first_cycle=5)  # hole 19:03:02-19:06:40
    before_start = cyc(0, -120, status="no_window")  # 18:58, Zoom not joined yet: normal
    record(cfg, "laptop-1", [before_start] + c1 + c2, s1 + s2)
    out = Outbox()
    assert pipeline.deliver(cfg, SESSION, sender=out, fetch=fake_fetch, now=lambda: t(3600), log=lambda m: None)
    subject, html, attachments = out.sent[0]
    assert subject == "2026-11-04: 3 participants (partial data)"
    assert "Asha Rao" in html and "has no data from 19:03:02 to 19:06:40" in html
    assert "not found" not in html
    assert attachments[0].name == "report.csv" and attachments[0].exists()
    assert (cfg.data_dir / "reports" / SESSION / "report.html").exists()


def test_no_data_still_emails_partial(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    out = Outbox()
    assert pipeline.deliver(cfg, SESSION, sender=out, now=lambda: t(0), log=lambda m: None)
    subject, html, _ = out.sent[0]
    assert subject == "2026-11-04: 0 participants (partial data)"
    assert "No observer data" in html and "Scribe form is not configured" in html


def test_panel_missing_during_session_is_warned(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    c, s = timeline({"A - 1": "PP"}, period_s=60)
    record(cfg, "laptop-1", c + [cyc(2, 200, status="no_window")], s)
    result = pipeline.build_report(cfg, SESSION, now=lambda: t(0))
    assert result.partial
    assert any("not found in 1 reads" in w for w in result.warnings)


def test_scribe_fetch_failure_is_a_warning(tmp_path):
    cfg = make_cfg(tmp_path)

    def broken(url, dest):
        raise OSError("network down")

    result = pipeline.build_report(cfg, SESSION, now=lambda: t(0), fetch=broken)
    assert any("Scribe data unavailable: network down" in w for w in result.warnings)


def test_build_failure_sends_failure_email(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, scribe_url="")

    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(pipeline, "build_report", boom)
    out = Outbox()
    assert pipeline.deliver(cfg, SESSION, sender=out, log=lambda m: None)
    assert out.sent[0][0] == "2026-11-04: report FAILED" and "kaboom" in out.sent[0][1]


def test_email_failure_is_recorded(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    assert not pipeline.deliver(cfg, SESSION, sender=Outbox(fail=True), now=lambda: t(0), log=lambda m: None)
    text = (cfg.data_dir / "reports" / SESSION / "email_failed.txt").read_text(encoding="utf-8")
    assert "smtp down" in text


def test_short_reads_are_counted_and_warned(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    c, s = timeline({"A - 1": "PPP"}, period_s=60)
    c = [replace(x, error="short: read 18 of 67") if x.cycle < 2 else x for x in c]
    record(cfg, "laptop-1", c, s)
    cov = pipeline.coverage(c, t(-1000))
    assert (cov[0].short, cov[0].max_missing) == (2, 49)
    result = pipeline.build_report(cfg, SESSION, now=lambda: t(0))
    assert result.partial
    assert ("Observer laptop-1 (session): read fewer rows than the Participants header in 2 reads "
            "(up to 49 people missing per read); people outside the visible list are undercounted.") in result.warnings
    assert "Short reads" in result.html and "Max missing" in result.html


def test_short_reads_before_session_start_are_ignored(tmp_path):
    c, _ = timeline({"A - 1": "P"})
    c = [replace(c[0], error="short: read 1 of 9")]
    assert pipeline.coverage(c, t(100))[0].short == 0


def test_outage_at_window_edges_is_warned(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")
    c, s = timeline({"A - 1": "PP"}, period_s=60, offset_s=1800, first_cycle=1)
    record(cfg, "laptop-1", [cyc(0, 300, status="no_window")] + c, s)
    result = pipeline.build_report(cfg, SESSION, now=lambda: t(0))
    assert result.partial
    assert any("has no data from 19:00:00 to 19:30:00" in w for w in result.warnings)
    assert any("has no data from 19:31:02 to 22:00:00" in w for w in result.warnings)


SCRIBE_WARNING = ("Scribe rows use IDs, but no observed display name contains an ID (\"Name – ID\"), so scribe "
                  "marks could not be matched to observed people; they appear as separate (ID n) rows.")


def test_scribe_ids_without_observed_ids_warn(tmp_path):
    cfg = make_cfg(tmp_path)
    c, s = timeline({"Ravi": "PP"}, period_s=60)
    record(cfg, "laptop-1", c, s)
    result = pipeline.build_report(cfg, SESSION, now=lambda: t(0), fetch=fake_fetch)
    assert SCRIBE_WARNING in result.warnings


def test_no_scribe_id_warning_when_names_carry_ids(tmp_path):
    cfg = make_cfg(tmp_path)
    c, s = timeline({"Asha Rao – 5": "PP"}, period_s=60)
    record(cfg, "laptop-1", c, s)
    result = pipeline.build_report(cfg, SESSION, now=lambda: t(0), fetch=fake_fetch)
    assert SCRIBE_WARNING not in result.warnings


def test_unexpected_send_exception_is_recorded_not_raised(tmp_path):
    cfg = make_cfg(tmp_path, scribe_url="")

    def exploding(email_cfg, subject, html, attachments):
        raise OSError("connection reset")

    assert not pipeline.deliver(cfg, SESSION, sender=exploding, now=lambda: t(0), log=lambda m: None)
    text = (cfg.data_dir / "reports" / SESSION / "email_failed.txt").read_text(encoding="utf-8")
    assert "connection reset" in text
