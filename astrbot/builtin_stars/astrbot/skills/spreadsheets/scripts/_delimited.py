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
    expected = delimiter or ("\t" if path.suffix.lower() == ".tsv" else ",")
    text = _decode_delimited(path.read_bytes(), expected=ord(expected))
    if "\x00" in text:
        raise UnicodeError("Unexpected NUL character in the delimited file.")
    return text


def _decode_delimited(content: bytes, *, expected: int) -> str:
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
