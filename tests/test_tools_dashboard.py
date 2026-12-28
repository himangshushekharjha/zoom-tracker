import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

T0 = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)


def at(sec):
    return T0 + timedelta(seconds=sec)


def test_identity_key_merges_devices_and_roles():
    keys = {ld.ident_key(n) for n in ("# Meera Pillai", "Meera Pillai", "%Meera  Pillai".replace("  ", " "),
                                       "meera pillai (Host)", "^ MEERA PILLAI")}
    assert keys == {"meera pillai"}
    assert ld.ident_key("Meera") != ld.ident_key("Meera Pillai")


def test_parse_rooms_old_nodes():
    nodes = [[2, "ButtonControl", "Close"],
             [7, "TreeItemControl", "Level 0, Room 1, 6 participants"],
             [10, "ButtonControl", "Join, Room 1"],
             [7, "TreeItemControl", "Level 0, Room 5, 7 participants , Press Tab for more options."],
             [8, "TreeItemControl", "Level 1, # Chitralekha, (not joined)"],
             [8, "TreeItemControl", "Level 1, Meera Pillai, "]]
    rooms = ld.parse_rooms(nodes)
    assert [(r["room"], r["count"]) for r in rooms] == [("Room 1", 6), ("Room 5", 7)]
    assert rooms[0]["members"] == []
    assert rooms[1]["members"] == [{"name": "# Chitralekha", "joined": False},
                                   {"name": "Meera Pillai", "joined": True}]
    assert ld.record_rooms({"status": "ok", "nodes": nodes}) == rooms
    assert ld.record_rooms({"status": "window_closed", "rooms": rooms}) == []
    assert ld.record_rooms({"status": "ok", "rooms": rooms[:1], "nodes": nodes}) == rooms  # nodes re-parsed
    assert ld.record_rooms({"status": "ok", "rooms": rooms[:1]}) == rooms[:1]
    assert ld.room_label("Room 3") == "Room 3" and ld.room_label("3") == "Room 3"


def test_find_drops_once_per_episode():
    series = [(at(0), 100), (at(30), 98), (at(60), 60), (at(90), 55), (at(120), 56), (at(400), 100), (at(430), 60)]
    assert ld.find_drops(series) == [at(60), at(430)]
    assert ld.find_drops([(at(0), 100), (at(60), 80)]) == []  # 20% is not a drop


def test_away_reads_by_drop_and_by_rooms():
    series = [(at(0), 100), (at(60), 100), (at(120), 30), (at(180), 25), (at(240), 99)]
    assert ld.away_reads(series, lambda ts: False) == {2, 3}
    # slow slide (no >50% drop in 2 min) only counts when the rooms capture shows the observer
    slide = [(at(0), 100), (at(60), 100), (at(120), 100), (at(200), 70), (at(300), 35), (at(400), 30), (at(500), 100)]
    assert ld.away_reads(slide, lambda ts: False) == set()
    assert ld.away_reads(slide, lambda ts: ts >= at(300)) == {4, 5}


def test_speaker_gap_rule():
    reads = [(at(i * 10), i < 3) for i in range(20)]  # speaker only until t=20s
    assert ld.speaker_gap(reads, True) == (at(30), at(190))
    assert ld.speaker_gap(reads, False) is None  # nobody unmuted
    assert ld.speaker_gap(reads[:10], True) is None  # gap shorter than 2 min
    assert ld.speaker_gap([(at(i * 10), i % 5 == 0) for i in range(20)], True) is None
    assert ld.speaker_gap([], True) is None


def test_person_keeps_commas_in_display_names():
    p = ld.person
    assert p("Raghavan, Sarala, Computer audio muted,Video off, Press tab for more options") == "Raghavan, Sarala"
    assert p("Latha Gopal,(Host), Computer audio muted,Video on, Press tab for more options") == "Latha Gopal"
    assert p("Vikrant(Co-host), Computer audio unmuted,Video on, Active speaker") == "Vikrant"
    assert p("# Revathi R, Computer audio muted,Video on, Press tab for more options") == "# Revathi R"
    assert p("Video content Sundaram, Computer audio muted,Video on") == "Sundaram"
    assert p("Solo") == "Solo"


def test_breakout_events_label_moves_and_returns():
    room = lambda *names: [{"room": "Room 2", "count": len(names), "members": [{"name": n, "joined": True} for n in names]}]
    away = [at(60), at(90), at(120)]
    rooms_reads = [(at(70), room("Raghavan, Sarala", "Meera(Me)")), (at(100), room("Raghavan, Sarala", "Ravi"))]
    reads = [(at(0), {"Ravi"}), (at(300), {"Raghavan, Sarala", "Ravi"})]
    ev = ld.breakout_events(away, rooms_reads, reads, lambda n: n)
    assert ev == [(at(70), "leave", "Raghavan, Sarala", "→ Room 2"),
                  (at(100), "leave", "Ravi", "→ Room 2"),
                  (at(300), "back", "Raghavan, Sarala", "← back from breakout"),
                  (at(300), "back", "Ravi", "← back from breakout")]
    # someone already shown as having left is not duplicated
    ev = ld.breakout_events(away, rooms_reads, reads, lambda n: n, existing_leaves=[(at(80), "Ravi")])
    assert [e[2] for e in ev if e[1] == "leave"] == ["Raghavan, Sarala"]
    assert ld.breakout_events([], rooms_reads, reads, lambda n: n) == []


def test_dashboard_parse_rooms_comma_names():
    assert ld.parse_rooms([[1, "T", "Level 0, R, 1 participant"], [2, "T", "Level 1, Raghavan, Sarala, "]])[0]["members"] \
        == [{"name": "Raghavan, Sarala", "joined": True}]


def test_person_ignores_screen_sharing_status():
    assert ld.person("Latha Gopal,(Host), Screen sharing, Computer audio unmuted,Video on, Press tab for more options") == "Latha Gopal"
    assert ld.person("Latha Gopal(Host), Screen sharing, Video on") == "Latha Gopal"


def test_download_stamp_uses_seminar_date():
    from datetime import date, datetime as dt
    assert ld.download_stamp(dt(2026, 11, 9, 15, 21, tzinfo=ld.IST), date(2026, 11, 5)) == "2026-11-05"
    assert ld.download_stamp(dt(2026, 11, 5, 9, 14, tzinfo=ld.IST), date(2026, 11, 5)) == "2026-11-05-0914"
