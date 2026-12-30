"""Class lists from pasted text, CSV or Excel, saved as <data>/rosters/<slug>.csv for roster.py. Stdlib only.

Uploads are untrusted: every failure is a ListError whose message is shown to the user. `root` is the data folder.
"""
from __future__ import annotations

import codecs
import csv
import io
import os
import posixpath
import re
import tempfile
import threading
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from session_store import _retry, seminar_slug

COLUMNS = ("group", "communicator", "name", "role", "aliases", "listed")
ROLES = ("communicator", "member", "staff", "leader")  # the ones roster.py knows
MAX_UPLOAD = 5 * 1024 * 1024
MAX_UNPACKED = 50 * 1024 * 1024
MAX_ROWS = 5000
MAX_CELLS_PER_ROW = 100
MAX_ALIASES = 20_000  # in one upload; cleaning them is the slow part
MAX_ELEMENTS = 1_000_000  # XML elements in one workbook; a full 5000-row sheet needs far fewer
MAX_NAME = 100
_MAX_RAW = 300    # one value is cut to this before any pattern runs on it
_MAX_CELL = 2000  # a spreadsheet cell; an aliases cell holds several values
_HEADERS = {"name": "name", "full name": "name", "participant": "name", "first name": "first",
            "last name": "last", "surname": "last", "group": "group", "communicator": "communicator",
            "role": "role", "aliases": "aliases", "listed": "listed"}
# an email needs a dotted domain: "Asha@Pune" is a Zoom name. The part before the @ holds no @ and is only tried from its
# own start: otherwise a long value takes a time that grows with its square, and a crafted list keeps the app busy.
_EMAIL_RE = re.compile(r"""<?(?<![^\s<>()\[\],;:"|/@＠])[^\s<>()\[\],;:"|/@＠]+[@＠][^\s<>()\[\],;:"|/@＠.]+(?:\.[^\s<>()\[\],;:"|/@＠.]+)+\.?>?""")
_PHONE_RE = re.compile(r"\+?\(?\d(?:[\W_]{0,4}\d){7,}\)?")  # 8 or more digits with any punctuation between
_EMPTY_BRACKETS_RE = re.compile(r"\([\s+\-]*\)|\[\s*\]|\{\s*\}|<\s*>")
_NUMBERING_RE = re.compile(r"^(?:(?:#\s*\d+|\(\d+\)|\d+\s*[.)\]:]|\d+\s*[-–—](?=\s))\s*)+")
_FORMULA = "=+-@＝＋－＠"  # Excel would run a cell that starts with one of these; no name does
_LOCK = threading.Lock()  # one read-change-write at a time


class ListError(ValueError):
    """The message is shown to the user."""


@dataclass
class ParsedList:
    rows: list          # dicts with the keys in COLUMNS; aliases is "|"-separated
    columns: set        # roster columns the input really had
    duplicates: int
    skipped: int        # rows with no name


# ---- cleaning ------------------------------------------------------------------------------------------

def _visible(value) -> str:
    """One line of text without control or invisible characters (the joiners Indic scripts use stay)."""
    text = str(value or "")[:_MAX_RAW]
    if text.isprintable():  # nothing to take out: looking at each character of a long list is slow
        return " ".join(text.split())
    out = []
    for c in text:
        kind = unicodedata.category(c)
        if c.isspace() or kind == "Cc":
            out.append(" ")
        elif kind not in ("Cf", "Cs") or c in "\u200c\u200d":
            out.append(c)
    return " ".join("".join(out).split())


def _private_removed(text: str) -> str:
    """`text` without emails and phone numbers."""
    if "@" in text or "＠" in text:
        if "." in text:  # an email needs one, and the pattern is the slow step on a crafted value
            text = _EMAIL_RE.sub(" ", text)
        text = text.replace("@", " ").replace("＠", " ")  # "@Asha" keeps the name
    text = _PHONE_RE.sub(" ", text)
    return " ".join(_EMPTY_BRACKETS_RE.sub(" ", text).split())


def _has_letter(text: str) -> bool:
    return any(c.isalpha() for c in text)


def _is_number(word: str) -> bool:
    return not word.isalpha() and any(map(str.isdigit, word)) and all(c.isdigit() or c == "+" or unicodedata.category(c)[0] == "P" for c in word)


def _until_stable(step, text: str) -> str:
    """Removing one thing can expose another ("= 1. Asha"); repeat so that cleaning twice changes nothing."""
    while (new := step(text)) != text:
        text = new
    return text


def _name_step(text: str) -> str:
    text = _NUMBERING_RE.sub("", _private_removed(text))
    words = text.split()
    dropped = {w for w in set(words) if w == "." or _is_number(w)}  # each word once: a long list repeats them
    text = " ".join(w for w in words if w not in dropped)
    text = text.lstrip(_FORMULA + " ,;:.|/)]>•·▪◦‣●*–—")
    return text[:MAX_NAME].rstrip(" ,;:|/(<[{-–—")


def _clean_name(value) -> str:
    """A person's name, or "" when no letter is left."""
    name = _until_stable(_name_step, _visible(value))
    return name if _has_letter(name) else ""


def _clean_value(value) -> str:
    """An alias or communicator. Gentler than a name: Zoom names like "Demo ." and "Asha 2" are kept."""
    def step(text):
        text = _private_removed(text.replace("|", " ")).lstrip(_FORMULA + " ")
        return text[:MAX_NAME].rstrip()

    text = _until_stable(step, _visible(value))
    return text if _has_letter(text) else ""


def _split_aliases(value) -> list:
    return [a.strip() for a in str(value or "").split("|") if a.strip()]


def _join_aliases(values) -> str:
    return "|".join(dict.fromkeys(a for a in map(_clean_value, values) if a))


def _clean_group(value) -> str:
    text = _private_removed(_visible(value))
    text = re.sub(r"^group\s*|\.0+$", "", text, flags=re.I)
    if text.isdigit() and not text.isdecimal():  # "²" would crash roster.load_roster
        return ""
    return _clean_value(text) if _has_letter(text) else text.lstrip(_FORMULA + " ")


def _clean_row(row: dict) -> dict:
    role = str(row.get("role") or "").strip().lower()
    return {"group": _clean_group(row.get("group")), "communicator": _clean_value(row.get("communicator")),
            "name": _clean_name(row.get("name")), "role": role if role in ROLES else "member",
            "aliases": _join_aliases(_split_aliases(row.get("aliases"))),
            "listed": "no" if str(row.get("listed") or "").strip().lower() == "no" else "yes"}


def _key(name: str) -> str:
    """For comparing names: no case or punctuation. Vowel signs (category M) are part of the word."""
    text = unicodedata.normalize("NFKC", name).casefold()
    return " ".join("".join(c for c in text if c.isspace() or unicodedata.category(c)[0] in "LMN").split())


def _tidy(rows) -> ParsedList:
    """Clean every row; drop rows without a name and repeats of a name within one group."""
    out, seen, spelling, duplicates, skipped = [], set(), {}, 0, 0
    for row in map(_clean_row, rows):
        if not row["name"]:
            skipped += 1
            continue
        key = _key(row["name"])
        if (key, row["group"]) in seen:
            duplicates += 1
            continue
        seen.add((key, row["group"]))
        row["name"] = spelling.setdefault(key, row["name"])  # roster.py knows a person by the exact name
        out.append(row)
    return ParsedList(out, set(), duplicates, skipped)


# ---- parsing -------------------------------------------------------------------------------------------

def _csv_rows(text: str, delimiter: str, *, strict: bool = True) -> list:
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=strict))
    except csv.Error:
        raise ListError("Couldn't read the CSV. Check for a quote mark (\") that is never closed.") from None


def _fields(cells: dict) -> dict:
    """{column number: field} if these cells are a header row, else {}."""
    found = {}
    for col, value in cells.items():
        field = _HEADERS.get(" ".join(value[:_MAX_RAW].split()).lower())
        if field and field not in found.values():
            found[col] = field
    return found if {"name", "first"} & set(found.values()) else {}


def _parse_table(table, *, commas: bool = False) -> ParsedList:
    """`table` yields one {column number: text} per line or spreadsheet row. `commas`: they were split on commas."""
    rows, size, width = [], 0, 0
    for cells in table:
        raw_width = len(cells)  # blank cells included
        cells = {col: v[:_MAX_CELL] for col, v in sorted(cells.items()) if v.strip()}
        if not cells:
            continue
        size += sum(map(len, cells.values()))
        if len(rows) > MAX_ROWS + 1:  # already too many, even if the first row is a header
            break
        if len(cells) > MAX_CELLS_PER_ROW or size > MAX_UPLOAD:
            raise ListError("The list is too big. Keep only the columns you need.")
        width = width if rows else raw_width  # of the first row, the header if there is one
        rows.append(cells)
    header = _fields(rows[0]) if rows else {}
    if header:
        del rows[0]
    if len(rows) > MAX_ROWS:
        raise ListError(f"The list has more than {MAX_ROWS} rows.")

    one_column = commas and width == 1 and list(header.values()) == ["name"]
    records, aliases = [], 0
    for cells in rows:
        if one_column:  # a comma in it is part of the name
            record = {"name": ",".join(cells.values())}
        elif header:
            record = {field: cells.get(col, "").strip() for col, field in header.items()}
            record["name"] = record.get("name") or f"{record.get('first', '')} {record.get('last', '')}"
        else:  # drop ids, phone numbers, emails and lone punctuation; the rest is the name
            # a single cell is cleaned once, by _tidy
            record = {"name": " ".join(v for v in cells.values() if len(cells) == 1 or _clean_name(v))}
        aliases += record.get("aliases", "").count("|")
        records.append(record)
    if aliases > MAX_ALIASES:
        raise ListError("The list has too many aliases.")
    parsed = _tidy(records)
    names = {"name", "first", "last"}
    parsed.columns = {"name"} | (set(header.values()) - names)
    return parsed


def parse_text(text: str, *, is_csv: bool = False) -> ParsedList:
    """Pasted text or the text of a file. Tabs always separate cells; commas only in CSV or under a header."""
    if len(text) > MAX_UPLOAD:
        raise ListError("The list is bigger than 5 MB.")
    text = text.replace("\x00", " ")  # csv before Python 3.12 refuses it
    lines = text.splitlines()
    first = next((line for line in lines if line.strip()), "")
    if "\t" not in first:
        comma = is_csv
        if not comma and "," in first:
            comma = bool(_fields(dict(enumerate(next(csv.reader([first[:_MAX_CELL]]), [])))))
        if comma:
            return _parse_table((dict(enumerate(row)) for row in _csv_rows(text, ",")), commas=True)
    elif is_csv:
        return _parse_table(dict(enumerate(row)) for row in _csv_rows(text, "\t"))
    return _parse_table(dict(enumerate(line.split("\t"))) for line in lines)


def _decode(data: bytes) -> str:
    utf16 = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    for encoding in ("utf-8-sig", "utf-16" if utf16 else "cp1252"):
        try:
            text = data.decode(encoding)
        except UnicodeError:
            continue
        if "\x00" not in text:
            return text
    raise ListError("Couldn't read this as text. Save it as CSV (UTF-8) or .xlsx and try again.")


def parse_file(filename: str, data: bytes) -> ParsedList:
    """An uploaded file; only the ending of `filename` is used."""
    ending = str(filename).lower().rpartition(".")[2]
    if ending not in ("csv", "txt", "xlsx"):
        raise ListError("Use a .csv, .txt or .xlsx file.")
    if len(data) > MAX_UPLOAD:
        raise ListError("The file is bigger than 5 MB.")
    try:
        if ending == "xlsx":
            parsed = _parse_table(_xlsx_rows(data))
        else:
            parsed = parse_text(_decode(data), is_csv=ending == "csv")
    except ListError:
        raise
    except Exception:  # zipfile, zlib and expat raise many kinds
        raise ListError("Couldn't read this file. Is it damaged or password-protected?") from None
    if not parsed.rows:
        raise ListError("No names were found in this file.")
    return parsed


# ---- xlsx ----------------------------------------------------------------------------------------------

class _Guard(ET.TreeBuilder):
    """Refuses a DOCTYPE (and so entity tricks) in any encoding, and more elements than memory should hold."""

    def __init__(self, count: list):
        super().__init__()
        self.count = count  # shared by all parts of one workbook

    def start(self, tag, attrs):
        self.count[0] += 1
        if self.count[0] > MAX_ELEMENTS:
            raise ListError("This Excel file is too big. Keep only the columns you need.")
        return super().start(tag, attrs)

    def doctype(self, *_):
        raise ListError("This Excel file contains a DOCTYPE, which is not allowed.")


def _local(element) -> str:
    return element.tag.rpartition("}")[2]


def _xlsx_rows(data: bytes):
    """Rows of the first sheet as {column number: text}."""
    too_big = "This Excel file is too big when unpacked (over 50 MB)."
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise ListError(too_big)
        # other methods can unpack without limit in one step
        if any(i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for i in infos):
            raise ListError("This Excel file uses an unusual compression. Save it again as .xlsx.")
        left, elements = MAX_UNPACKED, [0]

        def xml(name):
            nonlocal left
            parser = ET.XMLParser(target=_Guard(elements))
            with z.open(name) as f:
                while chunk := f.read(65536):
                    left -= len(chunk)
                    if left < 0:
                        raise ListError(too_big)
                    parser.feed(chunk)
            return parser.close()

        rels = {r.get("Id"): r for r in xml("xl/_rels/workbook.xml.rels")}

        def part(rel):
            target = rel.get("Target")
            return posixpath.normpath(target.lstrip("/") if target.startswith("/") else "xl/" + target)

        sheet = next(e for e in xml("xl/workbook.xml").iter() if _local(e) == "sheet")
        first = next(v for k, v in sheet.attrib.items() if k.endswith("}id"))
        shared = []
        for rel in rels.values():
            if rel.get("Type", "").endswith("/sharedStrings"):
                shared = [_string(si) for si in xml(part(rel)) if _local(si) == "si"]
        sheet_root = xml(part(rels[first]))

    for row in (e for e in sheet_root.iter() if _local(e) == "row"):
        cells, col = {}, -1
        for c in (e for e in row if _local(e) == "c"):
            letters = re.match(r"[A-Z]{0,3}", c.get("r", "")).group()
            if letters:
                col = 0
                for letter in letters:
                    col = col * 26 + ord(letter) - 64
                col -= 1
            else:
                col += 1
            cells[col] = _cell_text(c, shared)
        yield cells


def _string(element) -> str:
    """The text of a shared or inline string: its runs joined, without the phonetic guide."""
    out = []
    for child in element:
        if _local(child) == "t":
            out.append(child.text or "")
        elif _local(child) == "r":
            out.extend(t.text or "" for t in child if _local(t) == "t")
    return "".join(out)[:_MAX_CELL]


def _cell_text(c, shared: list) -> str:
    kind = c.get("t", "n")
    if kind == "inlineStr":
        return next((_string(e) for e in c if _local(e) == "is"), "")
    value = next((e.text or "" for e in c if _local(e) == "v"), "")
    if not value or kind == "e":  # #N/A and friends
        return ""
    if kind == "s":
        return shared[int(value)]
    if kind == "n":
        number = float(value)
        if number.is_integer() and abs(number) < 1e18:
            return str(int(number))  # Excel writes long ids and phones as 9.87654321E9
    return value[:_MAX_CELL]


# ---- the saved list ------------------------------------------------------------------------------------

def _path(root: Path, seminar: str) -> Path:
    return Path(root) / "rosters" / f"{seminar_slug(seminar)}.csv"


def _load(path: Path):
    """(header, rows) as stored, extra columns included; ([], []) if there is no file."""
    try:
        data = _retry(path.read_bytes)
    except FileNotFoundError:
        return [], []
    except OSError:
        raise ListError("Couldn't open the class list. Is it open in another program?") from None
    table = _csv_rows(_decode(data), ",", strict=False)
    header = [h.strip().lower() for h in table[0]] if table else []
    return header, [{h: row[i] if i < len(row) else "" for i, h in enumerate(header)} for row in table[1:] if row]


def _write(path: Path, header: list, rows: list) -> None:
    """Atomic, so the recording never sees half a list. With a BOM so that Excel shows every script."""
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, header)
            writer.writeheader()
            writer.writerows(rows)
        _retry(lambda: os.replace(tmp, path))
    except OSError:
        raise ListError("Couldn't save the class list. Close it if it is open in Excel and try again.") from None
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)


def _back_up(path: Path) -> None:
    """Copy the list to <slug>.<time>.bak.csv, never over an earlier backup."""
    if not path.exists():
        return
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    try:
        data = _retry(path.read_bytes)
        n = 1
        while True:
            suffix = "" if n == 1 else f"-{n}"
            try:
                with path.with_name(f"{path.stem}.{stamp}{suffix}.bak.csv").open("xb") as f:
                    f.write(data)
                return
            except FileExistsError:
                n += 1
    except OSError:
        raise ListError("Couldn't back up the old class list, so nothing was changed.") from None


def read(root: Path, seminar: str) -> list:
    """The saved rows ([] without a list), each with every key in COLUMNS."""
    defaults = {"role": "member", "listed": "yes"}
    return [{c: (row.get(c) or "").strip() or defaults.get(c, "") for c in COLUMNS}
            for row in _load(_path(root, seminar))[1] if (row.get("name") or "").strip()]


def _merge(new: list, old: list, columns: set) -> list:
    """`new`, taking the columns the input didn't have from the rows these people had before."""
    before, leads = {}, {}
    for row in old:
        before.setdefault(_key(row["name"]), []).append(row)
        group = _clean_group(row["group"])
        if group and row["communicator"]:
            leads.setdefault(group, set()).add(row["communicator"])
    merged = []
    for row in new:
        rows = before.get(_key(row["name"]))
        if not rows:
            merged.append(row)
            continue
        aliases = _join_aliases(a for r in rows for a in _split_aliases(r["aliases"]))
        if "group" in columns:  # one row in, one row out: prefer the old row of the same group
            rows = [next((r for r in rows if _clean_group(r["group"]) == row["group"]), rows[0])]
        for r in rows:
            kept = {c: row[c] if c in columns else r[c] for c in COLUMNS}
            if "aliases" not in columns:
                kept["aliases"] = aliases
            if "communicator" not in columns and "group" in columns and _clean_group(r["group"]) != row["group"]:
                found = leads.get(row["group"], ())  # they moved: the old communicator no longer applies
                kept["communicator"] = next(iter(found)) if len(found) == 1 else ""
            merged.append(kept)
    return merged


def save(root: Path, seminar: str, rows: list, columns: set) -> int:
    """Replace the list, keeping a backup; returns the number of people. `columns`: those the input had."""
    new = _tidy(rows).rows
    if not new:
        raise ListError("No names to save.")
    path = _path(root, seminar)
    with _LOCK:
        final = _tidy(_merge(new, read(root, seminar), set(columns) | {"name"})).rows
        _back_up(path)
        _write(path, list(COLUMNS), final)
    return len({row["name"] for row in final})


def _person(path: Path, name: str):
    """(header, all rows, this person's rows) for changing aliases."""
    header, rows = _load(path)
    mine = [r for r in rows if (r.get("name") or "").strip() == name.strip() and name.strip()]
    if not mine:
        raise ListError(f"{name} is not on the class list.")
    if "aliases" not in header:
        header.append("aliases")
        for r in rows:
            r["aliases"] = ""
    return header, rows, mine


def add_alias(root: Path, seminar: str, name: str, alias: str) -> bool:
    """Remember that `alias` (a Zoom name) is this person. False if the list already said so."""
    cleaned = _clean_value(alias)
    if not cleaned:
        raise ListError("That alias has no name in it.")
    path = _path(root, seminar)
    with _LOCK:
        header, rows, mine = _person(path, name)
        if any(a.casefold() == cleaned.casefold() for r in mine for a in _split_aliases(r["aliases"])):
            return False
        mine[0]["aliases"] = "|".join([*_split_aliases(mine[0]["aliases"]), cleaned])
        _write(path, header, rows)
        return True


def remove_alias(root: Path, seminar: str, name: str, alias: str) -> None:
    targets = {alias.strip().casefold(), _clean_value(alias).casefold()} - {""}
    path = _path(root, seminar)
    with _LOCK:
        header, rows, mine = _person(path, name)
        changed = False
        for r in mine:
            old = _split_aliases(r["aliases"])
            kept = [a for a in old if a.casefold() not in targets]
            if kept != old:
                r["aliases"], changed = "|".join(kept), True
        if changed:
            _write(path, header, rows)
