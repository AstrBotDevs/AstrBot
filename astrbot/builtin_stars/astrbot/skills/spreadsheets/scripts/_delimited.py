"""Shared CSV and TSV decoding for validation and XLSX conversion."""

from __future__ import annotations

import codecs
from pathlib import Path

import chardet


def decode_delimited(path: Path, *, delimiter: str | None = None) -> str:
    """Read delimited text without replacing undecodable bytes.

    Args:
        path: Source CSV or TSV file.
        delimiter: Optional separator to check against UTF-16 row structure.

    Returns:
        Decoded text with the original line endings.

    Raises:
        UnicodeError: If decoding fails, is ambiguous, or leaves NUL characters.
    """
    expected = "\t" if path.suffix.lower() == ".tsv" else ","
    text = _decode_delimited(path.read_bytes(), expected=expected, delimiter=delimiter)
    if "\x00" in text:
        raise UnicodeError("Unexpected NUL character in the delimited file.")
    return text


def _decode_delimited(content: bytes, *, expected: str, delimiter: str | None) -> str:
    """Decode CSV or TSV bytes before delimiter and quote detection."""
    if content.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return content.decode("utf-32")
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return content.decode("utf-16")
    if content.startswith(codecs.BOM_UTF8):
        return content.decode("utf-8-sig")

    if b"\x00" in content:
        # The same bytes can represent ",簀," or "Ⰰ|Ⰰ". Empty fields are
        # valid, and even an explicit separator may be absent in one column.
        separators = ",\t;|"
        lines, delimited = [], []
        for encoding in ("utf-16-le", "utf-16-be"):
            try:
                text = content.decode(encoding)
            except UnicodeDecodeError:
                continue
            if "\r" in text or "\n" in text:
                lines.append(text)
            if any(sep in text for sep in separators):
                delimited.append(text)

        if len(lines) == 1 and len(delimited) == 2:
            # When both orders contain separators, require the same separator
            # between populated fields in multiple rows. A swapped U+0D00
            # alone can mimic a carriage return.
            rows = [row for row in lines[0].splitlines() if row.strip()]
            if len(rows) >= 2 and any(
                all(sep in row.strip(sep) for row in rows)
                for sep in (delimiter or separators)
            ):
                return lines[0]
        elif len(lines) == 1 and (not delimited or lines == delimited):
            # Count aligned ASCII characters, not NULs from either order.
            if sum(c.isascii() for c in lines[0]) >= 2:
                return lines[0]
        elif not lines and len(delimited) == 1:
            # Only use field evidence for an uncontested single row.
            text = delimited[0]
            if expected in text and sum(c.isascii() for c in text) >= 2:
                return text
            fields = {
                c
                for c in text
                if c.isascii() and c.isprintable() and c not in separators
            }
            if len(fields) >= 2 or (fields and text.isascii()):
                if any(sep in text.strip(sep) for sep in separators):
                    return text

        raise UnicodeError(
            "Cannot determine the byte order of the delimited file. "
            "Save it as UTF-16 with a BOM or as UTF-8."
        )

    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        encoding = chardet.detect(content).get("encoding")
        if not encoding:
            raise
        return content.decode(encoding)
