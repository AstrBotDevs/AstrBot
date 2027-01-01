"""Shared CSV and TSV decoding for validation and XLSX conversion."""

from __future__ import annotations

import codecs
from pathlib import Path

import chardet


def decode_delimited(path: Path, *, delimiter: str | None = None) -> str:
    """Read delimited text without replacing undecodable bytes.

    Args:
        path: Source CSV or TSV file.
        delimiter: Explicit separator for inferring UTF-16 byte order, if given.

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
        # U+2C00 and U+7C00 look like separators in the opposite byte order.
        # A file extension alone should not override actual row structure.
        separators = ",\t;|"
        lines, explicit, delimited = [], [], []
        for encoding in ("utf-16-le", "utf-16-be"):
            try:
                text = content.decode(encoding)
            except UnicodeDecodeError:
                continue
            if "\r" in text or "\n" in text:
                lines.append(text)
            if delimiter and delimiter in text:
                explicit.append(text)
            if any(sep in text for sep in separators):
                delimited.append(text)

        candidates = lines or (explicit if len(explicit) == 1 else [])
        if not candidates:
            # A single U+4E00 can look like 'N'. Require distinct printable
            # field characters unless the row is entirely ASCII (e.g. "1;1").
            plausible = []
            for text in delimited:
                fields = {
                    c
                    for c in text
                    if c.isascii() and c.isprintable() and c not in separators
                }
                if len(fields) >= 2 or (fields and text.isascii()):
                    candidates.append(text)
                if fields or (text[0] not in separators and text[-1] not in separators):
                    plausible.append(text)
            # When both byte orders suggest separators, prefer a complete
            # row ("Ⰰ;Ⰰ") over apparent empty fields (",㬀,") as a tie-breaker.
            if not candidates:
                if len(delimited) == 2:
                    candidates = plausible
                else:
                    candidates = [text for text in delimited if expected in text]
        # A user-specified separator may be the only ASCII character.
        if len(candidates) != 1 or (len(explicit) != 1 and content.count(b"\x00") < 2):
            raise UnicodeError("Cannot determine the byte order of the delimited file.")
        return candidates[0]

    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        encoding = chardet.detect(content).get("encoding")
        if not encoding:
            raise
        return content.decode(encoding)
