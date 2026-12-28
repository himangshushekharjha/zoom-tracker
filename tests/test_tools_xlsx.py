import base64
import importlib.util
import io
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("tools_xlsx", TOOLS / "xlsx.py")
x = importlib.util.module_from_spec(_spec)
sys.modules["tools_xlsx"] = x
_spec.loader.exec_module(x)

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def wb_bytes():
    people = x.Sheet("People", [["Name", "Mins", "When"],
                                ["Zed & <Co> \U0001F600", 1.5, datetime(2026, 11, 4, 19, 40)],
                                ["  padded\nline", x.C(0.5, "pct"), None]],
                     widths=[20, 8, 16], freeze=(1, 1), table="tPeople",
                     cond=[x.DataBar("B2:B3"), x.ColorScale3("B2:B3"), x.CellEquals("B2:B3", 1, "leg1")])
    empty = x.Sheet("Empty", [["A", "B"]], table="tEmpty")
    plain = x.Sheet("Plain/with:bad*chars?" + "x" * 40, [["hello"]])
    return x.Workbook([plain, people, empty]).to_bytes()


def test_zip_parts_and_wellformed():
    z = zipfile.ZipFile(io.BytesIO(wb_bytes()))
    names = set(z.namelist())
    for need in ("[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/styles.xml",
                 "xl/sharedStrings.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml",
                 "xl/tables/table1.xml", "xl/tables/table2.xml", "xl/worksheets/_rels/sheet2.xml.rels"):
        assert need in names
    for n in names:
        ET.fromstring(z.read(n))  # raises if not well-formed


def test_sheet_names_sanitised_and_limited():
    z = zipfile.ZipFile(io.BytesIO(wb_bytes()))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    names = [s.get("name") for s in wb.find("m:sheets", NS)]
    assert all(len(n) <= 31 for n in names)
    assert not re.search(r"[\/?*\[\]:]", names[0])


def test_shared_strings_roundtrip_escaping():
    z = zipfile.ZipFile(io.BytesIO(wb_bytes()))
    sst = ET.fromstring(z.read("xl/sharedStrings.xml"))
    texts = ["".join(t.itertext()) for t in sst.findall("m:si", NS)]
    assert "Zed & <Co> \U0001F600" in texts
    assert "  padded\nline" in texts
    assert int(sst.get("uniqueCount")) == len(texts)


def test_illegal_control_chars_stripped():
    assert x.clean("a\x00b\x1fc") == "abc"
    data = x.Workbook([x.Sheet("S", [["bad\x01name"], ["ok"]])]).to_bytes()
    ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("xl/sharedStrings.xml"))


def test_serial_dates():
    assert x.serial(datetime(1900, 1, 1)) == 2
    assert x.serial(datetime(2026, 11, 4)) == 46330
    assert abs(x.serial(datetime(2026, 11, 4, 12, 0)) - 46330.5) < 1e-9
    ist = timezone(timedelta(hours=5, minutes=30))
    assert abs(x.serial(datetime(2026, 11, 4, 6, 0, tzinfo=ist)) - 46330.25) < 1e-9  # wall clock kept


def test_column_letters():
    assert [x.col_letter(i) for i in (0, 25, 26, 51, 52, 701, 702)] == ["A", "Z", "AA", "AZ", "BA", "ZZ", "AAA"]
    assert x.cell_ref(0, 0) == "A1" and x.cell_ref(9, 27) == "AB10"


def test_table_ref_matches_data_and_empty_table_has_blank_row():
    z = zipfile.ZipFile(io.BytesIO(wb_bytes()))
    t1 = ET.fromstring(z.read("xl/tables/table1.xml"))
    assert t1.get("ref") == "A1:C3" and t1.get("name") == "tPeople"
    assert [c.get("name") for c in t1.find("m:tableColumns", NS)] == ["Name", "Mins", "When"]
    assert t1.find("m:tableStyleInfo", NS).get("name") == "TableStyleMedium2"
    t2 = ET.fromstring(z.read("xl/tables/table2.xml"))
    assert t2.get("ref") == "A1:B2"  # header-only table still needs one data row for Excel


def test_cells_numbers_dates_and_styles():
    z = zipfile.ZipFile(io.BytesIO(wb_bytes()))
    sh = ET.fromstring(z.read("xl/worksheets/sheet2.xml"))
    rows = sh.find("m:sheetData", NS).findall("m:row", NS)
    c = {cell.get("r"): cell for r in rows for cell in r}
    assert c["B2"].find("m:v", NS).text == "1.5" and c["B2"].get("t") is None
    assert abs(float(c["C2"].find("m:v", NS).text) - x.serial(datetime(2026, 11, 4, 19, 40))) < 1e-9
    assert c["A2"].get("t") == "s"
    assert sh.find("m:sheetViews/m:sheetView/m:pane", NS).get("state") == "frozen"
    assert len(sh.findall("m:conditionalFormatting", NS)) == 3
    assert sh.find("m:tableParts", NS).get("count") == "1"


def test_styles_counts_consistent():
    z = zipfile.ZipFile(io.BytesIO(wb_bytes()))
    st = ET.fromstring(z.read("xl/styles.xml"))
    for tag in ("fonts", "fills", "cellXfs", "dxfs", "numFmts"):
        el = st.find(f"m:{tag}", NS)
        assert int(el.get("count")) == len(list(el))
    nfonts = len(list(st.find("m:fonts", NS)))
    nfills = len(list(st.find("m:fills", NS)))
    for xf in st.find("m:cellXfs", NS):
        assert int(xf.get("fontId")) < nfonts and int(xf.get("fillId")) < nfills
