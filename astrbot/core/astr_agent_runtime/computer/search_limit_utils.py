"""Shared bounded output utilities for filesystem and grep searches."""

from __future__ import annotations

_MAX_SEARCH_LINE_COLUMNS = 1000
_MAX_SEARCH_OUTPUT_BYTES = 256 * 1024


def _truncate_utf8_prefix(text: str, max_bytes: int) -> str:
    """Return the longest prefix of text whose UTF-8 encoding fits max_bytes.

    Args:
        text: Source text to clip.
        max_bytes: Maximum UTF-8 byte length allowed.

    Returns:
        UTF-8-valid prefix string no longer than ``max_bytes`` bytes.
    """
    if max_bytes <= 0 or not text:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def truncate_search_line_parts(
    line_body: str,
    max_columns: int = _MAX_SEARCH_LINE_COLUMNS,
) -> str:
    """Truncate a single search result line body to max_columns characters.

    Args:
        line_body: Line text without trailing newline characters.
        max_columns: Maximum retained character columns.

    Returns:
        Line body clipped to at most ``max_columns`` characters.
    """
    if len(line_body) > max_columns:
        return line_body[:max_columns]
    return line_body


def truncate_long_lines(
    text: str,
    *,
    max_columns: int = _MAX_SEARCH_LINE_COLUMNS,
) -> str:
    """Truncate long lines in text without splitting oversized tails first.

    Args:
        text: Raw search output string.
        max_columns: Maximum retained characters per line.

    Returns:
        Text with each line body capped to ``max_columns`` characters.
    """
    if not text:
        return ""
    chunks: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        nl = text.find("\n", pos)
        cr = text.find("\r", pos)
        if cr != -1 and (nl == -1 or cr < nl):
            if cr + 1 < length and text[cr + 1] == "\n":
                raw_end = cr
                next_pos = cr + 2
                ending = "\r\n"
            else:
                raw_end = cr
                next_pos = cr + 1
                ending = "\r"
        elif nl != -1:
            raw_end = nl
            next_pos = nl + 1
            ending = "\n"
        else:
            raw_end = length
            next_pos = length
            ending = ""

        limit_end = pos + max_columns
        body = text[pos : raw_end if raw_end <= limit_end else limit_end]
        chunks.append(f"{body}{ending}")
        pos = next_pos
    return "".join(chunks)


class SearchGroupAccumulator:
    """Incrementally collect grep result groups within count and byte budgets."""

    def __init__(
        self,
        *,
        result_limit: int | None = None,
        has_context: bool = False,
        max_output_bytes: int | None = _MAX_SEARCH_OUTPUT_BYTES,
        max_line_columns: int = _MAX_SEARCH_LINE_COLUMNS,
    ) -> None:
        """Initialize the group accumulator.

        Args:
            result_limit: Optional maximum number of match/context groups.
            has_context: Whether context lines (``-A``/``-B``/``-C``) are included.
            max_output_bytes: Optional maximum UTF-8 bytes of retained output.
            max_line_columns: Maximum retained characters per line.

        Raises:
            ValueError: If ``result_limit`` or ``max_output_bytes`` is less than 1.
        """
        if result_limit is not None and result_limit < 1:
            raise ValueError("`result_limit` must be greater than or equal to 1.")
        if max_output_bytes is not None and max_output_bytes < 1:
            raise ValueError("`max_output_bytes` must be greater than or equal to 1.")
        self.result_limit = result_limit
        self.has_context = has_context
        self.max_output_bytes = max_output_bytes
        self.max_line_columns = max_line_columns
        self.groups: list[str] = []
        self.retained_bytes = 0
        self.truncated = False
        self.truncated_by_bytes = False
        self._current_lines: list[str] = []
        self._current_bytes = 0

    def _add_clipped_first_line(self, line_body: str) -> None:
        assert self.max_output_bytes is not None
        if self.max_output_bytes > 1:
            clipped = _truncate_utf8_prefix(line_body, self.max_output_bytes - 1)
            entry = f"{clipped}\n"
        else:
            entry = _truncate_utf8_prefix(line_body, self.max_output_bytes)
        if not entry:
            return
        if self.has_context:
            self._current_lines.append(entry)
            self._current_bytes += len(entry.encode("utf-8"))
        else:
            self.groups.append(entry)
            self.retained_bytes += len(entry.encode("utf-8"))

    def end_group(self) -> None:
        """Finalize any in-progress context group."""
        if not self._current_lines:
            return
        sep_bytes = 3 if self.groups else 0
        self.groups.append("".join(self._current_lines))
        self.retained_bytes += sep_bytes + self._current_bytes
        self._current_lines.clear()
        self._current_bytes = 0

    def add_line_body(self, line_body: str) -> bool:
        """Add a single line body without trailing newline characters.

        Args:
            line_body: Line body to accumulate.

        Returns:
            ``True`` if collection may continue, ``False`` once limits are reached.
        """
        if self.truncated:
            return False
        if not line_body.strip():
            return True
        if self.has_context and line_body.strip() == "--":
            self.end_group()
            return True

        normalized = f"{truncate_search_line_parts(line_body, self.max_line_columns)}\n"
        line_bytes = len(normalized.encode("utf-8"))

        if not self.has_context:
            if self.result_limit is not None and len(self.groups) >= self.result_limit:
                self.truncated = True
                return False
            if (
                self.max_output_bytes is not None
                and self.retained_bytes + line_bytes > self.max_output_bytes
            ):
                if not self.groups:
                    self._add_clipped_first_line(line_body)
                self.truncated = True
                self.truncated_by_bytes = True
                return False
            self.groups.append(normalized)
            self.retained_bytes += line_bytes
            return True

        if not self._current_lines and (
            self.result_limit is not None and len(self.groups) >= self.result_limit
        ):
            self.truncated = True
            return False

        sep_bytes = 3 if (self.groups and not self._current_lines) else 0
        if (
            self.max_output_bytes is not None
            and self.retained_bytes + sep_bytes + self._current_bytes + line_bytes
            > self.max_output_bytes
        ):
            if not self.groups and not self._current_lines:
                self._add_clipped_first_line(line_body)
            self.end_group()
            self.truncated = True
            self.truncated_by_bytes = True
            return False

        self._current_lines.append(normalized)
        self._current_bytes += line_bytes
        return True

    def add_text(self, text: str, *, end_file_group: bool = False) -> bool:
        """Stream lines from text into the accumulator without copying long tails.

        Args:
            text: Chunk of ripgrep/grep output text.
            end_file_group: Whether to flush an open context group at chunk end.

        Returns:
            ``True`` if collection may continue, ``False`` once limits are reached.
        """
        pos = 0
        length = len(text)
        limit = self.max_line_columns
        while pos < length:
            nl = text.find("\n", pos)
            raw_end = nl if nl != -1 else length
            if raw_end > pos and text[raw_end - 1] == "\r":
                line_end = raw_end - 1
            else:
                line_end = raw_end
            slice_end = line_end if line_end - pos <= limit else pos + limit
            if not self.add_line_body(text[pos:slice_end]):
                return False
            pos = raw_end + 1 if nl != -1 else length
        if end_file_group and self.has_context:
            self.end_group()
        return not self.truncated

    def finish(self) -> tuple[str, bool, bool]:
        """Finalize accumulated output and return truncation metadata.

        Returns:
            Tuple of ``(content, truncated, truncated_by_bytes)``.
        """
        self.end_group()
        separator = "--\n" if self.has_context else ""
        return separator.join(self.groups), self.truncated, self.truncated_by_bytes


def format_search_limit_notice(
    content: str,
    *,
    result_limit: int,
    truncated: bool,
    truncated_by_bytes: bool,
    max_output_bytes: int = _MAX_SEARCH_OUTPUT_BYTES,
) -> str:
    """Format final grep output with an accurate truncation notice when needed.

    Args:
        content: Accumulated search output content.
        result_limit: Requested maximum result group count.
        truncated: Whether output was truncated.
        truncated_by_bytes: Whether truncation happened due to byte limit.
        max_output_bytes: Byte limit reported when ``truncated_by_bytes`` is set.

    Returns:
        Formatted grep tool output string.
    """
    stripped = content.rstrip()
    if not stripped:
        return "No matches found."
    if not truncated:
        return content if content.endswith("\n") else f"{stripped}\n"
    if truncated_by_bytes:
        return f"{stripped}\n\n[Truncated output at {max_output_bytes} bytes limit.]"
    return f"{stripped}\n\n[Truncated to first {result_limit} result groups.]"
