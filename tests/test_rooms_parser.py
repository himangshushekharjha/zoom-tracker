# Strings marked PLACEHOLDER are guesses; Step 1 replaces them with redacted real rows from
# zoom_uia_dump_rooms.txt. Expected values stay the same.
import pytest

from zt.rooms_parser import RoomPatterns, collect_room_pages, room_label
from zt.schema import RowState

P = RoomPatterns.from_config({"session_room_name": "Session Room"})


def test_room_label():
    assert room_label("Room 7", "Session Room") == "room-7"
    assert room_label("session  room", "Session Room") == "session"
    assert room_label("Room 07 - Ethics", "") == "room-7"
    assert room_label("Lounge", "") == "room-lounge"


def test_members_follow_their_header():
    page = [
        "Session Room (2)",            # PLACEHOLDER
        "Priya Sharma – 1042 (Host)",  # PLACEHOLDER
        "Ravi – 77",                   # PLACEHOLDER
        "Room 1 (1)",                  # PLACEHOLDER
        "Asha – 5",                    # PLACEHOLDER
        "Room 2 (0)",                  # PLACEHOLDER
    ]
    rows = collect_room_pages([page], P)
    assert [(r.room, r.name) for r in rows] == [
        ("session", "Priya Sharma – 1042"), ("session", "Ravi – 77"), ("room-1", "Asha – 5")]
    assert all((r.mic, r.camera, r.speaking) == ("unknown", "unknown", "unknown") for r in rows)


def test_rows_before_the_first_header_are_ignored():
    assert collect_room_pages([["Breakout Rooms", "Room 1 (1)", "Asha – 5"]], P) == [
        RowState("Asha – 5", room="room-1")]


def test_header_carries_across_scroll_pages_and_pages_dedupe():
    page1 = ["Room 1 (3)", "Asha – 5", "Rahul"]
    page2 = ["Rahul", "Zed – 9", "Room 2 (1)", "Meera – 4"]  # "Rahul" repeated by the scroll overlap
    rows = collect_room_pages([page1, page2], P)
    assert [(r.room, r.name) for r in rows] == [
        ("room-1", "Asha – 5"), ("room-1", "Rahul"), ("room-1", "Zed – 9"), ("room-2", "Meera – 4")]


def test_same_page_duplicates_are_kept():
    rows = collect_room_pages([["Room 3 (2)", "Rahul", "Rahul"]], P)
    assert [(r.room, r.name) for r in rows] == [("room-3", "Rahul"), ("room-3", "Rahul")]


def test_uia_rooms_reader_builds_from_config():
    pytest.importorskip("uiautomation")
    from zt.uia_reader import UiaRoomsReader

    reader = UiaRoomsReader.from_config({"window_title_contains": "Breakout Rooms", "max_pages": 7,
                                         "session_room_name": "Session Room"})
    assert reader.max_pages == 7 and reader.patterns.session_room_name == "Session Room"
