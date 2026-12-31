#!/usr/bin/env python3
"""Validate spreadsheet structure and common formula failures."""

from __future__ import annotations

import argparse
import codecs
import csv
import json
import zipfile
from pathlib import Path

import chardet
import xlrd
from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries

_EXCEL_ERRORS = {
    "#NULL!",
    "#DIV/0!",
    "#VALUE!",
    "#REF!",
    "#NAME?",
    "#NUM!",
    "#N/A",
    "#GETTING_DATA",
}


def _decode_delimited(content: bytes, *, is_tsv: bool = False) -> str:
    """Decode CSV or TSV bytes before delimiter and quote detection."""
    if content.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return content.decode("utf-32")
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return content.decode("utf-16")
    if content.startswith(codecs.BOM_UTF8):
        return content.decode("utf-8-sig")

    if b"\x00" in content:
        # A character like U+7C00 looks like a pipe in the opposite byte
        # order. Repeated occurrences of that character are still one clue.
        le, be = set(), set()
        view = memoryview(content)
        for first, second in zip(view[::2], view[1::2], strict=False):
            if second == 0:
                le.add(first)
            if first == 0:
                be.add(second)

        # Prefer line breaks and the file's expected delimiter. For other
        # delimiters, even one ASCII field character can be misleading
        # (e.g. U+4E00 looks like 'N'), so require two distinct characters.
        expected = ord("\t" if is_tsv else ",")
        structural, supported = [], []
        for encoding, units in (("utf-16-le", le), ("utf-16-be", be)):
            if expected in units or not units.isdisjoint(b"\r\n"):
                structural.append(encoding)
            elif (
                not units.isdisjoint(b",\t;|")
                and sum(32 <= unit <= 126 and unit not in b",;|" for unit in units) >= 2
            ):
                supported.append(encoding)
        candidates = structural or supported
        if len(candidates) != 1 or content.count(b"\x00") < 2:
            raise UnicodeError("Cannot determine the byte order of the delimited file.")
        return content.decode(candidates[0])

    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        encoding = chardet.detect(content).get("encoding")
        if not encoding:
            raise
        return content.decode(encoding)


def _validate_delimited(path: Path, errors: list[str], warnings: list[str]) -> dict:
    """Validate row widths in a CSV or TSV file.

    Args:
        path: Source file.
        errors: Error accumulator.
        warnings: Warning accumulator.

    Returns:
        Validation statistics.
    """
    text = _decode_delimited(path.read_bytes(), is_tsv=path.suffix.lower() == ".tsv")
    if "\x00" in text:
        raise UnicodeError("Unexpected NUL character in the delimited file.")
    # Match read_text's universal newlines before sampling the delimiter.
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",\t;|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    rows = list(csv.reader(text.splitlines(), delimiter=delimiter))
    if not rows:
        errors.append("The file contains no rows.")
        return {"rows": 0, "columns": 0}
    widths = [len(row) for row in rows]
    expected = max(set(widths), key=widths.count)
    inconsistent = [
        index + 1 for index, width in enumerate(widths) if width != expected
    ]
    if inconsistent:
        warnings.append(
            "Rows with a non-modal column count: "
            + ", ".join(map(str, inconsistent[:20]))
        )
    return {"rows": len(rows), "columns": max(widths, default=0)}


def _validate_xlsx(path: Path, errors: list[str], warnings: list[str]) -> dict:
    """Validate an XLSX-family workbook.

    Args:
        path: Workbook path.
        errors: Error accumulator.
        warnings: Warning accumulator.

    Returns:
        Validation statistics.
    """
    with zipfile.ZipFile(path) as package:
        bad_member = package.testzip()
        names = package.namelist()
    if bad_member:
        errors.append(f"Corrupt ZIP member: {bad_member}")

    keep_vba = path.suffix.lower() in {".xlsm", ".xltm"}
    workbook = load_workbook(
        path,
        read_only=False,
        data_only=False,
        keep_vba=keep_vba,
    )
    if not workbook.worksheets:
        errors.append("Workbook contains no worksheets.")
    if workbook.worksheets and all(
        sheet.sheet_state != "visible" for sheet in workbook.worksheets
    ):
        errors.append("Workbook has no visible worksheet.")

    formula_count = 0
    error_count = 0
    table_names: set[str] = set()
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                value = cell.value
                if cell.data_type == "f":
                    formula_count += 1
                    if "#REF!" in str(value).upper():
                        errors.append(
                            f"Broken formula reference at '{sheet.title}'!{cell.coordinate}"
                        )
                if cell.data_type == "e" or value in _EXCEL_ERRORS:
                    error_count += 1
                    errors.append(
                        f"Excel error {value!r} at '{sheet.title}'!{cell.coordinate}"
                    )

        for table in sheet.tables.values():
            if table.name in table_names:
                errors.append(f"Duplicate table name: {table.name}")
            table_names.add(table.name)
            min_col, min_row, max_col, max_row = range_boundaries(table.ref)
            if (
                min_row < 1
                or min_col < 1
                or max_row > sheet.max_row
                or max_col > sheet.max_column
            ):
                errors.append(f"Table {table.name} has an invalid range: {table.ref}")

        for chart in sheet._charts:
            for series in chart.ser:
                for reference in (
                    getattr(getattr(series, "val", None), "numRef", None),
                    getattr(getattr(series, "cat", None), "numRef", None),
                    getattr(getattr(series, "cat", None), "strRef", None),
                ):
                    formula = getattr(reference, "f", None)
                    if formula and "#REF!" in formula.upper():
                        errors.append(
                            f"Chart in '{sheet.title}' contains a broken source range."
                        )

    contains_vba = "xl/vbaProject.bin" in names
    if keep_vba and not contains_vba:
        warnings.append(
            "Macro-enabled extension is present but no VBA project was found."
        )
    if not keep_vba and contains_vba:
        errors.append("VBA content exists in a non-macro workbook extension.")
    external_links = sum(name.startswith("xl/externalLinks/") for name in names)
    if external_links:
        warnings.append(f"Workbook contains {external_links} external link part(s).")
    workbook.close()
    return {
        "sheets": len(workbook.worksheets),
        "formulas": formula_count,
        "error_cells": error_count,
        "tables": len(table_names),
        "external_links": external_links,
        "contains_vba": contains_vba,
    }


def main() -> int:
    """Run workbook validation.

    Returns:
        Zero for a valid workbook, otherwise one.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Workbook, CSV, or TSV file")
    args = parser.parse_args()
    path = args.input.expanduser().resolve(strict=False)
    if not path.is_file():
        parser.error(f"Input file not found: {path}")

    errors: list[str] = []
    warnings: list[str] = []
    try:
        suffix = path.suffix.lower()
        if suffix in {".csv", ".tsv"}:
            statistics = _validate_delimited(path, errors, warnings)
        elif suffix == ".xls":
            workbook = xlrd.open_workbook(path, on_demand=True)
            statistics = {"sheets": workbook.nsheets, "format": "xls-read-only"}
            workbook.release_resources()
        elif suffix in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
            statistics = _validate_xlsx(path, errors, warnings)
        else:
            raise ValueError(f"Unsupported spreadsheet format: {suffix or '(none)'}")
    except Exception as exc:
        errors.append(str(exc))
        statistics = {}

    result = {
        "valid": not errors,
        "path": str(path),
        "statistics": statistics,
        "errors": errors,
        "warnings": warnings,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
