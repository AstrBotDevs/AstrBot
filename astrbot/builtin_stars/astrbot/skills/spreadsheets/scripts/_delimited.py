"""Shared CSV and TSV decoding for validation and XLSX conversion."""

from __future__ import annotations

import codecs
from pathlib import Path

import chardet


def decode_delimited(path: Path) -> str:
    """Read delimited text without replacing undecodable bytes.

    Args:
        path: Source CSV or TSV file.

    Returns:
        Decoded text with the original line endings.

    Raises:
        UnicodeError: If decoding fails, is ambiguous, or leaves NUL characters.
    """
    expected = "\t" if path.suffix.lower() == ".tsv" else ","
    text = _decode_delimited(path.read_bytes(), expected=expected)
    if "\x00" in text:
        raise UnicodeError("Unexpected NUL character in the delimited file.")
    return text


def _decode_delimited(content: bytes, *, expected: str) -> str:
    """Decode CSV or TSV bytes before delimiter and quote detection."""
    if content.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return content.decode("utf-32")
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return content.decode("utf-16")
    if content.startswith(codecs.BOM_UTF8):
        return content.decode("utf-8-sig")

    if b"\x00" in content:
        # The same bytes can represent ",簀," or "Ⰰ|Ⰰ". Even repeated
        # separators and line breaks can be byte-swapped field characters.
        # Reject competing structure before considering supporting evidence.
        separators = ",\t;|"
        candidates = []
        for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
            try:
                text = content.decode(encoding)
            except UnicodeDecodeError:
                continue
            # Reading a UTF-32 separator as UTF-16 adds a NUL code unit.
            # Discard that interpretation before checking for ambiguity.
            if "\x00" not in text and any(c in text for c in "\r\n" + separators):
                candidates.append(text)

        if len(candidates) == 1:
            text = candidates[0]
            # Require two aligned ASCII characters in the same byte order.
            if any(c in text for c in ("\r", "\n", expected)):
                if sum(c.isascii() for c in text) >= 2:
                    return text
            else:
                # A non-default separator needs field evidence too. Accept
                # repeated values in all-ASCII rows such as "1;1".
                fields = {
                    c
                    for c in text
                    if c.isascii() and c.isprintable() and c not in separators
                }
                if len(fields) >= 2 or (fields and text.isascii()):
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
