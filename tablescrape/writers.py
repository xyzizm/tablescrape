"""
Writing rows out.

Adding a format = one class with `write(rows, path)` plus a registry line.
"""

from __future__ import annotations

import csv
import json
from typing import Dict, List, Protocol, Sequence


_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _spreadsheet_safe(value):
    """Keep untrusted text from becoming a formula in Excel-like clients."""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip()
    if value.startswith(("\t", "\r", "\n")) or stripped.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


class Writer(Protocol):
    name: str
    extension: str

    def write(self, rows: Sequence[dict], path: str) -> int: ...


def _columns(rows: Sequence[dict]) -> List[str]:
    """
    Column order = order fields first appeared.

    dict preserves insertion order in Python 3.7+, so this follows the
    order the user wrote in their config — which is what they expect to
    see in the spreadsheet.
    """
    seen: Dict[str, None] = {}
    for row in rows:
        for key in row:
            seen.setdefault(key, None)
    return list(seen)


class CsvWriter:
    name = "csv"
    extension = ".csv"

    def __init__(self, delimiter: str = ",", encoding: str = "utf-8-sig"):
        # utf-8-sig by default: without the BOM, Excel mangles Cyrillic.
        self.delimiter = delimiter
        self.encoding = encoding

    def write(self, rows: Sequence[dict], path: str) -> int:
        columns = _columns(rows)
        with open(path, "w", newline="", encoding=self.encoding) as fh:
            writer = csv.DictWriter(
                fh, fieldnames=columns, delimiter=self.delimiter
            )
            writer.writerow({column: _spreadsheet_safe(column) for column in columns})
            for row in rows:
                writer.writerow({
                    column: _spreadsheet_safe(row.get(column, ""))
                    for column in columns
                })
        return len(rows)


class JsonWriter:
    name = "json"
    extension = ".json"

    def __init__(self, indent: int = 2):
        self.indent = indent

    def write(self, rows: Sequence[dict], path: str) -> int:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(list(rows), fh, ensure_ascii=False, indent=self.indent)
        return len(rows)


class XlsxWriter:
    name = "xlsx"
    extension = ".xlsx"

    # Hard limit in the xlsx format. openpyxl will happily write more, and
    # then Excel refuses to open the file — with no useful error.
    MAX_CELL_LENGTH = 32767

    def __init__(self, sheet_name: str = "Data", freeze_header: bool = True):
        self.sheet_name = sheet_name
        self.freeze_header = freeze_header

    def _cell(self, value):
        """Neutralize formulas and truncate text so the workbook stays safe."""
        value = _spreadsheet_safe(value)
        if isinstance(value, str) and len(value) > self.MAX_CELL_LENGTH:
            return value[: self.MAX_CELL_LENGTH - 1] + "…"
        return value

    def write(self, rows: Sequence[dict], path: str) -> int:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font
        except ImportError:
            raise RuntimeError(
                "xlsx output needs openpyxl — install it with: pip install openpyxl"
            ) from None

        columns = _columns(rows)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = self.sheet_name

        sheet.append([self._cell(column) for column in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)

        for row in rows:
            sheet.append([self._cell(row.get(c, "")) for c in columns])

        # Width by longest value, capped so one long description does not
        # produce a 400-character column.
        for index, column in enumerate(columns, start=1):
            longest = max(
                [len(str(column))]
                + [len(str(row.get(column, ""))) for row in rows]
            )
            sheet.column_dimensions[
                sheet.cell(row=1, column=index).column_letter
            ].width = min(longest + 2, 60)

        if self.freeze_header:
            sheet.freeze_panes = "A2"

        workbook.save(path)
        return len(rows)


WRITERS: Dict[str, type] = {
    CsvWriter.name: CsvWriter,
    JsonWriter.name: JsonWriter,
    XlsxWriter.name: XlsxWriter,
}


def build_writer(spec: dict) -> Writer:
    spec = dict(spec)
    writer_type = spec.pop("type", "csv")
    try:
        writer_class = WRITERS[writer_type]
    except KeyError:
        known = ", ".join(sorted(WRITERS))
        raise ValueError(
            f"Unknown output format '{writer_type}'. Available: {known}"
        ) from None

    spec.pop("path", None)  # path is passed to write(), not to the constructor
    try:
        return writer_class(**spec)
    except TypeError as exc:
        raise ValueError(f"Bad options for '{writer_type}' output: {exc}") from None
