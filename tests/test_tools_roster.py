import importlib.util
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import roster as R  # noqa: E402

_spec = importlib.util.spec_from_file_location("tools_live_dashboard_groups", TOOLS / "live_dashboard.py")
ld = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ld)

CSV = """group,communicator,name,role,aliases,listed
1,Keshava,Keshava,communicator,Keshavaa varman|KESHAVAAVARMAN S U,yes
1,Keshava,Zubair C N,member,,yes
1,Keshava,Colin Kumar Testerly,member,,no
2,Rohan,Rohan Dev Mehra,communicator,,yes
2,Rohan,Devanathan K,member,,yes
2,Rohan,Kavita Tamhane,member,,yes
2,Rohan,Zed Zebra,member,,yes
3,Sundaram,Sundaram,communicator,Sundaram C|Sundaram .,yes
3,Sundaram,Mini Sandesh,member,,yes
3,Sundaram,Sarala Raghavan,member,"Raghavan, Sarala",yes
6,Rohan,Rohan Dev Mehra,communicator,,yes
6,Rohan,Mahendra Pothula Velu,member,Mahendra,yes
,,Sunita Babu,member,,yes
,Hosts & staff,Vikrant,staff,,yes
,Hosts & staff,Pallav Modak,staff,Pallav Modak OPM|Pallav,yes
"""


def make(tmp_path, text=CSV):
    p = tmp_path / "roster.csv"
    p.write_text(text, encoding="utf-8")
    return R.load_roster(p)


def test_missing_file_is_none(tmp_path):
    assert R.load_roster(tmp_path / "nope.csv") is None


def test_load_quoted_aliases_multi_group_blank_group(tmp_path):
    r = make(tmp_path)
    assert r.people["Sarala Raghavan"].aliases == ["Raghavan, Sarala"]
    assert r.people["Sundaram"].aliases == ["Sundaram C", "Sundaram ."]
    him = r.people["Rohan Dev Mehra"]
    assert sorted(e.group for e in him.entries) == [2, 6]
    assert r.people["Sunita Babu"].entries[0].group is None
    assert r.people["Colin Kumar Testerly"].listed is False
    assert len(r.entries) == 15


def test_match_positive_cases(tmp_path):
    r = make(tmp_path)
    zoom = ["# Rohan Dev Mehra (Host)", "K Devanathan", "Zubair CN", "ZUBAIR C N",
            "Sundaram .", "Pallav Modak OPM", "Mahendra", "KESHAVAAVARMAN S U", "%Sunita Babu 12",
            "Raghavan, Sarala", "^ Vikrant", "Kumar Testerly Colin"]
    m = R.match(r, zoom)
    assert m["# Rohan Dev Mehra (Host)"] == "Rohan Dev Mehra"
    assert m["K Devanathan"] == "Devanathan K"
    assert m["Zubair CN"] == "Zubair C N" and m["ZUBAIR C N"] == "Zubair C N"  # two names, one person
    assert m["Sundaram ."] == "Sundaram"
    assert m["Pallav Modak OPM"] == "Pallav Modak"
    assert m["Mahendra"] == "Mahendra Pothula Velu"  # via its explicit alias
    assert m["KESHAVAAVARMAN S U"] == "Keshava"
    assert m["%Sunita Babu 12"] == "Sunita Babu"
    assert m["Raghavan, Sarala"] == "Sarala Raghavan"
    assert m["^ Vikrant"] == "Vikrant"
    assert m["Kumar Testerly Colin"] == "Colin Kumar Testerly"


def test_match_negative_cases(tmp_path):
    r = make(tmp_path)
    m = R.match(r, ["Dr Mini", "Mini", "Mahendra Kumar", "Sundaram Nair", "Zed", "Zubair", "Sandesh Mini Kumar"])
    assert R.match(r, ["Kavita Tamhne", "Colin Kumar"]) == {}  # a typo or half a name is asked about, never counted
    assert "Dr Mini" not in m and "Mini" not in m   # a single short token is never enough
    assert "Zed" not in m and "Zubair" not in m
    assert m.get("Mahendra Kumar") != "Mahendra Pothula Velu"
    assert "Sundaram Nair" not in m


def test_match_detail_kinds(tmp_path):
    r = make(tmp_path)
    d = R.match_detail(r, ["Vikrant", "Sundaram C", "Zubair CN"])
    assert d["Vikrant"][2] == "exact" and d["Sundaram C"][2] == "alias"
    assert d["Zubair CN"] == ("Zubair C N", 1.0, "same")


def test_arrange_order_and_joined_first(tmp_path):
    r = make(tmp_path)
    blocks = R.arrange(r, {"Devanathan K", "Zed Zebra"})
    assert [(b.kind, b.group) for b in blocks] == [("group", 1), ("group", 2), ("group", 3), ("group", 6),
                                                   ("unassigned", None), ("staff", None)]
    g2 = blocks[1]
    assert g2.communicator == "Rohan"
    assert [e.name for e in g2.entries] == ["Rohan Dev Mehra", "Devanathan K", "Zed Zebra", "Kavita Tamhane"]
    assert blocks[3].entries[0].name == "Rohan Dev Mehra"  # communicator of two groups shows in both
    assert blocks[5].communicator == "Hosts & staff"


# ---- dashboard integration ----------------------------------------------------------------------------

def stat(present=0, speak=0, hands=0, pct=0):
    start = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)
    iv = [(start, start + timedelta(seconds=present))] if present else []  # two devices here are side by side
    raised = [[start + timedelta(minutes=present + i), start + timedelta(minutes=present + i, seconds=30)]
              for i in range(hands)]
    return {"present": present, "speak": speak, "hand_n": hands, "pct": pct, "pres_iv": iv, "hand_spans": raised,
            "hand_ans": [True] * hands}


def model(tmp_path):
    r = make(tmp_path)
    order = [("Rohan Dev Mehra", stat(600, 120, 1, 50)), ("Devanathan K", stat(300, 0, 0, 100)),
             ("K Devanathan", stat(200, 60, 2, 20)), ("Stranger Danger", stat(100)), ("Ghost", stat(0, 0))]
    chats = {"devanathan k": {"msgs": ["a", "b"]}}
    return r, ld.group_model(r, order, chats, ld.chat_key), order


def test_group_model_counts_and_merging(tmp_path):
    r, gm, order = model(tmp_path)
    by = {b["label"]: b for b in gm["blocks"]}
    assert (by["Group 2"]["joined"], by["Group 2"]["total"]) == (2, 4)
    assert by["Group 2"]["comm_joined"] is True and by["Group 1"]["comm_joined"] is False
    assert (by["Group 6"]["joined"], by["Group 6"]["total"]) == (1, 2)  # communicator shows in both groups
    gov = next(x for x in by["Group 2"]["rows"] if x["name"] == "Devanathan K")
    assert sorted(gov["zoom"]) == ["Devanathan K", "K Devanathan"]
    assert gov["talk"] == 1.0 and gov["hands"] == 2 and gov["chat"] == 2 and abs(gov["present"] - 5.0) < 1e-9
    assert [u["name"] for u in gm["unmatched"]] == ["Stranger Danger"]  # Ghost was never present
    s = {x["label"]: x for x in gm["summary"]}
    assert s["Group 2"]["pct"] == 50 and s["Hosts & staff"]["joined"] == 0


def test_people_order_and_columns(tmp_path):
    r, gm, order = model(tmp_path)
    names = [n for n, _ in ld.people_order(order, gm)]
    assert names[0] == "Rohan Dev Mehra"          # group 2, communicator first
    assert names[-2:] == ["Ghost", "Stranger Danger"]   # not on roster last
    assert ld.group_cols(gm, "Rohan Dev Mehra") == ("2, 6", "Rohan")
    assert ld.group_cols(gm, "Stranger Danger") == ("Not on roster", "")


def test_groups_card_html(tmp_path):
    r, gm, order = model(tmp_path)
    h = ld.groups_card(gm, ld.html.escape)
    assert "Group 2 &middot; Rohan" in h and "2 of 4 joined" in h
    assert "Not joined" in h and "not in class list" in h and "Not on roster" in h
    assert h.rindex("Group 1 ") < h.rindex("Group 2 ") < h.rindex("Group 6 ") < h.rindex("Hosts &amp; staff")


def test_groups_sheet_in_workbook(tmp_path):
    r, gm, order = model(tmp_path)
    sh = ld.groups_sheet(gm)
    assert sh.name == "Groups" and sh.table == "tGroups"
    assert sh.rows[0][:6] == ["Group", "Communicator", "Name", "Role", "Listed", "Joined"]
    assert len(sh.rows) == 1 + len(r.entries) + 1  # header + one row per roster entry + one not-on-roster person
    joined = {row[2]: row[5] for row in sh.rows[1:]}
    assert joined["Rohan Dev Mehra"] == "Yes" and joined["Zed Zebra"] == "No"
    data = ld.xlsx.Workbook([ld.xlsx.Sheet("Summary", [["x"]]), sh]).to_bytes()
    z = zipfile.ZipFile(io.BytesIO(data))
    for n in z.namelist():
        ET.fromstring(z.read(n))
    sheet = z.read("xl/worksheets/sheet2.xml").decode()
    assert 'type="expression"' in sheet and "$F2" in sheet
    assert ET.fromstring(z.read("xl/tables/table1.xml")).get("name") == "tGroups"


def test_build_with_and_without_roster(tmp_path):
    t0 = datetime(2026, 11, 4, 14, 15, tzinfo=timezone.utc)
    d = tmp_path / "raw"
    d.mkdir()
    items = ["Rohan Dev Mehra (Host), Video on", "K Devanathan, Video off", "Outsider, Video off"]
    (d / "panel.jsonl").write_text(
        "".join(json.dumps({"ts": (t0 + timedelta(seconds=30 * i)).isoformat(), "status": "ok",
                            "items": items, "expected": 3}) + "\n" for i in range(5)), encoding="utf-8")
    since = t0 - timedelta(minutes=5)
    plain = ld.build(d, since, seminar="Demo Seminar")
    assert "id=gcs" not in plain and "class=gc " not in plain
    page = ld.build(d, since, roster=make(tmp_path), seminar="Demo Seminar")
    assert "id=gcs" in page and "data-g='Group 2'" in page and "title='Group 2 · communicator: Rohan'" in page
    assert "id=groups" not in page
    export = {}
    ld.build(d, since, final=True, export=export, roster=make(tmp_path), seminar="Demo Seminar")
    assert export["people_header"][-2:] == ["group", "communicator"]
    rows = {r[0]: r for r in export["people"]}
    assert rows["Rohan Dev Mehra"][-2:] == ["2, 6", "Rohan"] and rows["Outsider"][-2] == "Not on roster"
    wb = zipfile.ZipFile(io.BytesIO(export["xlsx"])).read("xl/workbook.xml").decode()
    assert re.findall(r'<sheet name="([^"]+)"', wb)[:6] == ["Summary", "Follow up", "Joins &amp; leaves", "Left early", "Groups", "People"]


def test_js_has_no_backslashes_in_new_code():
    assert "\\" not in ld.LIVE_JS and "\\" not in ld.LIVE_HEAD


def test_an_initial_for_a_surname_is_only_a_suggestion(tmp_path):
    r = make(tmp_path, "group,communicator,name,role,aliases,listed\n3,Sundaram,Mukund U,member,,yes\n"
                       "3,Sundaram,Vasundhara A,member,,yes\n3,Sundaram,Mini Sandesh,member,,yes\n")
    m = R.match(r, ["Mukund Umang", "Vasundhara Ashwin", "Dr Mini", "Mukund Kumar"])
    assert m == {}
    assert R.score("mukund umang", "mukund u") > R.score("mukund kumar", "mukund u")


def test_an_initial_cannot_reuse_the_matched_word(tmp_path):
    r = make(tmp_path, "group,communicator,name,role,aliases,listed\n,,Arvindh A,member,,yes\n"
                       ",,Girish Talwarkar,member,,yes\n")
    assert R.match(r, ["Arvind Kohli", "Arvindh Ashwin", "Girish Talwrkar"]) == {}
    assert R.score("arvindh ashwin", "arvindh a") == 0.9 > R.score("arvind kohli", "arvindh a")


def test_breakout_rename_matches_the_person_not_the_communicator(tmp_path):
    r = make(tmp_path, "group,communicator,name,role,aliases,listed\n2,Rohan,Rohan Dev Mehra,communicator,,yes\n"
                       "5,Latha,Charulata S,member,,yes\n")
    m = R.match(r, ["03 Arvind Raj / Rohan Dev Mehra", "Charulata S/ Latha G", "Rohan Dev Mehra"])
    assert m == {"Charulata S/ Latha G": "Charulata S", "Rohan Dev Mehra": "Rohan Dev Mehra"}


def test_guest_with_similar_name_is_not_matched(tmp_path):
    r = make(tmp_path, "group,communicator,name,role,aliases,listed\n"
                       "1,Cara,Revathi R,member,Revathi Ramesh,yes\n")
    assert R.match(r, ["01 Revathi K / Meera Pillai", "Revathi Ramsh / Meera Pillai"]) == {}
    assert R.match(r, ["Revathi R / Meera Pillai"]) == {"Revathi R / Meera Pillai": "Revathi R"}
    assert R.match(r, ["Revathi Ramesh / Meera Pillai"]) == {"Revathi Ramesh / Meera Pillai": "Revathi R"}
    assert R.match(r, ["01 Revathi K"]) == {}  # an ordinary name must be the same too


GUESTS = ["Meera Pillai / Asha Rao", "Meera Pillai/Asha Rao", "^01 Meera Pillai / Asha Rao",
          "Meera Pillai (she/her) / Asha Rao", "Meera Pillai she/her / Asha Rao", "Meera W/Asha Rao",
          "Andrew/Asha Rao"]
NOT_GUESTS = ["Ann Smith (she/her)", "Ann Smith [he/him]", "Ann Smith {they/them}", "Ann Smith she/her",
              "Ann Smith She/Her (Host)", "Ann Smith they/them/theirs", "Ann Smith w/ iPad", "Ann Smith W/ iPad",
              "Ann Smith w/iPad", "Ann Smith /", "/ Ann Smith", "^ / Ann Smith", "Ann Smith (HR / Ops)", "Ann Smith"]


def test_is_guest_name():
    assert [n for n in GUESTS if not R.is_guest_name(n)] == []
    assert [n for n in NOT_GUESTS if R.is_guest_name(n)] == []


def test_pronouns_and_with_do_not_make_a_listed_person_a_guest(tmp_path):
    r = make(tmp_path, "group,communicator,name,role,aliases,listed\n1,Cara,Ann Smith,member,,yes\n")
    names = ["Ann Smith (she/her)", "Ann Smith [he/him]", "Ann Smith she/her", "Ann Smith they/them/theirs",
             "Ann Smith (she/her) / Asha Rao", "Ann Smith she/her / Asha Rao"]
    assert R.match(r, names) == {n: "Ann Smith" for n in names}
    assert R.match(r, ["Ann Smith w/ iPad"]) == {} and not R.is_guest_name("Ann Smith w/ iPad")
    assert R.match_detail(r, ["Ann Smith (she/her) / Asha Rao"])["Ann Smith (she/her) / Asha Rao"][1] == 1.0
    assert R.match(r, ["Ann Smyth (she/her) / Asha Rao", "Ann Smyth / Asha Rao"]) == {}


def test_norm_only_drops_pronouns():
    assert R.norm("Ann Smith (she/her)") == R.norm("Ann Smith she/her (Host)") == "ann smith"
    assert R.norm("She/Her") == "she"  # nothing before it: left as it was
    assert R.norm("Ann Smith w/ iPad") == "ann smith w"
    assert R.norm("Ann Smith (HR/Ops)") == "ann smith hr"
    assert R.norm("Li Wei / He") == "li wei"


def test_symbol_of_a_name_with_pronouns_still_counts():
    assert ld.symbol_kind("^ Ann Smith (she/her)") == "leader"
    assert ld.symbol_kind("% Ann Smith w/ iPad") == "host"
    assert ld.symbol_kind("^ Meera Pillai / Asha Rao") == "participant"
