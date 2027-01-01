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

        # A unique explicit separator can be the only ASCII character.
        # A byte-swapped U+0D00 or U+0A00 must not override it.
        if len(explicit) == 1:
            return explicit[0]

        candidates = []
        if len(lines) == 1:
            if not delimited or delimited == lines:
                candidates = lines
            elif len(delimited) == 2:
                # A swapped character can also mimic a newline. Look for a
                # separator shared by multiple rows before trusting it.
                rows = [row for row in lines[0].splitlines() if row]
                if len(rows) > 1 and any(
                    all(sep in row for row in rows) for sep in separators
                ):
                    candidates = lines
        elif not lines:
            plausible = []
            for text in delimited:
                fields = {
                    c
                    for c in text
                    if c.isascii() and c.isprintable() and c not in separators
                }
                if fields or (text[0] not in separators and text[-1] not in separators):
                    plausible.append(text)
                # A single U+4E00 can look like 'N'. Allow repeated field
                # characters in an entirely ASCII row such as "1;1".
                if len(fields) >= 2 or (fields and text.isascii()):
                    candidates.append(text)

            if len(delimited) == 2:
                # "一刀" swaps to "NR", so ASCII alone cannot break a tie.
                # Preserve empty outer columns only with supporting structure:
                # the same separator surrounds the data and occurs in both orders.
                if len(plausible) <= 1:
                    candidates = plausible
                else:
                    shared = set(separators).intersection(*delimited)
                    candidates = [
                        text
                        for text in candidates
                        if text[0] == text[-1] and text[0] in shared
                    ]
            elif not candidates:
                candidates = [text for text in delimited if expected in text]

        if len(candidates) != 1 or content.count(b"\x00") < 2:
            raise UnicodeError(
                "Cannot determine the byte order of the delimited file. "
                "Save it as UTF-16 with a BOM or as UTF-8."
            )
        return candidates[0]

    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        encoding = chardet.detect(content).get("encoding")
        if not encoding:
            raise
        return content.decode(encoding)
