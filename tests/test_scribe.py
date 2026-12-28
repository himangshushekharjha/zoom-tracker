import io

import pytest

from zt.scribe import ScribeRow, fetch_scribe_csv, parse_ids, parse_scribe_csv

HEADER = "Timestamp,Session date,Room number,Your ID,IDs present,IDs who spoke,IDs with camera on\n"


def _csv(tmp_path, body):
    path = tmp_path / "scribe.csv"
    path.write_text(body, encoding="utf-8")
    return path


def test_parse_ids():
    assert parse_ids("1042, 7;#15  0042") == frozenset({"1042", "7", "15", "42"})
    assert parse_ids("") == frozenset()


def test_parses_rows_for_the_session_only(tmp_path):
    path = _csv(tmp_path, HEADER
                + '11/4/2026 21:58:00,2026-11-04,7,1042,"1042, 7, 15","7; 1042",#15\n'
                + "11/11/2026 21:59:00,2026-11-11,3,5,5,,\n")
    rows, warnings = parse_scribe_csv(path, "2026-11-04")
    assert rows == [ScribeRow("2026-11-04", "room-7", "1042", frozenset({"1042", "7", "15"}),
                              frozenset({"7", "1042"}), frozenset({"15"}))]
    assert warnings == []


def test_scribe_spoke_and_camera_imply_present(tmp_path):
    rows, _ = parse_scribe_csv(_csv(tmp_path, HEADER + "x,2026-11-04,2,3,,8,9\n"), "2026-11-04")
    assert rows[0].present == frozenset({"3", "8", "9"})


def test_bad_room_and_duplicate_submissions_warn(tmp_path):
    path = _csv(tmp_path, HEADER
                + "x,2026-11-04,seven,1,1,,\n"
                + "x,2026-11-04,2,3,3,,\n"
                + "x,2026-11-04,2,4,4,4,\n")
    rows, warnings = parse_scribe_csv(path, "2026-11-04")
    assert [r.room for r in rows] == ["room-2", "room-2"]
    assert any("not a number" in w for w in warnings)
    assert any("room-2 has 2 scribe submissions" in w for w in warnings)


def test_missing_columns_raise(tmp_path):
    path = _csv(tmp_path, "Timestamp,Session date,Room number,Your ID,IDs present,IDs with camera on\n")
    with pytest.raises(ValueError, match="IDs who spoke"):
        parse_scribe_csv(path, "2026-11-04")


def test_no_rows_for_session_warns(tmp_path):
    rows, warnings = parse_scribe_csv(_csv(tmp_path, HEADER), "2026-11-04")
    assert rows == [] and warnings == ["No scribe submissions for 2026-11-04."]


def test_fetch_writes_file(tmp_path):
    calls = []

    def opener(url, timeout):
        calls.append((url, timeout))
        return io.BytesIO(HEADER.encode("utf-8"))

    path = fetch_scribe_csv("https://x.invalid/pub?output=csv", tmp_path / "r" / "scribe.csv", opener=opener)
    assert path.read_text(encoding="utf-8") == HEADER
    assert calls == [("https://x.invalid/pub?output=csv", 30)]
