import csv
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_final", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

DATE = "2026-11-04"
T0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)  # 19:45 IST


def ts(sec):
    return (T0 + timedelta(seconds=sec)).isoformat()


def write_jsonl(path, recs):
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


@pytest.fixture
def raw(tmp_path):
    d = tmp_path / "data" / "raw" / DATE
    d.mkdir(parents=True)
    panel = []
    for i in range(6):
        items = ["Alice (Host), Video on, Audio unmuted", "# Bob, Video off, Audio muted"]
        if i < 3:
            items.append("Carol, Video on, Audio muted, Hand raised")
        panel.append({"ts": ts(i * 30), "status": "ok", "items": items, "expected": len(items)})
    write_jsonl(d / "panel.jsonl", panel)
    write_jsonl(d / "tiles.jsonl", [
        {"ts": ts(i * 5), "status": "ok", "tiles": ["Alice, Active speaker", "Bob"]} for i in range(10)])
    write_jsonl(d / "chat.jsonl", [
        {"ts": ts(20), "sender": "Bob", "text": "hello, \"world\"", "time": "19:46"},
        {"ts": ts(40), "sender": "Alice (Host)", "text": "=SUM(1,1)", "time": "19:47"}])
    return tmp_path / "data" / "raw"


def read_csv(path):
    raw_bytes = path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f))


def run(raw, *extra):
    return ld.main(["--final", "--date", DATE, "--since", "19:40", "--raw", str(raw), "--seminar", "Demo Seminar",
                    "--roster", str(raw.parent / "no-roster.csv"), *extra])


def test_final_writes_report_and_csvs(raw):
    assert run(raw) == 0
    out = raw.parent / "reports" / DATE
    page = (out / "report.html").read_text(encoding="utf-8")
    assert "location.reload" not in page and "<title>Demo Seminar · Seminar report 2026-11-04</title>" in page
    people = read_csv(out / "people.csv")
    assert people[0] == ["name", "devices", "first_seen", "last_seen", "present_min", "camera_min", "camera_pct",
                         "unmuted_min", "talk_min", "turns", "talk_share_pct", "raises", "hand_up_min",
                         "reactions", "chat_messages", "rooms", "counted_as", "zoom_names"]
    rows = {r[0]: r for r in people[1:]}
    assert set(rows) == {"Alice", "Bob", "Carol"}  # '# Bob' merged, role suffix dropped
    assert rows["Alice"][11] == "0" and rows["Carol"][11] == "1"
    assert rows["Alice"][14] == "1" and rows["Bob"][14] == "1" and rows["Carol"][14] == "0"
    assert float(rows["Alice"][8]) > 0 and rows["Bob"][8] == "0.0"
    chat = read_csv(out / "chat.csv")
    assert chat[0] == ["name", "time", "message"]
    assert chat[1] == ["Bob", "19:46", 'hello, "world"']
    assert chat[2][2] == "'=SUM(1,1)"  # formula neutralised
    events = read_csv(out / "events.csv")
    assert events[0] == ["time", "name", "event"]
    assert any(r[1] == "Carol" and r[2].startswith("left") for r in events[1:])


def test_email_without_credentials_exits_nonzero(raw, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ZT_GMAIL_USER", raising=False)
    monkeypatch.delenv("ZT_GMAIL_APP_PASSWORD", raising=False)
    cfg = tmp_path / "config.toml"
    cfg.write_text('[email]\nto = ["a@example.com"]\n', encoding="utf-8")
    assert run(raw, "--email", "--config", str(cfg)) == 1
    out = capsys.readouterr().out
    assert "ZT_GMAIL_USER" in out and "Traceback" not in out


def _capture(monkeypatch):
    import zt.emailer
    sent = {}
    monkeypatch.setattr(zt.emailer, "send_report",
                        lambda cfg, subject, body, attachments=(): sent.update(
                            to=cfg.to, subject=subject, body=body, att=[Path(a).name for a in attachments]))
    monkeypatch.setattr(ld, "_now", lambda: datetime(2026, 11, 4, 22, 7, tzinfo=ld.IST))
    return sent


_cfg_text = '[email]' + chr(10) + 'to = ["a@example.com"]' + chr(10)


def _cfg(tmp_path, extra=""):
    cfg = tmp_path / "config.toml"
    cfg.write_text(_cfg_text + extra, encoding="utf-8")
    return cfg


def test_dated_report_name():
    assert ld.dated_report_name(datetime(2026, 11, 4, 22, 7, tzinfo=ld.IST)) == "report-2026-11-04-2207.html"


def test_should_send_decision(tmp_path):
    missing = str(tmp_path / "nope.toml")
    assert ld.should_send(True, False, missing) is True
    assert ld.should_send(False, False, missing) is False
    off, auto = _cfg(tmp_path), tmp_path / "auto.toml"
    auto.write_text(_cfg_text + 'auto = true' + chr(10), encoding="utf-8")
    assert ld.should_send(False, False, str(off)) is False
    assert ld.should_send(False, False, str(auto)) is True
    assert ld.should_send(True, True, str(auto)) is False and ld.should_send(False, True, str(auto)) is False


def test_email_sends_only_dated_report(raw, tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    assert run(raw, "--email", "--config", str(_cfg(tmp_path))) == 0
    assert sent["to"] == ("a@example.com",)
    assert sent["subject"] == "[Seminar tracker] Seminar report 2026-11-04 22:07"
    assert sent["att"] == ["report-2026-11-04-2207-email.html", "report-2026-11-04-2207.xlsx"]
    assert "Full report attached: report-2026-11-04-2207-email.html" in sent["body"]
    out = raw.parent / "reports" / DATE
    assert (out / "report.html").exists() and (out / "people.csv").exists()
    assert (out / "report-2026-11-04-2207.html").exists()


def test_auto_sends_without_flag_and_no_email_blocks(raw, tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    cfg = _cfg(tmp_path, "auto = true" + chr(10))
    assert run(raw, "--no-email", "--config", str(cfg)) == 0 and not sent
    assert run(raw, "--config", str(cfg)) == 0 and sent["att"] == ["report-2026-11-04-2207-email.html", "report-2026-11-04-2207.xlsx"]


def test_missing_config_without_email_is_silent(raw, tmp_path, monkeypatch, capsys):
    sent = _capture(monkeypatch)
    assert run(raw, "--config", str(tmp_path / "none.toml")) == 0 and not sent
    assert "email" not in capsys.readouterr().out


def test_to_overrides_recipients(raw, tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    assert run(raw, "--email", "--to", "x@a.com, y@b.com", "--config", str(_cfg(tmp_path))) == 0
    assert sent["to"] == ("x@a.com", "y@b.com")


def test_test_email(tmp_path, monkeypatch, capsys):
    sent = _capture(monkeypatch)
    assert ld.main(["--test-email", "--config", str(_cfg(tmp_path)), "--to", "z@a.com"]) == 0
    assert sent["to"] == ("z@a.com",) and sent["att"] == [] and "setup works" in sent["body"]
    import zt.emailer

    def boom(*a, **k):
        raise zt.emailer.EmailError("no creds")
    monkeypatch.setattr(zt.emailer, "send_report", boom)
    assert ld.main(["--test-email", "--config", str(_cfg(tmp_path))]) == 1
    assert "no creds" in capsys.readouterr().out


def _xlsx_parts(path):
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(path.read_bytes()) if hasattr(path, "read_bytes") else io.BytesIO(path))
    return z


def test_final_writes_dated_xlsx_and_page_embeds_it(raw, tmp_path):
    import base64
    import re
    import xml.etree.ElementTree as ET
    out = tmp_path / "out"
    assert run(raw, "--out", str(out), "--no-email") == 0
    xs = list(out.glob("report-*.xlsx"))
    assert len(xs) == 1
    page = (out / "report.html").read_text(encoding="utf-8")
    assert "id=xl" in page and "Download Excel" in page
    emb = re.search(r"<script type=\"application/octet-stream\" id=xlsx>([^<]+)</script>", page).group(1)
    assert base64.b64decode(emb) == xs[0].read_bytes()
    z = _xlsx_parts(xs[0])
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    names = [s.get("name") for s in wb.find("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheets")]
    assert names == ["Summary", "Follow up", "Joins & leaves", "Left early", "People", "Activity", "Timeline", "Chat", "Events", "Notes"]
    sst = z.read("xl/sharedStrings.xml").decode("utf-8")
    assert "Alice (Host)" in sst and "=SUM(1,1)" in sst  # stored as text, not a formula
    for n in z.namelist():
        ET.fromstring(z.read(n))


def test_email_attaches_safe_html_and_xlsx(raw, tmp_path, monkeypatch):
    out = tmp_path / "out2"
    sent = {}
    import zt.emailer as em
    monkeypatch.setattr(em, "send_report", lambda cfg, subj, body, atts: sent.update(atts=atts))
    monkeypatch.setattr(ld, "_email_cfg", lambda config, to: type("E", (), {"subject_prefix": "[t]", "to": ("a@b.c",)})())
    assert run(raw, "--out", str(out), "--email") == 0
    assert [a.name for a in sent["atts"]] == [a.name for a in sorted(out.glob("report-*-email.html"))] + \
        [a.name for a in sorted(out.glob("report-*.xlsx"))]
    safe = sent["atts"][0].read_text(encoding="utf-8")
    for bad in ("atob(", "createObjectURL", "application/octet-stream", "Download Excel"):
        assert bad not in safe  # Gmail blocks HTML that rebuilds files in the browser
    full = next(p for p in out.glob("report-*.html") if not p.name.endswith("-email.html")).read_text(encoding="utf-8")
    assert "Download Excel" in full and "atob(" in full


def test_dated_report_name_uses_session_day_when_rebuilt_later():
    from datetime import date
    now = datetime(2026, 11, 9, 15, 21, tzinfo=ld.IST)
    assert ld.dated_report_name(now, date(2026, 11, 4)) == "report-2026-11-04-final.html"
    assert ld.dated_report_name(now, date(2026, 11, 9)) == "report-2026-11-09-1521.html"


def test_seminar_name_is_required(raw, capsys):
    with pytest.raises(SystemExit) as e:
        ld.main(["--final", "--date", DATE, "--raw", str(raw)])
    assert e.value.code == 2 and "--seminar is required" in capsys.readouterr().err
