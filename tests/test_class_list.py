import io
import re
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"
sys.path.insert(0, str(TOOLS))
import class_list as cl  # noqa: E402
import roster as R  # noqa: E402
from class_list import ListError, add_alias, parse_file, parse_text, read, remove_alias, save  # noqa: E402
from xlsx import Sheet, Workbook  # noqa: E402

SEM = "Demo Seminar"
ROSTER = """group,communicator,name,role,aliases,listed
1,Keshava,Keshava,communicator,Keshavaa varman|KESHAVAAVARMAN S U,yes
1,Keshava,Colin Kumar Testerly,member,,no
2,Rohan,Rohan Dev Mehra,communicator,Rohan D,yes
3,Sundaram,Sundaram,communicator,Sundaram C|Sundaram .,yes
3,Sundaram,Sarala Raghavan,member,"Raghavan, Sarala",yes
6,Rohan,Rohan Dev Mehra,communicator,,yes
,,Meera Iyer,leader,,yes
,,Vikram Sen,staff,,yes
"""


def names(p):
    return [r["name"] for r in p.rows]


def list_path(root):
    return root / "rosters" / "demo-seminar.csv"


def put(root, text=ROSTER, encoding="utf-8"):
    list_path(root).parent.mkdir(parents=True, exist_ok=True)
    list_path(root).write_text(text, encoding=encoding, newline="")


def text_of(root):
    return list_path(root).read_text(encoding="utf-8-sig")


def load(root, text, **kw):
    p = parse_text(text, **kw)
    return save(root, SEM, p.rows, p.columns)


def backups(root):
    return sorted((root / "rosters").glob("demo-seminar.*.bak.csv"))


# ---- parsing --------------------------------------------------------------------------------------------

def test_spreadsheet_paste_with_ids():
    t = ("Sno\tCust ID\tFirst Name\tLast Name\n1\t1234567\tAsha\tRao\n2\t7654321\tSarala\t.\n\t\t\t\n"
         "\tRE-REG\t\t\n3\t222\tRavi\tK N")
    p = parse_text(t)
    assert names(p) == ["Asha Rao", "Sarala", "Ravi K N"]
    assert (p.columns, p.skipped, p.duplicates) == ({"name"}, 1, 0)


def test_comma_name_in_plain_paste_is_one_person():
    assert names(parse_text("Raghavan, Sarala\nAsha Rao")) == ["Raghavan, Sarala", "Asha Rao"]


def test_numbered_whatsapp_list():
    p = parse_text("1. Asha Rao\n2) Ravi Kumar +91 98765 43210\n3 - asha  rao")
    assert names(p) == ["Asha Rao", "Ravi Kumar"]
    assert p.duplicates == 1


@pytest.mark.parametrize("line,expected", [
    ("Ravi K N", "Ravi K N"), ("Asha O'Neil", "Asha O'Neil"), ("Mary-Ann Rao", "Mary-Ann Rao"),
    ("Asha Rao (Pune)", "Asha Rao (Pune)"), ("K. Ravi", "K. Ravi"), ("Ravi K.", "Ravi K."),
    ("#12 Asha Rao", "Asha Rao"), ("12. 9876543210 Asha Rao", "Asha Rao"), ("(3) Asha Rao", "Asha Rao"),
    ("• Asha Rao", "Asha Rao"), ("- Asha Rao", "Asha Rao"), ("Asha Rao - 98765-43210", "Asha Rao"),
    ("Asha Rao (+91) 98765.43210", "Asha Rao"), ("Asha Rao \u202a+91\u00a098765\u201143210\u202c", "Asha Rao"),
    ("Asha Rao <asha@example.com>", "Asha Rao"), ("Asha<asha.o'x@example.com>", "Asha"),
    ("आशा राव", "आशा राव"), ("கவிதா 98765 43210", "கவிதா"), ("=Asha Rao", "Asha Rao"),
    ("@Asha", "Asha"), ("+ -Asha", "Asha"), ("Asha\x00\x07 Rao", "Asha Rao"),
])
def test_name_cleaning(line, expected):
    assert names(parse_text(line)) == [expected]
    assert names(parse_text(expected)) == [expected]


def test_names_are_cut_at_100_characters():
    assert names(parse_text("A" * 500)) == ["A" * 100]


def test_hindi_names_differing_only_in_vowel_signs_are_two_people():
    p = parse_text("सीमा\nसोमा\nகலா\nகாலா")
    assert names(p) == ["सीमा", "सोमा", "கலா", "காலா"]
    assert p.duplicates == 0


def test_header_words_and_ignored_columns():
    p = parse_text("Surname,First Name,Phone,Group\nRao,Asha,9876543210,Group 2\n,,9876543210,3", is_csv=True)
    assert p.rows == [{"group": "2", "communicator": "", "name": "Asha Rao", "role": "member", "aliases": "",
                       "listed": "yes"}]
    assert p.columns == {"name", "group"}
    assert p.skipped == 1


def test_comma_header_in_a_paste_splits_on_commas():
    assert names(parse_text("Name,Role\nAsha Rao,staff")) == ["Asha Rao"]


def test_one_person_in_two_groups_is_not_a_duplicate_and_keeps_one_spelling():
    p = parse_text("group,name\n2,Rohan Dev\n6,rohan  dev\n6,Rohan Dev.", is_csv=True)
    assert [(r["group"], r["name"]) for r in p.rows] == [("2", "Rohan Dev"), ("6", "Rohan Dev")]
    assert p.duplicates == 1


def test_unknown_role_becomes_member_and_odd_group_numbers_are_dropped():
    p = parse_text("name,role,group\nAsha,Captain,²\nRavi,LEADER,2.0", is_csv=True)
    assert [(r["role"], r["group"]) for r in p.rows] == [("member", ""), ("leader", "2")]


@pytest.mark.parametrize("data", [
    "Asha Rao\nRené".encode("utf-8"), "Asha Rao\nRené".encode("utf-8-sig"),
    "Asha Rao\nRené".encode("utf-16"), "Asha Rao\nRené".encode("cp1252"),
])
def test_text_encodings(data):
    assert names(parse_file("list.txt", data)) == ["Asha Rao", "René"]


def test_file_name_only_picks_the_type():
    assert names(parse_file("..\\..\\x/LIST.CSV", b"name\nAsha Rao\n")) == ["Asha Rao"]


def test_xlsx_from_our_own_writer_and_inline_strings():
    data = Workbook([Sheet("First", [["Name", "Phone", "Group"], ["Asha Rao", 9876543210, 2], ["आशा", None, 3]]),
                     Sheet("Second", [["Name"], ["Not Read"]])]).to_bytes()
    p = parse_file("list.xlsx", data)
    assert [(r["name"], r["group"]) for r in p.rows] == [("Asha Rao", "2"), ("आशा", "3")]

    inline = xlsx_with('<row><c r="A1" t="inlineStr"><is><r><t>Asha </t></r><r><t>Rao</t></r></is></c>'
                       '<c r="B1"><v>9.87654321E9</v></c><c r="XFD1" t="str"><v>K</v></c></row>')
    assert names(parse_file("list.xlsx", inline)) == ["Asha Rao K"]


def xlsx_with(sheet_data, *, sheet_xml=None, method=zipfile.ZIP_DEFLATED):
    """A tiny workbook whose first sheet is not called sheet1 and is named by an absolute target."""
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns:r="{rel}"><sheets><sheet name="a" sheetId="7" r:id="x"/>'
                                      "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   f'<Relationships><Relationship Id="x" Type="{rel}/worksheet" Target="/xl/worksheets/other.xml"/>'
                   "</Relationships>")
        z.writestr("xl/worksheets/other.xml",
                   sheet_xml or f"<worksheet><sheetData>{sheet_data}</sheetData></worksheet>")
    return buf.getvalue()


def bad(filename, data):
    with pytest.raises(ListError) as e:
        parse_file(filename, data)
    assert str(e.value) and "Traceback" not in str(e.value)
    return str(e.value)


def test_bad_files_give_plain_errors():
    bad("list.xlsx", b"not a zip")
    bad("list.xlsx", xlsx_with("<row><c"))
    bad("list.xlsx", xlsx_with("", method=zipfile.ZIP_BZIP2))
    bad("list.xlsx", xlsx_with('<row><c r="A1" t="s"><v>99</v></c></row>'))
    bad("list.pdf", b"%PDF-1.4")
    bad("list", b"Asha")
    bad("list.csv", b"")
    bad("list.txt", b"123\n456")
    assert "5 MB" in bad("list.csv", b"a\n" * 3_000_000)
    assert "5000" in bad("list.txt", b"Asha\n" * 5001)
    bad("list.csv", b'name\n"Asha\nRavi\nMeera\n')  # a stray quote must not swallow people
    bad("list.txt", b"A\x00s\x00h\x00")
    bad("list.txt", b"\x81\x8d")


def test_doctype_is_refused_even_in_utf16():
    doc = '<?xml version="1.0" encoding="{}"?><!DOCTYPE w [<!ENTITY a "Asha">]><worksheet/>'
    for enc in ("utf-8", "utf-16"):
        bad("list.xlsx", xlsx_with("", sheet_xml=doc.format(enc).encode(enc)))


def test_declared_size_is_not_trusted(monkeypatch):
    data = xlsx_with('<row><c r="A1" t="str"><v>' + "A" * 5000 + "</v></c></row>")
    monkeypatch.setattr(cl, "MAX_UNPACKED", 2000)
    bad("list.xlsx", data)
    real = zipfile.ZipFile.infolist

    def lying(self):
        import copy
        infos = [copy.copy(i) for i in real(self)]
        for i in infos:
            i.file_size = 0
        return infos

    monkeypatch.setattr(zipfile.ZipFile, "infolist", lying)
    assert "too big" in bad("list.xlsx", data)


def test_repeated_long_cells_are_refused_quickly():
    row = "<row>" + '<c t="str"><v>' + "1. " * 600 + "</v></c>" + "</row>"
    bad("list.xlsx", xlsx_with(row * 4000))
    bad("list.xlsx", xlsx_with("<row>" + '<c t="str"><v>a</v></c>' * 200 + "</row>"))


# ---- saving ---------------------------------------------------------------------------------------------

def test_phone_and_email_are_never_saved(tmp_path):
    rows = [{"group": "9876543210", "communicator": "Ravi +91 98765 43210 ravi@example.com",
             "name": "Asha Rao 9876543210", "role": "member 9876543210",
             "aliases": "Asha|+91 98765 43210|asha@example.com|AR 98765-43210", "listed": "9876543210"}]
    assert save(tmp_path, SEM, rows, set(cl.COLUMNS)) == 1
    saved = text_of(tmp_path)
    assert "@" not in saved and not re.search(r"\d(?:[ \-]?\d){7}", saved)
    assert read(tmp_path, SEM) == [{"group": "", "communicator": "Ravi", "name": "Asha Rao", "role": "member",
                                    "aliases": "Asha|AR", "listed": "yes"}]


def test_existing_roster_csv_round_trips(tmp_path):
    put(tmp_path)
    before = read(tmp_path, SEM)
    p = parse_file("demo.csv", ROSTER.encode())
    assert save(tmp_path, SEM, p.rows, p.columns) == 7
    assert read(tmp_path, SEM) == before
    assert text_of(tmp_path).replace("\r\n", "\n") == ROSTER
    loaded = R.load_roster(list_path(tmp_path))
    assert loaded.people["Sundaram"].aliases == ["Sundaram C", "Sundaram ."]
    assert [e.group for e in loaded.people["Rohan Dev Mehra"].entries] == [2, 6]


def test_names_only_update_keeps_aliases_role_and_group(tmp_path):
    put(tmp_path)
    assert load(tmp_path, "rohan dev mehra\nMeera Iyer\nColin Kumar Testerly\nNew Person") == 4
    rows = read(tmp_path, SEM)
    assert [tuple(r.values()) for r in rows] == [
        ("2", "Rohan", "rohan dev mehra", "communicator", "Rohan D", "yes"),
        ("6", "Rohan", "rohan dev mehra", "communicator", "Rohan D", "yes"),
        ("", "", "Meera Iyer", "leader", "", "yes"),
        ("1", "Keshava", "Colin Kumar Testerly", "member", "", "no"),
        ("", "", "New Person", "member", "", "yes"),
    ]


def test_new_group_column_takes_the_rest_from_the_matching_old_row(tmp_path):
    put(tmp_path)
    load(tmp_path, "name,group\nRohan Dev Mehra,6\nKeshava,4", is_csv=True)
    assert [tuple(r.values()) for r in read(tmp_path, SEM)] == [
        ("6", "Rohan", "Rohan Dev Mehra", "communicator", "Rohan D", "yes"),
        ("4", "", "Keshava", "communicator", "Keshavaa varman|KESHAVAAVARMAN S U", "yes"),
    ]


@pytest.mark.parametrize("group,communicator", [
    ("2", "Rohan"),     # moved to a group with one communicator
    ("9", ""),          # moved to a group the old list doesn't have
    ("1", ""),          # moved to a group with two communicators
    ("", ""),           # moved out of every group
    ("3", "Sundaram"),  # not moved
])
def test_a_moved_person_does_not_keep_the_old_communicator(tmp_path, group, communicator):
    put(tmp_path, ROSTER + "1,Meera,Ravi Kumar,member,,yes\n")
    load(tmp_path, f"name,group\nSarala Raghavan,{group}", is_csv=True)
    row = read(tmp_path, SEM)[0]
    assert (row["group"], row["communicator"], row["aliases"]) == (group, communicator, "Raghavan, Sarala")


def test_replacing_keeps_a_backup(tmp_path, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 7, 19, 0, 5)

    monkeypatch.setattr(cl, "datetime", Frozen)
    load(tmp_path, "Asha Rao")
    assert backups(tmp_path) == []
    load(tmp_path, "Ravi Kumar")
    load(tmp_path, "Meera Iyer")
    assert [b.name for b in backups(tmp_path)] == ["demo-seminar.20260107-190005-2.bak.csv",
                                                   "demo-seminar.20260107-190005.bak.csv"]
    assert "Ravi Kumar" in backups(tmp_path)[0].read_text(encoding="utf-8-sig")
    assert "Asha Rao" in backups(tmp_path)[1].read_text(encoding="utf-8-sig")


def test_a_failed_save_leaves_the_old_list(tmp_path, monkeypatch):
    put(tmp_path)

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(cl.os, "replace", fail)
    with pytest.raises(ListError):
        load(tmp_path, "Asha Rao")
    with pytest.raises(ListError):
        add_alias(tmp_path, SEM, "Keshava", "KV")
    assert list_path(tmp_path).read_bytes() == ROSTER.encode()
    assert list((tmp_path / "rosters").glob("*.tmp")) == []


def test_saving_no_names_is_refused(tmp_path):
    put(tmp_path)
    with pytest.raises(ListError):
        load(tmp_path, "123\n")
    assert list_path(tmp_path).read_bytes() == ROSTER.encode() and backups(tmp_path) == []


def test_saved_file_opens_in_excel_as_unicode_and_reads_hand_saved_ansi(tmp_path):
    load(tmp_path, "आशा राव")
    assert list_path(tmp_path).read_bytes().startswith(b"\xef\xbb\xbf")
    assert read(tmp_path, SEM)[0]["name"] == "आशा राव"
    put(tmp_path, "Name,Role\nRené,staff\n", encoding="cp1252")
    assert read(tmp_path, SEM) == [{"group": "", "communicator": "", "name": "René", "role": "staff",
                                    "aliases": "", "listed": "yes"}]


def test_read_without_a_list(tmp_path):
    assert read(tmp_path, SEM) == []


# ---- aliases --------------------------------------------------------------------------------------------

def test_add_and_remove_alias_change_only_that_persons_aliases(tmp_path):
    put(tmp_path, ROSTER.replace("listed\n", "listed,notes\n"))
    add_alias(tmp_path, SEM, "Sarala Raghavan", "Sarala | R")
    loaded = R.load_roster(list_path(tmp_path))
    assert loaded.people["Sarala Raghavan"].aliases == ["Raghavan, Sarala", "Sarala R"]
    after = list_path(tmp_path).read_bytes()
    add_alias(tmp_path, SEM, "Sarala Raghavan", "sarala r")
    assert list_path(tmp_path).read_bytes() == after
    remove_alias(tmp_path, SEM, "Sarala Raghavan", "Sarala | R")
    assert text_of(tmp_path).replace("\r\n", "\n").startswith("group,communicator,name,role,aliases,listed,notes\n")
    assert read(tmp_path, SEM) == read_from(tmp_path, ROSTER)


def read_from(tmp_path, text):
    put(tmp_path / "other", text)
    return read(tmp_path / "other", SEM)


def test_alias_of_a_person_with_two_rows(tmp_path):
    put(tmp_path)
    add_alias(tmp_path, SEM, "Rohan Dev Mehra", "Rohan D")  # already on the first row
    assert list_path(tmp_path).read_bytes() == ROSTER.encode()
    remove_alias(tmp_path, SEM, "Rohan Dev Mehra", "rohan d")
    assert R.load_roster(list_path(tmp_path)).people["Rohan Dev Mehra"].aliases == []


def test_alias_errors(tmp_path):
    with pytest.raises(ListError):
        add_alias(tmp_path, SEM, "Keshava", "KV")
    put(tmp_path)
    for action in (add_alias, remove_alias):
        with pytest.raises(ListError):
            action(tmp_path, SEM, "Nobody Here", "KV")
    with pytest.raises(ListError):
        add_alias(tmp_path, SEM, "Keshava", "+91 98765 43210")
    assert list_path(tmp_path).read_bytes() == ROSTER.encode()


def test_the_row_limit_does_not_count_the_header_or_drop_rows():
    rows = "".join(f"Asha {chr(65 + i % 26)}{chr(65 + i // 26 % 26)}{chr(65 + i // 676)}\n" for i in range(5001))
    assert len(parse_text("name\n" + rows.rsplit("\n", 2)[0]).rows) == 5000
    for text in ("name\n" + rows, rows):
        with pytest.raises(ListError):
            parse_text(text)


def test_pasted_nul_characters_are_just_spaces():
    assert names(parse_text("Name\x00,Role\nAsha\x00Rao,staff")) == ["Asha Rao"]


def test_a_workbook_with_too_many_elements_is_refused(monkeypatch):
    monkeypatch.setattr(cl, "MAX_ELEMENTS", 50)
    assert "too big" in bad("list.xlsx", xlsx_with("<row>" + "<c/>" * 100 + "</row>"))


def test_too_many_aliases_in_an_upload_are_refused():
    cell = "|".join(f"z{i}" for i in range(300))
    with pytest.raises(ListError, match="aliases"):
        parse_text("name,aliases\n" + "".join(f"Asha {chr(65 + i % 26)}{chr(65 + i // 26)},{cell}\n"
                                              for i in range(100)), is_csv=True)


def test_one_column_csv_keeps_the_whole_name():
    assert names(parse_file("list.csv", b"name\nRaghavan, Sarala\n")) == ["Raghavan, Sarala"]


def test_a_saved_list_with_odd_quotes_can_still_be_read_and_replaced(tmp_path):
    put(tmp_path, 'group,communicator,name,role,aliases,listed\n1,Asha,"Asha" Rao,member,,yes\n')
    assert [r["name"] for r in read(tmp_path, SEM)] == ["Asha Rao"] == list(R.load_roster(list_path(tmp_path)).people)
    add_alias(tmp_path, SEM, "Asha Rao", "AR")
    assert load(tmp_path, "Asha Rao") == 1


@pytest.mark.parametrize("line", ["Asha Rao/asha@example.com", "Asha Rao +91 - (98765) 43210",
                                  "Asha Rao (98765) - 43210"])
def test_private_details_leave_the_whole_name(line):
    assert names(parse_text(line)) == ["Asha Rao"]


@pytest.mark.parametrize("data", [b",name\n0,Asha Rao\n", b"name,\nAsha Rao,paid\n", b"name\tpaid?\nAsha Rao\tyes\n",
                                  b"name\t\nAsha Rao\tpaid\n"])
def test_unheaded_columns_are_not_part_of_the_name(data):
    assert names(parse_file("list.csv", data)) == ["Asha Rao"]


def test_an_unheaded_excel_column_is_not_part_of_the_name():
    cell = '<c r="{}" t="str"><v>{}</v></c>'
    data = xlsx_with("<row>" + cell.format("A1", "Name") + "</row><row>" + cell.format("A2", "Asha Rao")
                     + cell.format("B2", "paid") + "</row>")
    assert names(parse_file("list.xlsx", data)) == ["Asha Rao"]


@pytest.mark.parametrize("typed,saved", [("Asha Rao@Pune", "Asha Rao Pune"), ("Ravi@Home", "Ravi Home")])
def test_an_at_sign_without_a_dotted_domain_is_not_an_email(tmp_path, typed, saved):
    assert names(parse_text(typed)) == [saved]
    put(tmp_path)
    add_alias(tmp_path, SEM, "Keshava", typed)
    assert R.load_roster(list_path(tmp_path)).people["Keshava"].aliases[-1] == saved
    assert R.match_detail(R.load_roster(list_path(tmp_path)), [typed])[typed] == ("Keshava", 1.0, "alias")


@pytest.mark.parametrize("email", ["asha@example.com", "a.rao+zoom@mail.example.co.in", "<asha@example.com>",
                                   "asha@example.com."])
def test_emails_with_a_dotted_domain_are_removed(email):
    assert names(parse_text(f"Asha Rao {email}")) == ["Asha Rao"]


@pytest.mark.parametrize("cell", ["a@" * 150, "a" * 298 + "a@", "a." * 149 + "@", "a@b." * 75, "<a" * 150,
                                  "a＠" * 150, "." + "a@" * 149, "a@" * 149 + "."],
                         ids=["at", "long", "dots", "short-domains", "angles", "wide-at", "dot-first", "dot-last"])
def test_a_crafted_list_does_not_keep_the_app_busy(cell):
    started = time.process_time()
    parse_text(f"{cell}\n" * 5000)
    # 1 to 2 s on an ordinary PC, where a slow pattern takes 30 to 80; the room is for a busy or slow test machine
    assert time.process_time() - started < 10
