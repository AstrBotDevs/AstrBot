"""Text decoding and bounded reads shared by local computer operations."""

from __future__ import annotations

import locale
import os
from asyncio import to_thread

_TEXT_ENCODINGS = (
    "utf-8-sig",
    "utf-8",
    "gb18030",
    "utf-16",
    "utf-16-le",
    "utf-16-be",
    "utf-32",
    "utf-32-le",
    "utf-32-be",
)
_UTF_BOMS = (
    b"\xef\xbb\xbf",
    b"\xff\xfe",
    b"\xfe\xff",
    b"\xff\xfe\x00\x00",
    b"\x00\x00\xfe\xff",
)


def _looks_like_text(decoded: str) -> bool:
    if not decoded:
        return True

    disallowed = 0
    printable = 0
    for char in decoded:
        if char in "\n\r\t\f\b":
            printable += 1
            continue
        if char.isprintable():
            printable += 1
        code = ord(char)
        if (0 <= code < 32) or (127 <= code < 160):
            disallowed += 1

    total = max(len(decoded), 1)
    return disallowed / total <= 0.02 and printable / total >= 0.85


def detect_text_encoding(sample: bytes) -> str | None:
    if not sample:
        return "utf-8"

    if b"\x00" in sample and not sample.startswith(_UTF_BOMS):
        odd_bytes = sample[1::2]
        even_bytes = sample[0::2]
        odd_zero_ratio = odd_bytes.count(0) / max(len(odd_bytes), 1)
        even_zero_ratio = even_bytes.count(0) / max(len(even_bytes), 1)
        if odd_zero_ratio < 0.8 and even_zero_ratio < 0.8:
            return None

    for encoding in _TEXT_ENCODINGS:
        try:
            decoded = sample.decode(encoding)
        except UnicodeDecodeError as exc:
            # Probe samples can end in the middle of a multibyte sequence.
            # When the decode failure only happens at the sample tail, trim a few
            # bytes and retry so UTF-8 text is not misclassified as binary.
            if exc.start >= len(sample) - 4:
                decoded = ""
                for trim_bytes in range(1, min(4, len(sample)) + 1):
                    try:
                        decoded = sample[:-trim_bytes].decode(encoding)
                        break
                    except UnicodeDecodeError:
                        continue
                if not decoded:
                    continue
            else:
                continue
        if _looks_like_text(decoded):
            return encoding

    return None


def read_local_text_range_sync(
    path: str,
    *,
    encoding: str,
    offset: int | None,
    limit: int | None,
    file_descriptor: int | None = None,
) -> str:
    lines: list[str] = []
    start = 0 if offset is None else offset
    end = None if limit is None else start + limit
    # Normalize CRLF with universal newlines for both paths and safe handles.
    if file_descriptor is None:
        file_obj = open(path, encoding=encoding)
    else:
        file_obj = os.fdopen(
            os.dup(file_descriptor),
            mode="r",
            encoding=encoding,
        )
        file_obj.seek(0)
    with file_obj:
        for index, line in enumerate(file_obj):
            if index < start:
                continue
            if end is not None and index >= end:
                break
            lines.append(line)
    return "".join(lines)


async def read_local_text_range(
    path: str,
    *,
    encoding: str,
    offset: int | None,
    limit: int | None,
    file_descriptor: int | None = None,
) -> str:
    return await to_thread(
        read_local_text_range_sync,
        path,
        encoding=encoding,
        offset=offset,
        limit=limit,
        file_descriptor=file_descriptor,
    )


def _decode_bytes_with_fallback(
    output: bytes | None,
    *,
    preferred_encoding: str | None = None,
) -> str:
    if output is None:
        return ""

    preferred = locale.getpreferredencoding(False) or "utf-8"
    attempted_encodings: list[str] = []

    def _try_decode(encoding: str) -> str | None:
        normalized = encoding.lower()
        if normalized in attempted_encodings:
            return None
        attempted_encodings.append(normalized)
        try:
            return output.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            return None

    for encoding in filter(None, [preferred_encoding, "utf-8", "utf-8-sig"]):
        if decoded := _try_decode(encoding):
            return decoded

    if os.name == "nt":
        # Native commands use the Windows system code page. Python children
        # are forced to UTF-8 by the callers above, so prefer the system code
        # page here instead of guessing GBK for every non-UTF-8 byte sequence.
        for encoding in (preferred, "mbcs", "cp936", "gbk", "gb18030"):
            if decoded := _try_decode(encoding):
                return decoded
    elif decoded := _try_decode(preferred):
        return decoded

    return output.decode("utf-8", errors="replace")


_MAX_SEARCH_LINE_COLUMNS = 1000


def _truncate_long_lines(text: str) -> str:
    output_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        line_ending = ""
        line_body = line
        if line.endswith("\r\n"):
            line_body = line[:-2]
            line_ending = "\r\n"
        elif line.endswith("\n") or line.endswith("\r"):
            line_body = line[:-1]
            line_ending = line[-1]

        if len(line_body) > _MAX_SEARCH_LINE_COLUMNS:
            line_body = line_body[:_MAX_SEARCH_LINE_COLUMNS]

        output_lines.append(f"{line_body}{line_ending}")
    return "".join(output_lines)
