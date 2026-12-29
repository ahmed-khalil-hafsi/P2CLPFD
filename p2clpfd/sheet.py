"""
Read a table out of whatever a buyer has: CSV, TSV, semicolon CSV, Excel
(.xlsx) or JSON. Everything comes back as text cells with their line number;
what the cells mean is :mod:`p2clpfd.model`'s business.
"""

from __future__ import annotations

import csv
import io
import json
import lzma
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional
from xml.etree import ElementTree

from .errors import DataError
from .safety import MOST_BYTES, MOST_CELLS, MOST_COLUMNS


@dataclass
class Table:
    """Rows as {heading: text}, each with the line a person would look at."""

    headings: list[str]
    rows: list[tuple[int, dict[str, str]]]
    #: True when the file writes 1,5 for one and a half.
    decimal_comma: bool = False
    source: str = "data"
    row_word: str = field(default="line")
    #: Text in the file that is not in the table: (where it is, what it says).
    aside: list[tuple[str, str]] = field(default_factory=list)


def read(path: str, sheet: Optional[str] = None) -> Table:
    """
    Read a file by its extension.

    Raises:
        FileNotFoundError: no such file.
        DataError: it is not a table this can read.
    """
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(f"no such file: {path}")
    if file.stat().st_size > MOST_BYTES:
        raise DataError(f"{file.name} is larger than {MOST_BYTES >> 20} MB. Keep only the quotes in it.")
    kind = file.suffix.lower()
    if kind in (".xlsx", ".xlsm"):
        try:
            return _read_xlsx(file, sheet)
        except DataError:
            raise
        except _UNREADABLE as exc:
            raise DataError(f"{file.name} is not a readable Excel file ({exc})") from None
    if kind in (".xls", ".xlsb", ".ods", ".numbers"):
        raise DataError(f"{kind} files are not supported. Save it as .xlsx or .csv.")
    raw = file.read_bytes()
    try:
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")  # what older Excel writes
    if kind == ".json":
        return from_json(text, file.name)
    return from_text(text, file.name)


def from_text(text: str, source: str = "data") -> Table:
    """Parse delimited text. The delimiter is whichever the heading uses."""
    text = text.lstrip("\ufeff")
    top = [line for line in text.splitlines() if line.strip()][:_LOOK_FOR_HEADING]
    if not top:
        raise DataError(f"{source} is empty")
    delimiter = next(
        (d for line in top for d in ",;\t|" if _is_heading(next(csv.reader([line], delimiter=d)))),
        max(",;\t|", key=top[0].count),
    )
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    lines: list[tuple[int, list[str]]] = []
    try:
        for cells in reader:
            lines.append((reader.line_num, cells))
    except csv.Error as exc:
        raise DataError(f"{source}, line {reader.line_num}: {exc}") from None
    table = _tabulate(lines, source, "line", strict=True)
    table.decimal_comma = delimiter == ";"
    return table


def from_json(text: str, source: str = "data") -> Table:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise DataError(f"{source} is not valid JSON: {exc}") from None
    except RecursionError:
        raise DataError(f"{source} is nested too deeply to be a list of quotes") from None
    if isinstance(data, dict) and isinstance(data.get("rows"), list):
        data = data["rows"]
    return from_rows(data, source)


def from_rows(rows: Any, source: str = "data") -> Table:
    """A list of {column: value} objects, the shape an agent writes."""
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise DataError(f"{source} must be a list of row objects, one per quote")
    if not rows:
        raise DataError(f"{source} has no rows")
    headings: dict[str, None] = {}
    for row in rows:
        headings.update(dict.fromkeys(str(k) for k in row))
    cells = [
        (n, {str(k): _cell_text(v) for k, v in row.items()})
        for n, row in enumerate(rows, start=1)
    ]
    return Table(list(headings), cells, source=source, row_word="row")


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return format(value, ".15g") if abs(value) < 1e15 else repr(value)
    if isinstance(value, (list, tuple)):
        return ";".join(_cell_text(v) for v in value)
    return str(value)


#: Lines searched for the heading. Titles, dates and logos often sit above it.
_LOOK_FOR_HEADING = 20


def _is_heading(cells: list[str]) -> bool:
    """Does this line name a part column, and a supplier column or enough others to be a table?"""
    from .model import canonical

    known = {canonical(c) for c in cells}
    return "part" in known and ("supplier" in known or len([c for c in cells if c.strip()]) > 3)


def _tabulate(lines: Iterable[tuple[int, list[str]]], source: str, word: str,
              strict: bool) -> Table:
    lines = [(n, cells) for n, cells in lines if any(c.strip() for c in cells)]
    if not lines:
        raise DataError(f"{source} is empty")
    top = next((i for i, (_, cells) in enumerate(lines[:_LOOK_FOR_HEADING]) if _is_heading(cells)), 0)
    above = _as_text(cells for _, cells in lines[:top])
    lines = lines[top:]
    headings = [h.strip() for h in lines[0][1]]
    while headings and not headings[-1]:
        headings.pop()
    rows = []
    for number, cells in lines[1:]:
        extra = [c for c in cells[len(headings):] if c.strip()]
        if extra or (strict and len(cells) < len(headings)):
            raise DataError(
                f"{source}, {word} {number} has {len(cells)} values but the header has "
                f"{len(headings)} columns. Every row needs one value per column: leave a "
                f"cell empty with a bare delimiter, and quote a value that contains one."
            )
        rows.append((number, {h: c.strip() for h, c in zip(headings, cells) if h}))
    if not rows:
        raise DataError(f"{source} has a header but no rows")
    named = [h for h in headings if h]
    return Table(named, rows, source=source, row_word=word,
                 aside=[("above the table", above)] if above else [])


#: Characters of a text outside the table that are passed on.
_MOST_ASIDE = 2000


def _as_text(lines: Iterable[list[str]]) -> str:
    """Rows as the lines someone would read out."""
    text = "\n".join(filter(None, (" | ".join(c.strip() for c in cells if c.strip()) for cells in lines)))
    return text if len(text) <= _MOST_ASIDE else text[:_MOST_ASIDE].rstrip() + " ..."


# ── Excel ─────────────────────────────────────────────────────────────────
#
# An .xlsx file is a zip of XML, and a flat quote sheet uses a small corner of
# it. Reading that corner here keeps the package free of dependencies.

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _read_xlsx(file: Path, sheet: Optional[str]) -> Table:
    with zipfile.ZipFile(file) as book:
        names = set(book.namelist())
        (target, title), others = _pick_sheet(book, sheet)
        shared = _shared_strings(book) if "xl/sharedStrings.xml" in names else []
        percent = _percent_styles(book) if "xl/styles.xml" in names else set()
        lines = _sheet_lines(book, target, shared, percent, file.name)
        aside = []
        for path, name in others[:_MOST_SHEETS]:
            try:
                text = _as_text(cells for _, cells in _sheet_lines(book, path, shared, percent, name, _MOST_ASIDE))
            except (DataError, *_UNREADABLE):
                text = "(it could not be read)"  # not the sheet that was asked for
            if text:
                aside.append((f"on the sheet {name!r}", text))
        if len(others) > _MOST_SHEETS:
            aside.append((f"on {len(others) - _MOST_SHEETS} more sheets", "(they were not opened)"))
    table = _tabulate(lines, f"{file.name} [{title}]", "row", strict=False)
    table.aside += aside
    return table


#: Other sheets looked at for award rules.
_MOST_SHEETS = 20


def _sheet_lines(book: zipfile.ZipFile, target: str, shared: list[str], percent: set[int], name: str,
                 enough: Optional[int] = None) -> list[tuple[int, list[str]]]:
    """The rows of one sheet, or the first of them once they hold `enough` characters."""
    root = _xml(book, target)
    lines: list[tuple[int, list[str]]] = []
    built = said = 0
    for row in root.iterfind(".//m:sheetData/m:row", _NS):
        cells: list[str] = []
        for cell in row.iterfind("m:c", _NS):
            column = _column_index(cell.get("r", ""), len(cells))
            cells += [""] * (column - len(cells))
            cells.append(_xlsx_value(cell, shared, percent, name))
        built += len(cells)
        if built > MOST_CELLS:
            raise DataError(f"{name} spreads over more than {MOST_CELLS:,} cells. Save only the quotes, or save it as .csv.")
        said += sum(map(len, cells))
        if enough is not None and said > enough:
            lines.append((0, cells))
            break
        lines.append((int(row.get("r", len(lines) + 1)), cells))
    return lines


#: What a damaged or encrypted workbook raises on the way in.
_UNREADABLE = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, OSError, LookupError, ValueError, OverflowError,
               NotImplementedError, RuntimeError, ElementTree.ParseError)


def _xml(book: zipfile.ZipFile, name: str) -> ElementTree.Element:
    """
    One XML file inside the workbook.

    A few kilobytes of zip can unpack to gigabytes, and an XML document type
    can do the same again, so the size is counted while unpacking and a
    document type, which no spreadsheet program writes, is refused.
    """
    with book.open(name) as member:
        data = member.read(MOST_BYTES + 1)
    if len(data) > MOST_BYTES:
        raise DataError(f"{name} in this Excel file unpacks to more than {MOST_BYTES >> 20} MB. "
                        f"Save only the quotes, or save it as .csv.")
    if b"<!DOCTYPE" in data.replace(b"\0", b""):
        raise DataError(f"{name} in this Excel file declares a document type, which no spreadsheet program writes")
    return ElementTree.fromstring(data)


def _pick_sheet(book: zipfile.ZipFile, wanted: Optional[str]) -> tuple[tuple[str, str], list[tuple[str, str]]]:
    """(path, title) of the sheet to read, and of the other visible ones."""
    root = _xml(book, "xl/workbook.xml")
    sheets = [
        (s.get("name", ""), s.get(_REL), s.get("state", "visible"))
        for s in root.iterfind(".//m:sheets/m:sheet", _NS)
    ]
    visible = [s for s in sheets if s[2] == "visible"] or sheets
    if wanted is not None:
        visible = [s for s in sheets if s[0].lower() == wanted.lower()]
        if not visible:
            raise DataError(
                f"no sheet called {wanted!r}. This file has: " + ", ".join(s[0] for s in sheets)
            )
    rels = {
        rel.get("Id"): rel.get("Target", "")
        for rel in _xml(book, "xl/_rels/workbook.xml.rels")
    }

    def located(entry: tuple) -> tuple[str, str]:
        target = rels[entry[1]]
        return (target.lstrip("/") if target.startswith("/") else f"xl/{target}"), entry[0]

    chosen = visible[0]
    others = [located(s) for s in sheets if s is not chosen and s[2] == "visible" and "worksheet" in rels.get(s[1], "")]
    return located(chosen), others


def _shared_strings(book: zipfile.ZipFile) -> list[str]:
    root = _xml(book, "xl/sharedStrings.xml")
    return [
        "".join(t.text or "" for t in _text_runs(item)).strip()
        for item in root.iterfind("m:si", _NS)
    ]


def _text_runs(item: ElementTree.Element) -> Iterable[ElementTree.Element]:
    # Direct text and rich-text runs, but not phonetic guides (m:rPh).
    yield from item.iterfind("m:t", _NS)
    yield from item.iterfind("m:r/m:t", _NS)


def _percent_styles(book: zipfile.ZipFile) -> set[int]:
    """Cell styles that show 0.3 as 30%. The file stores the 0.3."""
    root = _xml(book, "xl/styles.xml")
    codes = {9, 10} | {
        int(f.get("numFmtId", -1))
        for f in root.iterfind(".//m:numFmts/m:numFmt", _NS)
        if "%" in f.get("formatCode", "")
    }
    return {
        i for i, xf in enumerate(root.iterfind("m:cellXfs/m:xf", _NS))
        if int(xf.get("numFmtId", 0)) in codes
    }


def _column_index(ref: str, default: int) -> int:
    letters = re.match(r"[A-Z]+", ref)
    if not letters:
        return default
    index = 0
    for letter in letters.group():
        index = index * 26 + ord(letter) - 64
    if index > MOST_COLUMNS:
        raise DataError(f"cell {ref[:20]} is past the last column Excel has")
    return index - 1


def _xlsx_value(cell: ElementTree.Element, shared: list[str], percent: set[int],
                name: str) -> str:
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find("m:is", _NS)
        return "" if inline is None else "".join(t.text or "" for t in _text_runs(inline)).strip()
    text = cell.findtext("m:v", "", _NS)
    if kind == "s":
        return shared[int(text)].strip() if text else ""
    if kind == "e":
        raise DataError(f"{name}: cell {cell.get('r')} contains the error {text}")
    if kind == "b":
        return "yes" if text == "1" else "no"
    if kind != "n" or not text:
        return text.strip()
    number = float(text)
    if int(cell.get("s", 0)) in percent:
        return format(number * 100, ".12g") + "%"
    return format(number, ".15g") if abs(number) < 1e15 else text
