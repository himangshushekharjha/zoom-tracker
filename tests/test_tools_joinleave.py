import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_jl", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

T0 = datetime(2026, 11, 23, 13, 15, tzinfo=timezone.utc)


def at(m):
    return T0 + timedelta(minutes=m)


def fmt(dt):
    return f"{int((dt - T0).total_seconds() // 60):02d}"


def person(name, first=0, last=120, kind="participant", tags=(), spans=None, roster=None):
    return dict(key=("z", name), name=name, roster=roster, kind=kind, staff=kind != "participant", glabel="Unassigned",
                gnum=None, gsort=(1000, 1), zoom=[name], joined=True, present=(last - first) * 60.0, pct=0.0, talk=0.0,
                hands=0, first=at(first), last=at(last), tags=set(tags),
                spans=[(at(a), at(b)) for a, b in (spans if spans is not None else [(first, last)])])


def jl(people, breakout=None, in_now=(), final=True, last_seen=lambda p: None, end=None):
    return ld.join_leave(people, at(0), breakout, set(in_now), final, last_seen, end or at(120), lambda p: p["glabel"], fmt)


def status(model, name):
    return next(r["status"] for r in model["rows"] if r["name"] == name)


def test_status_priority_and_chip_counts():
    ppl = [person("Early", last=60, tags=["early"]), person("Late", first=30, last=120),
           person("LateAndEarly", first=30, last=60, tags=["early"]),
           person("Gappy", spans=[(0, 20), (30, 50), (60, 80), (90, 120)]), person("Steady")]
    m = jl(ppl)
    assert [status(m, n) for n in ("Early", "Late", "LateAndEarly", "Gappy", "Steady")] == \
        ["early", "late", "early", "inout", "stay"]
    assert m["counts"] == {"all": 5, "early": 2, "late": 1, "inout": 1}
    assert m["default"] == "early"
    assert next(r for r in m["rows"] if r["name"] == "Early")["text"] == "Left early · left 60"
    assert jl([person("Steady")])["default"] == "all"
    assert [r["name"] for r in ld.jl_view(m, "early")] == ["Early", "LateAndEarly"]  # by Left


def test_breakout_gap_is_not_a_leave_and_in_the_meeting_live():
    # two gaps, both inside the breakout window: stays "stay"; two gaps outside it: "inout"
    inside = person("A", spans=[(0, 30), (40, 50), (60, 120)])
    outside = person("B", spans=[(0, 30), (40, 50), (60, 120)])
    assert ld.count_gaps(inside["spans"], (at(25), at(65))) == 0
    assert status(jl([inside], breakout=(at(25), at(65))), "A") == "stay"
    assert status(jl([outside], breakout=(at(100), at(110))), "B") == "inout"
    live = jl([person("C")], in_now=[("z", "C")], final=False)
    assert status(live, "C") == "in"


def test_last_seen_includes_rooms_and_left_after_breakouts():
    p = person("D", last=40)  # last main-list read at the breakout start
    bo = (at(40), at(80))
    # seen in a room until the end of the breakout, never back: left early, at the room sighting
    m = jl([p], breakout=bo, last_seen=lambda q: at(80))
    r = m["rows"][0]
    assert r["status"] == "early" and r["text"] == "Left early · left 80 (after breakouts)" and r["last"] == at(80)
    # still seen in a room within 3 min of the session end: not left early
    assert status(jl([p], breakout=bo, last_seen=lambda q: at(119)), "D") == "stay"
    # no room sighting and no breakout: plain left early, no suffix
    assert jl([p])["rows"][0]["text"] == "Left early · left 40"
    # a sighting 3 min or less before the end is not early
    assert status(jl([person("E", last=117)]), "E") == "stay"


def test_incomplete_reads_are_not_complete():
    ok = dict(status="ok", items=["a"] * 8, expected=8)
    assert ld.read_complete(ok)
    assert not ld.read_complete(dict(ok, expected=None))            # header not parsed
    assert not ld.read_complete(dict(ok, expected=20))              # fewer rows than expected
    assert ld.read_complete(dict(ok, partial=True))       # the old, stricter mark: the rows decide
    assert ld.read_complete(dict(status="ok", items=["a"]))         # old record without the key


def test_unparsed_header_read_does_not_trigger_away(tmp_path):
    import json
    d = tmp_path / "raw"
    d.mkdir()
    t0 = datetime(2026, 11, 23, 13, 15, tzinfo=timezone.utc)
    recs = []
    for i in range(12):
        items = [f"P{k}, Video off, Audio muted" for k in range(20)]
        recs.append({"ts": (t0 + timedelta(seconds=30 * i)).isoformat(), "status": "ok", "items": items,
                     "expected": 20})
    recs[6] = dict(recs[6], items=recs[6]["items"][:8], expected=None)  # 8 rows, no header count
    (d / "panel.jsonl").write_text("".join(json.dumps(r) + chr(10) for r in recs), encoding="utf-8")
    page = ld.build(d, t0 - timedelta(minutes=1), final=True, seminar="Demo Seminar")
    assert "breakout" not in page.lower().split("<style>")[0]
    assert "Observer appears" not in page and "Observer in a breakout" not in page
    assert "breakout rooms from" not in page
    assert "data-f='left'><b>0</b>" in page


def rooms(*reads):
    """reads: list of {room: [names]} dicts -> rooms_reads."""
    return [(at(i), [dict(room=r, count=len(ns), members=[dict(name=n, joined=True) for n in ns])
                     for r, ns in read.items()]) for i, read in enumerate(reads)]


def test_group_labels_group_n_vs_other_names():
    assert ld.room_label_of("Group 3") == ("Group 3", 3)
    assert ld.room_label_of("group  12") == ("Group 12", 12)
    assert ld.room_label_of("Extra Room 1") == ("Extra Room 1", None)
    people = [person("Ann"), person("Bo")]
    places, meta = ld.breakout_places(rooms({"Group 3": ["Ann"], "Extra Room 1": ["Bo"]}), people)
    assert places[("z", "Ann")] == ["Group 3"] and places[("z", "Bo")] == ["Extra Room 1"]
    assert meta["Group 3"][0] == 3 and meta["Extra Room 1"][0] is None and meta["Extra Room 1"][1] >= 500


def test_most_seen_room_wins_ties_go_to_latest_hosts_and_leader_excluded():
    people = [person("Ann"), person("Bo"), person("Host", kind="host"), person("Lead", kind="leader")]
    reads = rooms({"Group 1": ["Ann", "Bo", "Host", "Lead"]}, {"Group 2": ["Ann", "Bo", "Host", "Lead"]},
                  {"Group 2": ["Ann"], "Group 1": ["Bo", "Host"]}, {"Group 1": ["Ann"], "Group 2": ["Bo"]})
    places, _ = ld.breakout_places(reads, people)
    assert places[("z", "Ann")] == ["Group 1"]  # 2 reads each, Group 1 is the latest
    assert places[("z", "Bo")] == ["Group 2"]
    assert ("z", "Host") not in places and ("z", "Lead") not in places
    not_joined = [(at(0), [dict(room="Group 1", count=1, members=[dict(name="Ann", joined=False)])])]
    assert ld.breakout_places(not_joined, people)[0] == {}


def test_communicator_in_two_rooms_and_pop_in_ignored():
    comm = person("Cy", kind="communicator")
    reads = rooms({"Group 1": ["Cy"]}, {"Group 1": ["Cy"]}, {"Group 2": ["Cy"]}, {"Group 2": ["Cy"]}, {"Group 3": ["Cy"]})
    places, _ = ld.breakout_places(reads, [comm])
    assert places[("z", "Cy")] == ["Group 1", "Group 2"]  # Group 3 was a single-read pop-in
    only_pop = ld.breakout_places(rooms({"Group 1": ["Cy"]}, {"Group 2": ["Cy"]}), [comm])[0]
    assert only_pop[("z", "Cy")] == ["Group 2"]  # nothing qualifies: most-seen (tie -> latest)


def _gm(roster_names):
    rows = [dict(name=n, role="member", listed=True, joined=True, present=10, cam=0, talk=0, hands=0, chat=0, zoom=[n])
            for n in roster_names]
    blk = dict(kind="unassigned", group=None, label="Unassigned", communicator="", rows=rows, joined=len(rows),
               total=len(rows), comm_joined=None)
    return dict(blocks=[blk], summary=[], unmatched=[], info={n: ((1000, 1), "Unassigned", "") for n in roster_names},
                detail={})


def test_apply_breakouts_overrides_roster_group_and_lists_communicators_once():
    ann = person("Ann", roster="Ann")
    cy = person("Cy", kind="communicator", roster="Cy")
    host = person("Host", kind="host")
    people = [ann, cy, host]
    reads = rooms(*([{"Group 1": ["Ann", "Cy"], "Group 2": ["Cy"]}] * 3))
    places, meta = ld.breakout_places(reads, people)
    gm = ld.apply_breakouts(_gm(["Ann", "Cy"]), people, places, meta)
    assert [b["label"] for b in gm["blocks"]] == ["Group 1", "Group 2"]
    g1, g2 = gm["blocks"]
    assert g1["communicator"] == "Cy" and g2["communicator"] == "Cy"
    assert [r["name"] for r in g1["rows"]] == ["Cy", "Ann"] and g1["joined"] == g1["total"] == 2
    assert ann["glabel"] == "Group 1" and cy["glabel"] == "Group 1, Group 2" and host["glabel"] == "Unassigned"
    assert gm["info"]["Cy"][1] == "Group 1, Group 2" and gm["info"]["Ann"][2] == "Cy"
    rp = ld.roster_people(gm)
    assert sorted(x[0] for x in rp) == ["Ann", "Cy"]  # a communicator in two groups is one person


def test_session_ending_in_breakouts_is_not_left_early():
    from datetime import datetime, timedelta
    import live_dashboard as ld
    t0 = datetime(2026, 11, 18, 19, 0, tzinfo=ld.IST)
    bo = (t0 + timedelta(minutes=144), t0 + timedelta(minutes=168))   # rooms open 21:24 until the end
    end = bo[1]

    def person(key, last):
        return dict(key=key, name=key, kind="participant", joined=True, first=t0, last=last, present=3600.0,
                    spans=[], staff=False)
    people = [person("roomed", bo[0] - timedelta(seconds=30)), person("gone", t0 + timedelta(minutes=60))]
    jl = ld.join_leave(people, t0, bo, set(), True, lambda p: None, end, lambda p: "", lambda t: t.strftime("%H:%M"))
    st = {r["name"]: (r["status"], r["text"]) for r in jl["rows"]}
    assert st["roomed"] == ("stay", "In a breakout room")
    assert st["gone"][0] == "early"
    # rooms closed and main-room reads went on: not coming back is leaving
    jl2 = ld.join_leave(people, t0, (bo[0], bo[0] + timedelta(minutes=10)), set(), True, lambda p: None, end,
                        lambda p: "", lambda t: t.strftime("%H:%M"))
    assert {r["name"]: r["status"] for r in jl2["rows"]}["roomed"] == "early"
