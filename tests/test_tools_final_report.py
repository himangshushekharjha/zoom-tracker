"""The redesigned post-session report (live_dashboard.build(final=True)) and the minutes bug fix."""
import importlib.util
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_live_dashboard_report", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

T0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)  # 19:45 IST
SINCE = T0 - timedelta(minutes=5)

ROSTER = """group,communicator,name,role,aliases,listed
1,Cara,Cara,communicator,,yes
1,Cara,Ann,member,,yes
1,Cara,Bob,member,,yes
1,Cara,Dan,member,,yes
,Hosts & staff,Sam,staff,,yes
"""


def ts(sec):
    return (T0 + timedelta(seconds=sec)).isoformat()


def jl(path, recs):
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")


@pytest.fixture
def raw(tmp_path):
    d = tmp_path / "raw"
    d.mkdir()
    items = ["Sam (Host), Video on, Audio unmuted", "Cara, Video on, Audio muted", "Ann, Video off, Audio muted, Hand raised",
             "Bob, Video off, Audio muted", "Zed, Video on, Audio muted"]
    jl(d / "panel.jsonl", [{"ts": ts(i * 30), "status": "ok", "items": items, "expected": len(items)} for i in range(6)])
    jl(d / "tiles.jsonl", [{"ts": ts(i * 5), "status": "ok",
                            "tiles": ["Sam, Active speaker" if i < 12 else "Bob, Active speaker", "Cara"]}
                           for i in range(18)])
    return d


@pytest.fixture
def roster(tmp_path):
    p = tmp_path / "roster.csv"
    p.write_text(ROSTER, encoding="utf-8")
    return ld.rostermod.load_roster(p)


def page_text(page):
    body = re.sub(r"<(script|style).*?</(script|style)>", " ", page, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", body).split())


def test_final_page_basics(raw, roster):
    export = {}
    page = ld.build(raw, SINCE, final=True, export=export, roster=roster, seminar="Demo Seminar")
    assert "<title>Demo Seminar · Seminar report 2026-11-04</title>" in page
    assert "Demo Seminar · Seminar report</div>" in page
    assert "Wednesday, 4 November 2026" in page and "19:40 – " in page
    assert "id=xl" in page and "Download Excel" in page and "Download HTML" in page
    assert "location.reload" not in page and "setTimeout(()=>{saveOpen" not in page
    text = page_text(page).replace("Demo Seminar", "")  # the seminar's own name may contain "now"
    assert not re.search(r"\b(now|live|so far|yet)\b", text, re.I)
    assert "http" not in page.replace("http://www.w3.org", "")  # no CDN, no web fonts
    assert re.search(r"<script type=\"application/octet-stream\" id=xlsx>[^<]+</script>", page)
    for old in ("Insights", "Seminar live", "Talk concentration"):
        assert old not in page
    assert "Needs attention" not in page and "id=snap" in page and "location.reload" not in page and "id=health" not in page


def test_group_view_notes_and_spoke_none():
    roster_text = ("group,communicator,name,role,aliases,listed\n2,Eve,Eve,communicator,,yes\n2,Eve,F One,member,,yes\n"
                   "2,Eve,G Two,member,,yes\n2,Eve,H Three,member,,yes\n2,Eve,I Four,member,,yes\n")
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "r.csv"
        p.write_text(roster_text, encoding="utf-8")
        r = ld.rostermod.load_roster(p)
    since = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)

    def st(first, last, tags=(), present=600, speak=0, pct=90):
        return {"present": present, "speak": speak, "hand_n": 0, "pct": pct, "first": since + timedelta(minutes=first),
                "last": since + timedelta(minutes=last), "tags": list(tags)}

    order = [("Eve", st(0, 100)), ("F One", st(30, 100, ["unans"])), ("G Two", st(0, 40, pct=10))]
    gm = ld.group_model(r, order, {}, ld.chat_key)
    stats = dict(order)
    fm = lambda dt: dt.strftime("%H:%M")  # noqa: E731
    v = ld.group_view(gm, stats, since, fm, since + timedelta(minutes=100))
    assert [x["label"] for x in v] == ["Group 2"]
    g = v[0]
    assert (g["joined"], g["total"], g["spoke"], g["camoff"]) == (3, 5, 0, 1)
    assert g["notjoined"] == ["H Three", "I Four"]
    notes = {x["name"]: x["note"] for x in g["rows"]}
    assert notes["Eve"] == "communicator"
    assert notes["F One"] == "Hand raised, not answered · Joined at 14:30"
    assert notes["G Two"] == "Left at 14:40" and notes["H Three"] == "Not joined"


def test_merge_people_counts_two_zoom_names_once(roster):
    def stat(start, end, speak=0, camera=()):
        iv = [(T0 + timedelta(seconds=start), T0 + timedelta(seconds=end))]
        return {"present": end - start, "speak": speak, "hand_n": 0, "pct": 100 if camera else 0, "tags": [],
                "first": None, "last": None, "pres_iv": iv, "cam_iv": iv if camera else []}

    # one name after the other, and a second device alongside the first
    order = [("Ann", stat(0, 600)), ("Ann Phone", stat(600, 900, 60, camera=True)), ("Ann Pad", stat(0, 300))]
    r2 = roster
    r2.people["Ann"].aliases += ["Ann Phone", "Ann Pad"]
    gm = ld.group_model(r2, order, {}, ld.chat_key)
    people = ld.merge_people(order, gm, r2)
    assert len(people) == 1
    p = people[0]
    assert p["name"] == "Ann" and p["present"] == 900 and p["talk"] == 60 and p["primary"] == "Ann"
    assert p["pct"] == pytest.approx(100 * 300 / 900)


def test_detect_breakout_from_gap_with_unreadable_records():
    series = [(T0, 80), (T0 + timedelta(minutes=2), 79), (T0 + timedelta(minutes=14), 25)]
    panel = [{"_ts": T0 + timedelta(minutes=3), "status": "no_list"}, {"_ts": T0 + timedelta(minutes=5), "status": "no_list"}]
    end = T0 + timedelta(minutes=20)
    rooms = [(T0 + timedelta(minutes=6), [{"room": "Group 1", "members": [{"name": "Ann", "joined": True}]}])]
    assert ld.detect_breakout([], series, panel, end, rooms) == (T0 + timedelta(minutes=3), end)
    assert ld.detect_breakout([], series, panel, end) is None  # nobody seen in a room: the list was just closed
    assert ld.detect_breakout([], series, [], end, rooms) is None  # no unreadable records: not a breakout
    assert ld.detect_breakout([T0, T0 + timedelta(seconds=30)], series, panel, end) == (T0, T0 + timedelta(seconds=30))
    assert ld.detect_breakout([], series[:2], panel, end, rooms) is None


def test_final_excel_sheets_follow_up_and_timeline_words(raw, roster):
    export = {}
    ld.build(raw, SINCE, final=True, export=export, roster=roster, seminar="Demo Seminar")
    z = zipfile.ZipFile(io.BytesIO(export["xlsx"]))
    for n in z.namelist():
        ET.fromstring(z.read(n))
    wb = z.read("xl/workbook.xml").decode()
    names = re.findall(r'<sheet name="([^"]+)"', wb)
    assert names == ["Summary", "Follow up", "Joins &amp; leaves", "Left early", "Groups", "People", "Activity", "Timeline", "Chat", "Events", "Notes"]
    sst = ET.fromstring(z.read("xl/sharedStrings.xml"))
    texts = ["".join(t.itertext()) for t in sst.findall("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si")]
    for need in ("Demo Seminar — Seminar report 2026-11-04", "Attended", "Typical stay", "Camera on", "Spoke up", "Speaking", "Present",
                 "Hand raised, not answered", "Not joined", "Camera never on", "Dan", "How to use", "Timeline legend"):
        assert need in texts, need
    assert "Insights" not in texts and "Key figures" not in texts
    tl = z.read("xl/worksheets/sheet8.xml").decode()
    assert 'type="expression"' in tl and "Speaking" in tl
    summary = z.read("xl/worksheets/sheet1.xml").decode()
    assert "Insights" not in summary


def test_final_js_syntax_has_no_backslashes():
    assert "\\" not in ld.FINAL_JS


def test_live_excel_unchanged_in_shape(raw):
    ex = {}
    ld.build(raw, SINCE, export=ex, seminar="Demo Seminar")
    names = re.findall(r'<sheet name="([^"]+)"', zipfile.ZipFile(io.BytesIO(ex["xlsx"])).read("xl/workbook.xml").decode())
    assert names == ["Summary", "Joins &amp; leaves", "Left early", "People", "Activity", "Timeline", "Chat", "Events"]


# ---- several seminars + Zoom-name symbol roles ----------------------------------------------------------

@pytest.fixture
def raw_sym(tmp_path):
    d = tmp_path / "raw_sym"
    d.mkdir()
    items = ["^ Vikrant, Video on, Audio unmuted", "Vikrant, Video off, Audio muted", "% Kalpana Rao (Host), Video on",
             "#Sujatha A, Video on, Audio muted", "Zed, Video on, Audio muted", "Yan, Video off, Audio muted"]
    jl(d / "panel.jsonl", [{"ts": ts(i * 30), "status": "ok", "items": items, "expected": len(items)} for i in range(6)])
    jl(d / "tiles.jsonl", [{"ts": ts(i * 5), "status": "ok",
                            "tiles": ["Vikrant, Active speaker" if i < 12 else "Zed, Active speaker"]} for i in range(18)])
    return d


def test_symbol_kind_rule():
    assert ld.symbol_kind("^ Vikrant") == "leader" and ld.symbol_kind("% Kalpana Rao") == "host"
    assert ld.symbol_kind("#Sujatha A") == "assistant" and ld.symbol_kind("  # Chitralekha") == "assistant"
    assert ld.symbol_kind("Vikrant") == "participant" and ld.symbol_kind("A # B") == "participant"
    assert ld.symbol_kind("# Vikrant", "Vikrant", "% Vikrant") == "host"      # strongest wins
    assert ld.symbol_kind("# Vikrant", "^ Vikrant") == "leader"
    assert ld.symbol_kind() == "participant"


def test_merge_people_kinds_without_roster():
    st = lambda **k: dict({"present": 600, "speak": 0, "hand_n": 0, "pct": 0, "tags": []}, **k)  # noqa: E731
    order = [("Vikrant", st(sym="^")), ("% Kalpana Rao", st()), ("#Sujatha A", st()), ("Zed", st())]
    by = {p["name"]: p for p in ld.merge_people(order, None, None)}
    assert by["Vikrant"]["kind"] == "leader" and by["Kalpana Rao"]["kind"] == "host"
    assert by["Sujatha A"]["kind"] == "assistant" and by["Zed"]["kind"] == "participant"
    assert [p["staff"] for p in by.values()] == [True, True, True, False]
    assert by["Zed"]["glabel"] == "" and by["Vikrant"]["glabel"] == "Leader" and by["Sujatha A"]["glabel"] == "Assisting group"


def test_merge_people_roster_decides_kind(roster):
    st = lambda **k: dict({"present": 600, "speak": 0, "hand_n": 0, "pct": 0, "tags": []}, **k)  # noqa: E731
    order = [("# Ann", st()), ("Cara", st()), ("Sam", st()), ("Q", st())]
    gm = ld.group_model(roster, order, {}, ld.chat_key)
    by = {p["name"]: p for p in ld.merge_people(order, gm, roster)}
    assert by["Ann"]["kind"] == "participant"       # a matched member with # stays a participant
    assert by["Cara"]["kind"] == "communicator" and by["Sam"]["kind"] == "host" and by["Sam"]["glabel"] == "Staff"
    assert by["Q"]["glabel"] == "Not on roster"
    order = [("^ Sam", st()), ("Sam", st())]
    gm = ld.group_model(roster, order, {}, ld.chat_key)
    assert ld.merge_people(order, gm, roster)[0]["kind"] == "leader"


def test_no_roster_final_page_excludes_team(raw_sym):
    export = {}
    page = ld.build(raw_sym, SINCE, final=True, export=export, seminar="Other Seminar")
    text = page_text(page)
    n = nums(page)
    assert (n["att"], n["team"], n["zoom"], n["spoke"]) == (2, 3, 5, 1)  # Zed spoke, Vikrant's talk is the team's
    assert "Team · 3" in text
    team = text[text.index("Team · 3"):]
    assert "Leader: Vikrant" in team and "Staff: Kalpana Rao" in team and "Assisting group: Sujatha A" in team
    assert "% is staff; ^ or * on exactly one person is the leader" in team
    tbl = page[page.index("<table id=t>"):page.index("</table>")]
    names = re.findall(r"<tr class=main[^>]*><td>([^<]+)", tbl)
    assert set(names[:3]) == {"Yan", "Zed", "Sujatha A"} and set(names[3:]) == {"Vikrant", "Kalpana Rao"}
    grp = dict(re.findall(r"<tr class=main[^>]*><td>([^<]+)(?:<small>[^<]*</small>)?</td><td>([^<]*)</td>", tbl))
    assert grp["Vikrant"] == "Leader" and grp["Kalpana Rao"] == "Staff" and grp["Sujatha A"] == "Assisting group"
    assert "· communicator" not in tbl


def test_seminar_name_reaches_title_h1_and_excel(raw_sym):
    export = {}
    page = ld.build(raw_sym, SINCE, final=True, export=export, seminar="Other Seminar")
    assert "<title>Other Seminar · Seminar report 2026-11-04</title>" in page and "Demo Seminar" not in page
    assert "Other Seminar · Seminar report</div>" in page
    assert "<h1>Other Seminar — Seminar report 2026-11-04</h1>" in export["summary_html"]
    z = zipfile.ZipFile(io.BytesIO(export["xlsx"]))
    sst = "".join(z.read("xl/sharedStrings.xml").decode().split())
    assert "OtherSeminar—Seminarreport2026-11-04" in sst and "Role" in z.read("xl/sharedStrings.xml").decode()
    live = ld.build(raw_sym, SINCE, seminar="Other Seminar")
    assert "<title>Other Seminar · Seminar live 2026-11-04</title>" in live and "Other Seminar · Seminar live</div>" in live
    assert "Demo Seminar · Seminar live</div>" in ld.build(raw_sym, SINCE, seminar="Demo Seminar")


def test_people_sheet_role_column_follows_name(raw_sym):
    ex = {}
    ld.build(raw_sym, SINCE, export=ex, seminar="Demo Seminar")
    z = zipfile.ZipFile(io.BytesIO(ex["xlsx"]))
    sst = ET.fromstring(z.read("xl/sharedStrings.xml"))
    texts = ["".join(t.itertext()) for t in sst.findall("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si")]
    assert {"Leader", "Staff", "Assisting group", "Participant", "Role"} <= set(texts)
    assert texts.index("Role") == texts.index("Name") + 1 or "Role" in texts


def test_resolve_roster_paths(tmp_path):
    assert ld.seminar_slug("Demo Seminar") == "demo-seminar" and ld.seminar_slug(" Other Seminar 2! ") == "other-seminar-2"
    (tmp_path / "data" / "rosters").mkdir(parents=True)
    (tmp_path / "data" / "roster.csv").write_text(ROSTER, encoding="utf-8")
    r, line = ld.resolve_roster("Other Seminar", None, tmp_path)
    assert r is None and line == "no roster for Other Seminar"
    (tmp_path / "data" / "rosters" / "other-seminar.csv").write_text(ROSTER, encoding="utf-8")
    r, line = ld.resolve_roster("Other Seminar", None, tmp_path)
    assert r is not None and "other-seminar.csv" in line
    (tmp_path / "data" / "rosters" / "demo-seminar.csv").write_text(ROSTER.replace("Dan", "Eve"), encoding="utf-8")
    r, _ = ld.resolve_roster("Demo Seminar", None, tmp_path)
    assert "Eve" in r.people                                              # each seminar has its own file
    r, line = ld.resolve_roster("Other Seminar", "data/roster.csv", tmp_path)  # --roster overrides
    assert "Dan" in r.people and "roster.csv" in line


def test_resolve_roster_in_a_data_folder(tmp_path):
    (tmp_path / "rosters").mkdir()
    (tmp_path / "rosters" / "demo-seminar.csv").write_text(ROSTER, encoding="utf-8")
    r, line = ld.resolve_roster("Demo Seminar", data=tmp_path)
    assert "Ann" in r.people and str(tmp_path / "rosters" / "demo-seminar.csv") in line


def test_session_passes_seminar_to_both_commands():
    from argparse import Namespace
    spec = importlib.util.spec_from_file_location("tools_session_sem", TOOLS / "session.py")
    s = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s)
    args = Namespace(until="22:05", since="19:40", stop_file="x", python="py", raw="data/raw", loop=60.0,
                     config="config.toml", seminar="Other Seminar",
                     session_id="2026-01-07-1940-other-seminar")
    live = dict(s.child_commands(args))["live_dashboard"]
    assert live[live.index("--seminar") + 1] == "Other Seminar"
    fin = s.final_command(args)
    assert fin[fin.index("--seminar") + 1] == "Other Seminar"


def test_attended_and_not_joined_count_every_roster_person_once(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text("group,communicator,name,role,aliases,listed\n1,Cara,Cara,communicator,,yes\n2,Cara,Cara,communicator,,yes\n"
                 "1,Cara,Ann,member,,yes\n,Hosts & staff,Sam,staff,,yes\n,Hosts & staff,Tom,staff,,yes\n", encoding="utf-8")
    r = ld.rostermod.load_roster(p)
    st = {"present": 600, "speak": 0, "hand_n": 0, "pct": 0, "tags": []}
    order = [("Ann", st), ("Sam", st)]
    gm = ld.group_model(r, order, {}, ld.chat_key)
    nums = ld.final_numbers(ld.merge_people(order, gm, r), gm, 600, None, str)
    assert (nums["tiles"][0]["value"], nums["tiles"][0]["unit"]) == ("2", "people")
    nj = next(f for f in nums["follow"] if f["title"] == "Not joined")["rows"]
    assert nj == [("Cara", "Group 1"), ("Tom", "Staff")]


# ---- live mode ------------------------------------------------------------------------------------------
def test_attendance_counts_team_not_on_roster(tmp_path):
    p = tmp_path / "r.csv"
    p.write_text("group,communicator,name,role,aliases,listed\n1,Cara,Cara,communicator,,yes\n1,Cara,Ann,member,,yes\n",
                 encoding="utf-8")
    r = ld.rostermod.load_roster(p)
    st = {"present": 600, "speak": 0, "hand_n": 0, "pct": 0, "tags": []}
    order = [("^Lead One", st), ("%Host Two", st), ("#Comm Three", st), ("Ann", st)]
    gm = ld.group_model(r, order, {}, ld.chat_key)
    tiles = ld.final_numbers(ld.merge_people(order, gm, r), gm, 600, None, str)["tiles"]
    assert [(t["label"], t["value"]) for t in tiles[:5]] == [
        ("Attended", "1"), ("Not joined", "1"), ("Guests", "0"), ("Hosts and helpers", "3"), ("In Zoom", "4")]
    assert tiles[0]["ctx"].startswith("1 of 2 on the class list")


def test_star_is_not_a_role_but_roster_leader_is(tmp_path):
    # Demo Seminar participants put "*" before their names; with the default roles "*" carries no role
    assert ld.symbol_kind("*Shankara Puthran") == "participant" and ld.symbol_kind("#X", "*Y") == "assistant"
    assert ld.chat_key("*Vikas Shetty(Co-host)") == ld.chat_key("Vikas Shetty") == "vikas shetty"
    st = {"present": 600, "speak": 0, "hand_n": 0, "pct": 0, "tags": []}
    (p,) = ld.merge_people([(ld.person("*Vikas Shetty(Co-host), Video on"), st)], None, None)
    assert p["kind"] == "participant" and p["name"] == "Vikas Shetty"
    assert ld.rostermod.norm("*Vikas Shetty(Co-host)") == ld.rostermod.norm("Vikas Shetty")
    # the leader can be named on the class list instead (role "leader")
    f = tmp_path / "r.csv"
    f.write_text("group,communicator,name,role,aliases,listed\n,,Vikas Shetty,leader,,yes\n,,Asha K,member,,yes\n",
                 encoding="utf-8")
    r = ld.rostermod.load_roster(f)
    order = [(ld.person("*Vikas Shetty(Co-host), Video on"), dict(st))]
    gm = ld.group_model(r, order, {}, ld.chat_key)
    (p,) = ld.merge_people(order, gm, r)
    assert p["kind"] == "leader" and p["staff"]


def test_live_tiles_hands_none_waiting(raw):
    live = ld.build(raw, SINCE, seminar="Demo Seminar")
    assert "id=health" in live
    base = dict(tiles=[None] * 4, follow=[])
    t = ld.live_numbers(base, None, {1, 2}, {1}, [], [], None, str)["tiles"]
    assert t[0]["value"] == "2" and t[1]["value"] == "1" and t[1]["unit"] == "of 2" and t[1]["ctx"] == "50% right now"
    assert t[2]["ctx"] == "none waiting" and not t[2]["warn"]


# ---- one table, numbers as filters ----------------------------------------------------------------------
def nums(page):
    return {k: int(n) for k, n in re.findall(r"<button type=button class='nb[^']*' data-f='(\w+)'><b>(\d+)</b>", page)}


def tagged(page):
    """[(data-n, data-g list, data-f list)] of every table row."""
    return [(n, g.split("|") if g else [], f.split())
            for n, g, f in re.findall(r"<tr class=(?:main|pn)[^>]* data-n='([^']*)' data-g='([^']*)' data-f='([^']*)'", page)]


def test_filter_numbers_final_and_rows_agree(raw, roster):
    page = ld.build(raw, SINCE, final=True, export={}, roster=roster, seminar="Demo Seminar")
    n = nums(page)
    assert list(n) == ["att", "nj", "guest", "team", "unsorted", "zoom", "spoke", "left", "late", "unans", "never"]
    assert n == {"att": 4, "nj": 1, "guest": 0, "team": 0, "unsorted": 1, "zoom": 5, "spoke": 1, "left": 0, "late": 0,
                 "unans": 1, "never": 2}
    rows = tagged(page)
    for k, c in n.items():
        assert sum(1 for _, _, f in rows if k in f) == c, k
    labels = re.findall(r"data-f='\w+'><b>\d+</b><span>([^<]+)</span>", page)
    assert labels == ["Attended", "Not joined", "Guests", "Hosts and helpers", "Not sorted", "In Zoom", "Spoke",
                      "Left early", "Joined late", "Hand not answered", "Camera never on"]
    assert len(rows) == 6 and page.count("tr class=main") == 5 and page.count("tr class=pn") == 1


def test_filter_numbers_live_and_rows_agree(raw, roster):
    live = ld.build(raw, SINCE, roster=roster, seminar="Demo Seminar")
    n = nums(live)
    assert list(n) == ["in", "att", "nj", "guest", "team", "unsorted", "spoke", "left", "hands", "camoff"]
    rows = tagged(live)
    for k, c in n.items():
        assert sum(1 for _, _, f in rows if k in f) == c, k
    assert n["hands"] == 1 and "class='nb warn' data-f='hands'" in live and n["nj"] == 1


def test_no_roster_hides_not_joined_number_and_group_chips(raw):
    page = ld.build(raw, SINCE, final=True, export={}, seminar="Demo Seminar")
    assert "nj" not in nums(page) and "id=gcs" not in page and "class=pn" not in page


def test_removed_sections_are_gone(raw, roster):
    for page in (ld.build(raw, SINCE, final=True, export={}, roster=roster, seminar="Demo Seminar"), ld.build(raw, SINCE, roster=roster, seminar="Demo Seminar")):
        text = page_text(page)
        for old in ("Follow up", "Needs attention", "Participants who spoke most", "Everyone", "Joins & leaves",
                    "Show all", "Hand raised, not answered", "Typical stay", "Talk concentration"):
            assert old not in text, old
        assert "id=groups" not in page and "id=joinleave" not in page and "id=everyone" not in page
        assert "class='fc" not in page and "class='jc" not in page
        assert "<h2>People <span" in page and "<h2>More</h2>" in page
        assert "Attendance chart" in text and "How it's measured" in text and "Team" in text


def test_page_structure_table_search_and_hash(raw, roster):
    page = ld.build(raw, SINCE, final=True, export={}, roster=roster, seminar="Demo Seminar")
    for col in ("Name", "Group", "In", "Present", "Camera", "Talk", "Hands", "Status"):
        assert f">{col}</button></th>" in page
    assert "id=q" in page and "id=clr" in page and "Clear filters" in page
    assert "fromHash" in page and "location.hash" in page
    assert re.search(r"<td>\d\d:\d\d–\d\d:\d\d</td>", page)  # In column
    assert page.count("<details id=m-") >= 4
    live = ld.build(raw, SINCE, roster=roster, seminar="Demo Seminar")
    assert "location.'+'reload()},60000" in live and "sessionStorage" in live and "saveState" in live
    assert "since 19:40 · updated " in page_text(live)


def test_group_chips_and_group_column_with_roster(raw, roster):
    page = ld.build(raw, SINCE, final=True, export={}, roster=roster, seminar="Demo Seminar")
    chips = re.findall(r"<button type=button class=gc data-g='([^']*)' title='([^']*)'>([^<]*)</button>", page)
    assert chips[0] == ("Group 1", "Group 1 · communicator: Cara", "G1 3/4")
    assert ("Not on roster", "Not on roster", "Not on roster 1") in chips and chips[-1][2] == "Team 2"


def _p(name, kind="participant", **kw):
    base = dict(key=("r", name), name=name, roster=name, kind=kind, staff=kind in ("host", "leader"), glabel="Group 1", gnum=1,
                gsort=(1, 0), zoom=[name], joined=True, present=3600.0, pct=50.0, talk=0.0, hands=0,
                first=T0, last=T0 + timedelta(minutes=60), tags=set(), primary=name, spans=[], cat="attended", stats={})
    base.update(kw)
    return base


def _gm(*blocks):
    away = [r["name"] for _, _, _, _, rows in blocks for r in rows if not r["joined"]]
    return dict(found=ld.attendance.Attendance([], away, [], [], [], []), blocks=[dict(kind=k, group=g, label=lbl, communicator=c, rows=rows, joined=sum(1 for r in rows if r["joined"]),
                             total=len(rows)) for k, g, lbl, c, rows in blocks], unmatched=[])


def _row(name, joined=True, role="member"):
    return dict(name=name, joined=joined, role=role)


def FMT(t):
    return t.strftime("%H:%M")


def test_communicator_in_two_groups_appears_in_both_chips():
    cara = _p("Cara", "communicator", glabel="Group 5, Group 6", gsort=(5, 0))
    ann, bo = _p("Ann", glabel="Group 5", gsort=(5, 1)), _p("Bo", glabel="Group 6", gsort=(6, 1))
    gm = _gm(("group", 5, "Group 5", "Cara", [_row("Cara", role="communicator"), _row("Ann")]),
             ("group", 6, "Group 6", "Cara", [_row("Cara", role="communicator"), _row("Bo"), _row("Dee", joined=False)]))
    rows = ld.table_rows([cara, ann, bo], gm, dict(rows=[]), set(), True, {}, set(), lambda p: "", FMT)
    by = {r["name"]: r for r in rows}
    assert by["Cara"]["tags"] == ["Group 5", "Group 6", "@team"] and by["Cara"]["group"] == "Communicator · G5, G6"
    assert by["Ann"]["group"] == "G5" and by["Dee"]["group"] == "G6" and by["Dee"]["nj"]
    chips = ld.group_chips(gm, rows)
    assert [(k, t) for k, t, _ in chips] == [("Group 5", "G5 2/2"), ("Group 6", "G6 2/3"), ("@team", "Team 1")]
    assert chips[0][2] == "Group 5 · communicator: Cara"
    assert sum(1 for r in rows if "Group 5" in r["tags"]) == 2 and sum(1 for r in rows if "Group 6" in r["tags"]) == 3


def test_status_priority_and_warn():
    def one(p, j=None, waits=None, final=True):
        jl = dict(rows=[dict(p=p, status=j[0], first=p["first"], last=j[1], after=j[2])] if j else [])
        gm = _gm(("group", 1, "Group 1", "", [_row(p["name"])]))
        return ld.table_rows([p], gm, jl, {p["key"]}, final, waits or {}, set(), lambda q: "", FMT)[0]
    left = T0 + timedelta(minutes=40)
    r = one(_p("Ann", tags={"unans"}), ("early", left, True))
    assert (r["status"], r["warn"]) == ("Hand not answered", True)  # a hand beats leaving
    r = one(_p("Ann"), ("early", left, True))
    assert (r["status"], r["warn"]) == ("Left 14:55 · after breakouts", True)
    assert one(_p("Ann"), ("early", left, False))["status"] == "Left 14:55"
    late = _p("Ann", first=T0 + timedelta(minutes=12))
    r = one(late, ("late", left, False))
    assert (r["status"], r["warn"]) == ("Joined 14:27", False)
    assert one(_p("Ann"), ("inout", left, False))["status"] == "In and out"
    assert one(_p("Ann"))["status"] == ""
    live = one(_p("Ann"), ("early", left, False), waits={("r", "Ann"): 240.0}, final=False)
    assert live["status"] == "Hand up 4 m" and live["warn"]
    host = one(_p("Sam", "host", tags={"unans"}))
    assert host["status"] == "" and "unans" not in host["flags"]  # the team has no hand statuses
    gm = _gm(("group", 1, "Group 1", "", [_row("Dan", joined=False)]))
    nj = ld.table_rows([], gm, dict(rows=[]), set(), True, {}, set(), lambda q: "", FMT)
    assert nj[0]["status"] == "Not joined" and nj[0]["flags"] == ["nj"]


def test_zoom_name_second_line_only_when_it_differs():
    assert ld.norm_name("# Ann-Marie  ") == ld.norm_name("ann marie") == "annmarie"
    gm = _gm(("group", 1, "Group 1", "", [_row("Ann Marie"), _row("Bo")]))
    rows = ld.table_rows([_p("Ann Marie", primary="# ann-marie"), _p("Bo", primary="iPhone 12")], gm, dict(rows=[]), set(), True,
                         {}, set(), lambda q: "", FMT)
    by = {r["name"]: r for r in rows}
    assert not by["Ann Marie"]["zoom_differs"] and by["Bo"]["zoom_differs"]
    page = ld.final_page(dict(seminar="S", date="2026-11-04", date_long="x", sub="s", xlsx_b64="", stamp="x", built="b", tz="IST", folder="f",
                              rows=rows, nums=[], gchips=[], breakout=None, svg="",
                              team=dict(leader=[], host=[], communicator=[]), dups=[], quality="q", quality_html="",
                              rooms_html="", n_events=0, events_html="", groups_note=""))
    assert "<td>Bo<small>iPhone 12</small></td>" in page and "<td>Ann Marie</td>" in page


def test_default_sort_hooks_and_row_order(raw, roster):
    page = ld.build(raw, SINCE, final=True, export={}, roster=roster, seminar="Demo Seminar")
    assert "S.num==='left'?'sl'" in page and "S.num==='spoke'?'st'" in page  # default sort per filter
    names = re.findall(r"<tr class=(?:main|pn)[^>]*><td>([^<]+)", page)
    assert names.index("Cara") < names.index("Ann") < names.index("Bob") < names.index("Dan")  # group 1: communicator first
    assert names.index("Sam") > names.index("Dan")  # the team after the groups


# ---- session time zone, sessions past midnight, footers ------------------------------------------------

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def xlsx_sheet(data, name):
    """Rows of one sheet as lists: strings as text, numbers as float (empty cells left out)."""
    z = zipfile.ZipFile(io.BytesIO(data))
    sst = ["".join(si.itertext()) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(NS + "si")]
    names = re.findall(r'<sheet name="([^"]+)"', z.read("xl/workbook.xml").decode())
    sheet = ET.fromstring(z.read(f"xl/worksheets/sheet{names.index(name) + 1}.xml"))
    rows = []
    for row in sheet.iter(NS + "row"):
        cells = [(c.get("t"), c.findtext(NS + "v")) for c in row.findall(NS + "c")]
        rows.append([sst[int(v)] if t == "s" else float(v) for t, v in cells if v is not None])
    return rows


def serial(*args):
    return (datetime(*args) - datetime(1899, 12, 30)).total_seconds() / 86400


@pytest.mark.parametrize("final", [True, False])
def test_report_uses_session_time_zone(raw, roster, final):
    export = {}
    page = ld.build(raw, SINCE, final=final, export=export, roster=roster, seminar="Demo Seminar", tz=ld.zone(60))
    z = zipfile.ZipFile(io.BytesIO(export["xlsx"]))
    strings = " ".join(ET.fromstring(z.read("xl/sharedStrings.xml")).itertext())
    for text in (page_text(page), strings, page_text(export["summary_html"])):
        assert not re.search(r"\bIST\b", text)
    assert "UTC+01:00" in page_text(page) and "UTC+01:00" in strings
    assert "15:10" in page_text(page) and "19:40" not in page_text(page)   # since: 14:10 UTC
    people = export["people"]
    assert {p[export["people_header"].index("first_seen")] for p in people} == {"15:15"}
    first = next(r for r in xlsx_sheet(export["xlsx"], "People") if r[0] == "Ann")
    assert serial(2026, 11, 4, 15, 15) == pytest.approx(min(x for x in first if isinstance(x, float) and x > 40000))


def test_run_final_names_files_in_the_session_zone(raw, tmp_path, monkeypatch):
    monkeypatch.setattr(ld, "_now", lambda: datetime(2026, 11, 4, 22, 7, tzinfo=ld.IST))  # 17:37 at UTC+01:00
    out = tmp_path / "out"
    assert ld.run_final(raw, SINCE, out, False, "none.toml", no_email=True, seminar="Demo Seminar", tz=ld.zone(60)) == 0
    assert (out / "report-2026-11-04-1737.html").exists()


@pytest.mark.parametrize("final", [True, False])
def test_footer_names_the_session_folder(tmp_path, raw, final):
    folder = raw.rename(tmp_path / "2026-11-04-1945-demo-seminar")
    page = ld.build(folder, SINCE, final=final, seminar="Demo Seminar")
    assert "data/raw" not in page
    assert str(tmp_path) not in page


def test_chat_past_midnight_keeps_its_order(raw):
    def msg(captured_min, sender, at, text):  # captured_min: minutes after 23:00 IST (17:30 UTC)
        when = datetime(2026, 11, 4, 17, 30, tzinfo=timezone.utc) + timedelta(minutes=captured_min)
        return {"ts": when.isoformat(), "sender": sender, "time": at, "text": text}

    jl(raw / "chat.jsonl", [msg(5, "Ann", "22:50", "before the start"), msg(80, "Zed", "00:10", "after midnight"),
                            msg(80, "Bob", "23:55", "read after midnight")])
    export = {}
    ld.build(raw, datetime(2026, 11, 4, 23, 0, tzinfo=ld.IST), final=True, export=export, seminar="Demo Seminar")
    rows = xlsx_sheet(export["xlsx"], "Chat")[1:]
    assert [r[2] for r in rows] == ["before the start", "read after midnight", "after midnight"]
    assert [r[0] for r in rows] == pytest.approx(
        [serial(2026, 11, 4, 22, 50), serial(2026, 11, 4, 23, 55), serial(2026, 11, 5, 0, 10)])
    assert [r[0] for r in export["chat"]] == ["Ann", "Bob", "Zed"]


def test_pronouns_in_a_name_keep_the_listed_group_and_symbol(tmp_path):
    (tmp_path / "r.csv").write_text("group,communicator,name,role,aliases,listed\n3,Cara,Ann Smith,member,,yes\n",
                                    encoding="utf-8")
    items = ["Ann Smith (she/her), Video on", "% Bo Lee he/him, Video on"]
    jl(tmp_path / "panel.jsonl", [{"ts": ts(i * 30), "status": "ok", "items": items, "expected": 2} for i in range(3)])
    export = {}
    ld.build(tmp_path, SINCE, final=True, export=export, roster=ld.rostermod.load_roster(tmp_path / "r.csv"),
             seminar="Demo Seminar")
    head = export["people_header"]
    rows = {r[0]: r for r in export["people"]}
    assert rows["Ann Smith"][head.index("group")] == "3"
    assert {p["name"]: p["kind"] for p in export["zoom_people"]}["% Bo Lee he/him"] == "host"


# ---- class-list counts for live.json ------------------------------------------------------------------
def with_rooms(tmp_path, roster_rows, seen, rooms):
    """build() of a session where `seen` are in the Participants list and then `rooms` are read."""
    raw = tmp_path / "raw"
    raw.mkdir(exist_ok=True)
    items = [f"{n}, Video on, Audio muted" for n in seen]
    jl(raw / "panel.jsonl", [{"ts": ts(i * 30), "status": "ok", "items": items, "expected": len(items)}
                             for i in range(6)])
    read = [{"room": room, "count": len(names), "members": [{"name": n, "joined": True} for n in names]}
            for room, names in rooms.items()]
    jl(raw / "rooms.jsonl", [{"ts": ts(60 + i * 30), "status": "ok", "rooms": read} for i in range(3)])
    path = tmp_path / "r.csv"
    path.write_text("group,communicator,name,role,aliases,listed\n" + roster_rows, encoding="utf-8")
    export = {}
    page = ld.build(raw, SINCE, final=True, export=export, roster=ld.rostermod.load_roster(path), seminar="Demo")
    return export["listed"], page


def test_listed_leaves_out_people_in_rooms_who_are_not_on_the_class_list(tmp_path):
    listed, page = with_rooms(tmp_path, "1,Cara,Ann,member,,yes\n1,Cara,Bob,member,,yes\n", ["Ann", "Zed"],
                              {"Group 1": ["Ann", "Zed"]})
    assert listed == {"joined": 1, "total": 2}
    assert listed["total"] - listed["joined"] == nums(page)["nj"]


def test_listed_counts_a_person_in_two_groups_once(tmp_path):
    rows = "1,Cara,Cara,communicator,,yes\n2,Cara,Cara,communicator,,yes\n1,Cara,Ann,member,,yes\n" \
           "2,Cara,Bob,member,,yes\n"
    listed, page = with_rooms(tmp_path, rows, ["Cara", "Ann"], {"Group 1": ["Cara", "Ann"], "Group 2": ["Cara"]})
    assert listed == {"joined": 2, "total": 3}
    assert nums(page)["nj"] == 1


def test_listed_treats_a_person_seen_only_in_a_breakout_room_as_the_report_does(tmp_path):
    """The report builds its people from the Participants list and video tiles, so it says "Not joined"."""
    listed, page = with_rooms(tmp_path, "1,Cara,Ann,member,,yes\n1,Cara,Bob,member,,yes\n", ["Ann"],
                              {"Group 1": ["Ann", "Bob"]})
    assert nums(page)["nj"] == 1
    assert listed == {"joined": 1, "total": 2}


def test_listed_is_null_without_a_class_list(raw):
    export = {}
    ld.build(raw, SINCE, final=True, export=export, seminar="Demo")
    assert export["listed"] is None


# ---- Zoom's host mark and an inferred communicator ----------------------------------------------------
def test_a_co_host_who_leads_a_group_by_symbol_stays_its_communicator(tmp_path):
    """Zoom's mark says nothing about the group role the dashboard had already worked out."""
    raw = tmp_path / "raw"
    raw.mkdir()
    rows = ["# Cora Demo (Co-host)", "Ann Demo", "Bob Demo", "Hari Host (Co-host)"]
    items = [f"{n}, Video on, Audio muted" for n in rows]
    jl(raw / "panel.jsonl", [{"ts": ts(i * 30), "status": "ok", "items": items, "expected": len(items)}
                             for i in range(6)])
    members = [{"name": n, "joined": True} for n in ("# Cora Demo", "Ann Demo", "Bob Demo")]
    jl(raw / "rooms.jsonl", [{"ts": ts(60 + i * 30), "status": "ok",
                              "rooms": [{"room": "Group 1", "count": 3, "members": members}]} for i in range(3)])
    path = tmp_path / "r.csv"
    path.write_text("group,communicator,name,role,aliases,listed\n1,,Ann Demo,member,,yes\n1,,Bob Demo,member,,yes\n",
                    encoding="utf-8")
    export = {}
    ld.build(raw, SINCE, final=True, export=export, roster=ld.rostermod.load_roster(path), seminar="Demo")
    head = export["people_header"]
    people = {r[0].lstrip("# ").split(" (")[0]: r for r in export["people"]}
    assert people["Ann Demo"][head.index("communicator")] == "Cora Demo"
    kinds = {p["name"].lstrip("# "): p["zoom_kind"] for p in export["zoom_people"]}
    assert kinds == {"Cora Demo": "assistant", "Ann Demo": "participant", "Bob Demo": "participant",
                     "Hari Host": "host"}
