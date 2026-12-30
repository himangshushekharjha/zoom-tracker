from datetime import datetime, timedelta, timezone

from tests.test_tools_stop import load

chat = load("record_chat")
IST = timezone(timedelta(hours=5, minutes=30))


def test_parse_row_basic():
    m = chat.parse_row("Asha Rao, , Goal: finish module 3, 19:41, ")
    assert m == {"sender": "Asha Rao", "time": "19:41", "text": "Goal: finish module 3"}


def test_parse_row_multiline_text():
    m = chat.parse_row("Asha, , line one\r\nline two, with comma, 20:05, ")
    assert m["sender"] == "Asha"
    assert m["time"] == "20:05"
    assert m["text"] == "line one\nline two, with comma"


def test_parse_row_missing_time():
    m = chat.parse_row("Asha, , hello there, ")
    assert m == {"sender": "Asha", "time": "", "text": "hello there"}


def test_parse_row_unparseable():
    assert chat.parse_row("") is None
    assert chat.parse_row("garbage") is None


def test_fill_times_carry_forward():
    msgs = [
        {"sender": "A", "time": "19:41", "text": "x"},
        {"sender": "B", "time": "", "text": "y"},
        {"sender": "C", "time": "19:43", "text": "z"},
        {"sender": "D", "time": "", "text": "w"},
    ]
    out, last = chat.fill_times(msgs, None)
    assert [m["time"] for m in out] == ["19:41", "19:41", "19:43", "19:43"]
    assert "time_inferred" not in out[0] and "time_inferred" not in out[2]
    assert out[1]["time_inferred"] is True and out[3]["time_inferred"] is True
    assert last == "19:43"


def test_fill_times_uses_previous_page_and_unknown():
    out, _ = chat.fill_times([{"sender": "A", "time": "", "text": "x"}], "18:00")
    assert out[0]["time"] == "18:00" and out[0]["time_inferred"] is True
    out, last = chat.fill_times([{"sender": "A", "time": "", "text": "x"}], None)
    assert out[0]["time"] == "" and out[0]["time_inferred"] is True and last is None


def test_sink_dedupes_inferred_regardless_of_time(tmp_path):
    s = chat.Sink(tmp_path / "chat.jsonl")
    m1 = {"sender": "A", "time": "19:41", "text": "x", "time_inferred": True}
    m2 = {"sender": "A", "time": "19:50", "text": "x", "time_inferred": True}
    assert s.add([m1]) == 1
    assert s.add([m2]) == 0
    assert chat.Sink(tmp_path / "chat.jsonl").add([m2]) == 0


def _plan(**kw):
    base = dict(now=datetime(2026, 11, 5, 20, 0, tzinfo=IST), end=datetime(2026, 11, 5, 22, 5, tzinfo=IST),
                stop=False, last_pass=None, interval=1200)
    base.update(kw)
    return chat.plan_step(**base)


def test_plan_first_iteration_does_start_pass():
    assert _plan() == ["pass"]


def test_plan_waits_between_passes():
    now = datetime(2026, 11, 5, 20, 0, tzinfo=IST)
    assert _plan(last_pass=now - timedelta(seconds=600)) == ["sleep"]
    assert _plan(last_pass=now - timedelta(seconds=1200)) == ["pass"]


def test_plan_stop_file_does_final_pass_then_exit():
    now = datetime(2026, 11, 5, 20, 0, tzinfo=IST)
    r = _plan(stop=True, last_pass=now)
    assert r == ["final_pass", "exit"]


def test_plan_until_does_final_pass_then_exit():
    late = datetime(2026, 11, 5, 22, 5, tzinfo=IST)
    assert _plan(now=late, last_pass=late - timedelta(seconds=5)) == ["final_pass", "exit"]


def test_interrupt_actions_include_final_pass():
    assert chat.interrupt_actions() == ["final_pass", "exit"]


def test_session_dir_is_used_as_given(tmp_path, monkeypatch):
    folder, stop, sinks = tmp_path / "2026-01-07-1940-demo-seminar", tmp_path / "STOP", []
    stop.write_text("")
    monkeypatch.setattr(chat, "_safe_pass", lambda sink, label: sinks.append(sink.path))
    monkeypatch.setattr("sys.argv", ["record_chat.py", "--session-dir", str(folder), "--stop-file", str(stop),
                                     "--until", "2000-01-01T00:00:00+05:30"])
    assert chat.main() == 0
    assert sinks == [folder / "chat.jsonl"] and folder.is_dir()


def test_a_past_stop_time_without_session_dir_stops_at_once(tmp_path, monkeypatch):
    passes = []

    def sleep(seconds):
        raise RuntimeError("still recording")

    monkeypatch.setattr(chat, "_safe_pass", lambda sink, label: passes.append(label))
    monkeypatch.setattr(chat.time, "sleep", sleep)
    monkeypatch.setattr("sys.argv", ["record_chat.py", "--until", "00:00", "--out", str(tmp_path),
                                     "--stop-file", str(tmp_path / "STOP")])
    assert chat.main() == 0
    assert passes == ["final pass"]


def test_default_interval_is_20_minutes():
    assert chat.DEFAULT_INTERVAL == 1200


def test_session_passes_chat_interval():
    from argparse import Namespace
    s = load("session")
    args = Namespace(seminar="Demo Seminar", until="22:05", since="19:40", stop_file="data/STOP", python="py.exe",
                     raw="data/raw", loop=60.0, session_id="2026-01-07-1940-demo-seminar")
    by = dict(s.child_commands(args))
    c = by["record_chat"]
    assert c[c.index("--interval") + 1] == "1200"
    assert "--interval" not in by["record_raw"]


class FakeChat:
    """Rows 0..n-1 shown `view` at a time; the wheel moves one row; a slow render shows stale rows."""
    def __init__(self, n, view=3, stale_once_at=None):
        self.n, self.view, self.off, self.stale_at, self.stale_done = n, view, 0, stale_once_at, False

    def sig(self):
        return tuple(range(self.off, self.off + self.view))

    def scroll(self):
        if self.off == self.stale_at and not self.stale_done:
            self.stale_done = True          # the re-render lags: the first wait sees no change
            self.lag = 1
            return
        self.off = min(self.n - self.view, self.off + 1)

    def wait(self, before):
        if getattr(self, "lag", 0):          # the page finally re-renders after the timeout
            self.lag = 0
            self.off = min(self.n - self.view, self.off + 1)
            return self.sig()
        return self.sig()


def run_walk(fake):
    got = []
    chat.walk_pages(fake.sig, lambda: list(fake.sig()), fake.scroll, lambda p: got.extend(p) or 0, fake.wait)
    return set(got)


def test_walk_pages_reaches_the_bottom():
    assert run_walk(FakeChat(20)) == set(range(20))


def test_walk_pages_survives_one_stale_page():
    fake = FakeChat(20, stale_once_at=7)
    assert run_walk(fake) == set(range(20))   # a single unchanged page must not end the walk


def test_walk_pages_needs_two_unchanged_pages():
    calls = []
    sigs = iter(["a", "b", "b", "b"])
    cur = {"s": next(sigs)}

    def wait(before):
        calls.append(before)
        cur["s"] = next(sigs)
        return cur["s"]
    chat.walk_pages(lambda: cur["s"], lambda: [], lambda: None, lambda p: 0, wait)
    assert calls == ["a", "b", "b"]            # stops on the second repeat of "b", not the first


def test_bottom_page_drops_rows_with_unknowable_time():
    page = [{"sender": "A", "time": "", "text": "x"}, {"sender": "B", "time": "20:01", "text": "y"},
            {"sender": "C", "time": "", "text": "z"}]
    out = chat.bottom_page(page)
    assert [m["sender"] for m in out] == ["B", "C"] and out[1]["time"] == "20:01"


def test_half_an_emoji_is_written_once(tmp_path):
    message = {"sender": "Asha \ud83d", "time": "19:41", "text": "hi \ude00"}
    s = chat.Sink(tmp_path / "chat.jsonl")
    assert s.add([message]) == 1 and s.add([message]) == 0
    assert chat.Sink(tmp_path / "chat.jsonl").add([message]) == 0  # nor again after a restart
    line = (tmp_path / "chat.jsonl").read_text(encoding="utf-8")
    assert '"Asha ?"' in line and '"hi ?"' in line
