# Row strings follow the real Zoom format seen on 2026-11-04 (names changed).
import pytest

from zt.row_parser import RowPatterns, collect_pages, parse_row

P = RowPatterns.from_config({"speaking_supported": True})
P_NO_SPEAK = RowPatterns.from_config({})
REAL_MUTED = "# Priya Sharma,(Host), Computer audio muted,Video on, Press tab for more options"
REAL_UNMUTED = "^ Ravi Kumar, Computer audio unmuted,Video off, Press tab for more options"


def test_real_row_muted_camera_on():
    r = parse_row(REAL_MUTED, [""], P_NO_SPEAK)
    assert (r.name, r.mic, r.camera, r.speaking) == ("# Priya Sharma", "off", "on", "unknown")


def test_real_row_unmuted_camera_off():
    r = parse_row(REAL_UNMUTED, [""], P)
    assert (r.name, r.mic, r.camera, r.speaking) == ("^ Ravi Kumar", "on", "off", "no")


def test_states_from_children():
    r = parse_row("Asha Rao – 5", ["Asha Rao – 5", "Muted", "Video off"], P)
    assert (r.name, r.mic, r.camera) == ("Asha Rao – 5", "off", "off")


def test_speaking_when_supported():
    # The speaking phrase is unverified; this pins the default pattern only.
    r = parse_row("# Asha Rao, Computer audio unmuted,Video on, Speaking", [], P)
    assert r.speaking == "yes"


def test_unknown_when_no_state_text_and_speaking_unsupported():
    r = parse_row("Asha Rao – 5", [], P_NO_SPEAK)
    assert (r.mic, r.camera, r.speaking) == ("unknown", "unknown", "unknown")


def test_empty_rows_are_skipped():
    assert parse_row("", [], P) is None
    assert parse_row(", Video on", [], P) is None


def test_pages_dedupe_across_scrolls_but_keep_same_page_duplicates():
    page1 = [("Asha Rao – 5, Video on", []), ("Rahul, Video off", []), ("Rahul, Video on", [])]
    page2 = [("Rahul, Video off", []), ("Zed – 9, Video off", [])]
    rows = collect_pages([page1, page2], P)
    assert [r.name for r in rows] == ["Asha Rao – 5", "Rahul", "Rahul", "Zed – 9"]


def test_uia_reader_builds_from_config():
    pytest.importorskip("uiautomation")
    from zt.uia_reader import UiaReader

    reader = UiaReader.from_config({"max_pages": 5, "patterns": {"speaking_supported": True}})
    assert reader.max_pages == 5 and reader.patterns.speaking is not None
