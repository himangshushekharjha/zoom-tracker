"""Minimal stdlib-only XLSX writer (zipfile + hand-written SpreadsheetML).

Supports: shared strings, a small named style set, number formats, Excel Tables (ListObjects), conditional
formatting (data bars, 3-colour scale, cell-equals), freeze panes, column widths, merged-free sheets.

Usage:
    wb = Workbook([Sheet("People", rows, widths=[20, 8], freeze=(1, 1), table="tPeople",
                         cond=[DataBar("F2:F9", "FF638EC6")])])
    data = wb.to_bytes()

Cells are None, str, bool, int/float, datetime (aware -> converted by `serial`; naive taken as given) or
`C(value, style)` to force a named style. Dates are written as Excel serial numbers.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from xml.sax.saxutils import escape as _esc

EPOCH = datetime(1899, 12, 30)
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")

# name -> (font, fill, numFmtId, wrap, halign)
FONTS = ["<font><sz val=\"11\"/><name val=\"Calibri\"/></font>",
         "<font><b/><sz val=\"11\"/><name val=\"Calibri\"/></font>",
         "<font><b/><sz val=\"16\"/><name val=\"Calibri\"/></font>",
         "<font><i/><sz val=\"10\"/><color rgb=\"FF666666\"/><name val=\"Calibri\"/></font>"]
FILLS = ["<fill><patternFill patternType=\"none\"/></fill>", "<fill><patternFill patternType=\"gray125\"/></fill>"]
NUMFMTS = {164: "hh:mm", 165: "yyyy-mm-dd hh:mm", 166: "0.0", 167: "yyyy-mm-dd hh:mm:ss", 168: "hh:mm:ss"}
# Timeline/legend colours (ARGB)
LEG = {"leg1": "FFE5E7EB", "leg2": "FF7FB3EA", "leg4": "FFF59E0B"}
HEADER_FILL = "FFD9E2F3"
SECTION_FILL = "FFEEF2F7"
# style name -> (fontId, fillColor|None, numFmtId, wrap, halign)
STYLES = {
    "default": (0, None, 0, False, None),
    "bold": (1, None, 0, False, None),
    "title": (2, None, 0, False, None),
    "note": (3, None, 0, False, None),
    "header": (1, HEADER_FILL, 0, True, None),
    "section": (1, SECTION_FILL, 0, False, None),
    "wrap": (0, None, 0, True, None),
    "time": (0, None, 164, False, None),
    "datetime": (0, None, 165, False, None),
    "datetime_s": (0, None, 167, False, None),
    "time_s": (0, None, 168, False, None),
    "min": (0, None, 166, False, None),
    "pct": (0, None, 9, False, None),
    "int": (0, None, 1, False, None),
    "center": (0, None, 0, False, "center"),
    "leg1": (0, LEG["leg1"], 0, False, "center"),
    "leg2": (0, LEG["leg2"], 0, False, "center"),
    "leg4": (0, LEG["leg4"], 0, False, "center"),
}
STYLE_IDS = {name: i for i, name in enumerate(STYLES)}
# dxf name -> (fill ARGB, white font?)
DXFS = {"leg1": (LEG["leg1"], False), "leg2": (LEG["leg2"], False), "leg4": (LEG["leg4"], False),
        "bad": ("FFFBD5D5", False)}
DXF_IDS = {name: i for i, name in enumerate(DXFS)}


def col_letter(idx: int) -> str:
    """0-based column index -> A, B, ..., Z, AA, ..., AZ, BA."""
    if idx < 0:
        raise ValueError("negative column")
    s = ""
    idx += 1
    while idx:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def cell_ref(row: int, col: int) -> str:
    """0-based (row, col) -> 'A1' style."""
    return f"{col_letter(col)}{row + 1}"


def serial(dt: datetime) -> float:
    """Datetime -> Excel serial. Aware datetimes are used as wall-clock in their own tz (callers pass the report's zone)."""
    naive = dt.replace(tzinfo=None)
    d = naive - EPOCH
    return d.days + d.seconds / 86400 + d.microseconds / 86400e6


def clean(s: str) -> str:
    return _ILLEGAL.sub("", s)


def xml_text(s: str) -> str:
    return _esc(clean(s))


def attr(s: str) -> str:
    return _esc(clean(s), {'"': "&quot;"})


@dataclass
class C:
    value: object
    style: str = "default"


@dataclass
class DataBar:
    ref: str
    color: str = "FF638EC6"


@dataclass
class ColorScale3:
    ref: str
    low: str = "FFF8696B"
    mid: str = "FFFFEB84"
    high: str = "FF63BE7B"


@dataclass
class CellEquals:
    ref: str
    value: int
    dxf: str


@dataclass
class Expression:
    """Highlight cells of `ref` where the formula (relative to the top-left cell) is true, e.g. whole rows."""
    ref: str
    formula: str
    dxf: str


@dataclass
class Sheet:
    name: str
    rows: list
    widths: list = field(default_factory=list)
    freeze: tuple = (0, 0)          # (rows, cols) frozen
    table: str | None = None        # table name; header = first row of `rows` unless table_row is set
    table_row: int = 0
    table_cols: int | None = None   # defaults to the width of the header row
    cond: list = field(default_factory=list)
    row_heights: dict = field(default_factory=dict)

    def table_ref(self) -> str | None:
        if not self.table:
            return None
        hdr = self.rows[self.table_row]
        n = self.table_cols or len(hdr)
        data_rows = len(self.rows) - self.table_row - 1
        last = self.table_row + max(data_rows, 1)  # a table needs at least one data row
        return f"{cell_ref(self.table_row, 0)}:{cell_ref(last, n - 1)}"


def safe_sheet_name(name: str) -> str:
    return re.sub(r"[\\/?*\[\]:]", "-", name)[:31]


class _Strings:
    def __init__(self):
        self.idx: dict[str, int] = {}
        self.items: list[str] = []
        self.count = 0

    def add(self, s: str) -> int:
        s = clean(s)
        self.count += 1
        if s not in self.idx:
            self.idx[s] = len(self.items)
            self.items.append(s)
        return self.idx[s]

    def xml(self) -> str:
        out = []
        for s in self.items:
            sp = " xml:space=\"preserve\"" if (s != s.strip() or "\n" in s or "  " in s) else ""
            out.append(f"<si><t{sp}>{_esc(s)}</t></si>")
        return ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                f"<sst xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" count=\"{self.count}\" "
                f"uniqueCount=\"{len(self.items)}\">{''.join(out)}</sst>")


NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
HDR = "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"


def styles_xml() -> str:
    fills = list(FILLS)
    fill_id = {}
    for name, (_, color, _, _, _) in STYLES.items():
        if color and color not in fill_id:
            fill_id[color] = len(fills)
            fills.append(f"<fill><patternFill patternType=\"solid\"><fgColor rgb=\"{color}\"/>"
                         f"<bgColor indexed=\"64\"/></patternFill></fill>")
    xfs = []
    for name, (font, color, fmt, wrap, hal) in STYLES.items():
        fid = fill_id.get(color, 0)
        al = ""
        if wrap or hal:
            al = ("<alignment" + (f" horizontal=\"{hal}\"" if hal else "") + " vertical=\"top\""
                  + (" wrapText=\"1\"" if wrap else "") + "/>")
        xfs.append(f"<xf numFmtId=\"{fmt}\" fontId=\"{font}\" fillId=\"{fid}\" borderId=\"0\" xfId=\"0\""
                   f"{' applyNumberFormat=\"1\"' if fmt else ''}{' applyFont=\"1\"' if font else ''}"
                   f"{' applyFill=\"1\"' if fid else ''}{' applyAlignment=\"1\"' if al else ''}"
                   + (f">{al}</xf>" if al else "/>"))
    nf = "".join(f"<numFmt numFmtId=\"{i}\" formatCode=\"{attr(c)}\"/>" for i, c in NUMFMTS.items())
    dxfs = "".join(
        ("<dxf>" + ("<font><color rgb=\"FFFFFFFF\"/></font>" if white else "") +
         f"<fill><patternFill patternType=\"solid\"><fgColor rgb=\"{c}\"/><bgColor rgb=\"{c}\"/></patternFill></fill></dxf>")
        for c, white in DXFS.values())
    return (f"{HDR}<styleSheet xmlns=\"{NS}\"><numFmts count=\"{len(NUMFMTS)}\">{nf}</numFmts>"
            f"<fonts count=\"{len(FONTS)}\">{''.join(FONTS)}</fonts><fills count=\"{len(fills)}\">{''.join(fills)}</fills>"
            "<borders count=\"1\"><border><left/><right/><top/><bottom/><diagonal/></border></borders>"
            "<cellStyleXfs count=\"1\"><xf numFmtId=\"0\" fontId=\"0\" fillId=\"0\" borderId=\"0\"/></cellStyleXfs>"
            f"<cellXfs count=\"{len(xfs)}\">{''.join(xfs)}</cellXfs>"
            "<cellStyles count=\"1\"><cellStyle name=\"Normal\" xfId=\"0\" builtinId=\"0\"/></cellStyles>"
            f"<dxfs count=\"{len(DXFS)}\">{dxfs}</dxfs>"
            "<tableStyles count=\"0\" defaultTableStyle=\"TableStyleMedium2\" defaultPivotStyle=\"PivotStyleLight16\"/>"
            "</styleSheet>")


def _cell_xml(r: int, c: int, v, sst: _Strings, header: bool = False) -> str:
    style = "header" if header else "default"
    if isinstance(v, C):
        style, v = v.style, v.value
    if v is None or v == "":
        return f"<c r=\"{cell_ref(r, c)}\" s=\"{STYLE_IDS[style]}\"/>" if style != "default" else ""
    ref = cell_ref(r, c)
    if isinstance(v, bool):
        return f"<c r=\"{ref}\" s=\"{STYLE_IDS[style]}\" t=\"b\"><v>{int(v)}</v></c>"
    if isinstance(v, datetime):
        if style == "default":
            style = "datetime"
        return f"<c r=\"{ref}\" s=\"{STYLE_IDS[style]}\"><v>{serial(v):.10f}</v></c>"
    if isinstance(v, (int, float)):
        txt = repr(int(v)) if isinstance(v, int) else repr(round(float(v), 6))
        return f"<c r=\"{ref}\" s=\"{STYLE_IDS[style]}\"><v>{txt}</v></c>"
    return f"<c r=\"{ref}\" s=\"{STYLE_IDS[style]}\" t=\"s\"><v>{sst.add(str(v))}</v></c>"


def sheet_xml(sh: Sheet, sst: _Strings, has_table: bool) -> str:
    ncols = max((len(r) for r in sh.rows), default=1)
    last = cell_ref(max(len(sh.rows), 1) - 1, ncols - 1)
    fr, fc = sh.freeze
    view = "<sheetViews><sheetView workbookViewId=\"0\">"
    if fr or fc:
        tl = cell_ref(fr, fc)
        pane = "bottomRight" if fr and fc else "bottomLeft" if fr else "topRight"
        view += (f"<pane{f' xSplit=\"{fc}\"' if fc else ''}{f' ySplit=\"{fr}\"' if fr else ''} topLeftCell=\"{tl}\" "
                 f"activePane=\"{pane}\" state=\"frozen\"/><selection pane=\"{pane}\"/>")
    view += "</sheetView></sheetViews>"
    cols = ""
    if sh.widths:
        cols = "<cols>" + "".join(
            f"<col min=\"{i + 1}\" max=\"{i + 1}\" width=\"{w}\" customWidth=\"1\"/>" for i, w in enumerate(sh.widths)) + "</cols>"
    rows = []
    n_rows = len(sh.rows)
    if sh.table:
        n_rows = max(n_rows, sh.table_row + 2)
    for r in range(n_rows):
        row = sh.rows[r] if r < len(sh.rows) else []
        hdr = sh.table is not None and r == sh.table_row
        cells = "".join(_cell_xml(r, c, v, sst, hdr) for c, v in enumerate(row))
        ht = f" ht=\"{sh.row_heights[r]}\" customHeight=\"1\"" if r in sh.row_heights else ""
        rows.append(f"<row r=\"{r + 1}\"{ht}>{cells}</row>")
    cf = []
    prio = 1
    for rule in sh.cond:
        if isinstance(rule, DataBar):
            body = (f"<cfRule type=\"dataBar\" priority=\"{prio}\"><dataBar><cfvo type=\"min\"/><cfvo type=\"max\"/>"
                    f"<color rgb=\"{rule.color}\"/></dataBar></cfRule>")
        elif isinstance(rule, ColorScale3):
            body = (f"<cfRule type=\"colorScale\" priority=\"{prio}\"><colorScale><cfvo type=\"min\"/>"
                    f"<cfvo type=\"percentile\" val=\"50\"/><cfvo type=\"max\"/><color rgb=\"{rule.low}\"/>"
                    f"<color rgb=\"{rule.mid}\"/><color rgb=\"{rule.high}\"/></colorScale></cfRule>")
        elif isinstance(rule, Expression):
            body = (f"<cfRule type=\"expression\" dxfId=\"{DXF_IDS[rule.dxf]}\" priority=\"{prio}\">"
                    f"<formula>{_esc(rule.formula)}</formula></cfRule>")
        else:
            body = (f"<cfRule type=\"cellIs\" dxfId=\"{DXF_IDS[rule.dxf]}\" priority=\"{prio}\" operator=\"equal\">"
                    f"<formula>{rule.value}</formula></cfRule>")
        cf.append(f"<conditionalFormatting sqref=\"{rule.ref}\">{body}</conditionalFormatting>")
        prio += 1
    tparts = "<tableParts count=\"1\"><tablePart r:id=\"rId1\"/></tableParts>" if has_table else ""
    return (f"{HDR}<worksheet xmlns=\"{NS}\" xmlns:r=\"{RNS}\"><dimension ref=\"A1:{last}\"/>{view}"
            f"<sheetFormatPr defaultRowHeight=\"15\"/>{cols}<sheetData>{''.join(rows)}</sheetData>"
            f"{''.join(cf)}<pageMargins left=\"0.7\" right=\"0.7\" top=\"0.75\" bottom=\"0.75\" header=\"0.3\" footer=\"0.3\"/>"
            f"{tparts}</worksheet>")


def table_xml(sh: Sheet, table_id: int) -> str:
    hdr = sh.rows[sh.table_row]
    n = sh.table_cols or len(hdr)
    names = []
    for i in range(n):
        v = hdr[i]
        v = v.value if isinstance(v, C) else v
        names.append(str(v))
    if len({x.lower() for x in names}) != n:
        raise ValueError(f"table {sh.table}: duplicate column names")
    ref = sh.table_ref()
    cols = "".join(f"<tableColumn id=\"{i + 1}\" name=\"{attr(nm)}\"/>" for i, nm in enumerate(names))
    return (f"{HDR}<table xmlns=\"{NS}\" id=\"{table_id}\" name=\"{sh.table}\" displayName=\"{sh.table}\" ref=\"{ref}\" "
            f"totalsRowShown=\"0\"><autoFilter ref=\"{ref}\"/><tableColumns count=\"{n}\">{cols}</tableColumns>"
            "<tableStyleInfo name=\"TableStyleMedium2\" showFirstColumn=\"0\" showLastColumn=\"0\" "
            "showRowStripes=\"1\" showColumnStripes=\"0\"/></table>")


class Workbook:
    def __init__(self, sheets: list[Sheet]):
        self.sheets = sheets

    def to_bytes(self) -> bytes:
        for sh in self.sheets:
            sh.name = safe_sheet_name(sh.name)
        sst = _Strings()
        parts: list[tuple[str, str]] = []
        n = len(self.sheets)
        ct = ["<Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/>",
              "<Override PartName=\"/xl/styles.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml\"/>",
              "<Override PartName=\"/xl/sharedStrings.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml\"/>"]
        wb_sheets, wb_rels = [], []
        table_id = 0
        for i, sh in enumerate(self.sheets, 1):
            has_table = sh.table is not None
            parts.append((f"xl/worksheets/sheet{i}.xml", sheet_xml(sh, sst, has_table)))
            ct.append(f"<Override PartName=\"/xl/worksheets/sheet{i}.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/>")
            wb_sheets.append(f"<sheet name=\"{attr(sh.name)}\" sheetId=\"{i}\" r:id=\"rId{i}\"/>")
            wb_rels.append(f"<Relationship Id=\"rId{i}\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet{i}.xml\"/>")
            if has_table:
                table_id += 1
                parts.append((f"xl/tables/table{table_id}.xml", table_xml(sh, table_id)))
                ct.append(f"<Override PartName=\"/xl/tables/table{table_id}.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.table+xml\"/>")
                parts.append((f"xl/worksheets/_rels/sheet{i}.xml.rels",
                              f"{HDR}<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
                              f"<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/table\" Target=\"../tables/table{table_id}.xml\"/></Relationships>"))
        wb_rels.append(f"<Relationship Id=\"rId{n + 1}\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles\" Target=\"styles.xml\"/>")
        wb_rels.append(f"<Relationship Id=\"rId{n + 2}\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings\" Target=\"sharedStrings.xml\"/>")
        parts.append(("xl/workbook.xml", f"{HDR}<workbook xmlns=\"{NS}\" xmlns:r=\"{RNS}\"><bookViews><workbookView/></bookViews>"
                      f"<sheets>{''.join(wb_sheets)}</sheets></workbook>"))
        parts.append(("xl/_rels/workbook.xml.rels", f"{HDR}<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">{''.join(wb_rels)}</Relationships>"))
        parts.append(("xl/styles.xml", styles_xml()))
        parts.append(("xl/sharedStrings.xml", sst.xml()))  # after sheets: strings are collected while rendering them
        parts.append(("_rels/.rels", f"{HDR}<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
                      "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>"))
        parts.insert(0, ("[Content_Types].xml", f"{HDR}<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">"
                         "<Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>"
                         "<Default Extension=\"xml\" ContentType=\"application/xml\"/>" + "".join(ct) + "</Types>"))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for name, xml in parts:
                zi = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, xml.encode("utf-8", "replace"))
        return buf.getvalue()
