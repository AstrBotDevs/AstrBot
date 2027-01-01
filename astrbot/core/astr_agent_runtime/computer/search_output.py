"""Collect grep output by match group, not by backend chunk or file."""

from collections.abc import Iterable
from io import StringIO

MAX_SEARCH_LINE_COLUMNS = 1000
MAX_SEARCH_MATCHES_PER_FILE = 10_000
MAX_SEARCH_GROUP_BYTES = 64 * 1024
MAX_SEARCH_OUTPUT_BYTES = 1024 * 1024


class SearchOutput:
    def __init__(self, max_groups: int, *, has_context: bool) -> None:
        self.max_groups = max_groups
        self.has_context = has_context
        self.groups = 0
        self._new_group = True
        self._group_bytes = 0
        self._total_bytes = 0
        self._output = StringIO()

    def append(self, chunk: str, *, new_file: bool = False) -> bool:
        """Return False on the first omitted group, not on the last allowed one."""
        if new_file:
            self._new_group = True
        start = 0
        while start < len(chunk):
            end = chunk.find("\n", start)
            if end == -1:
                end = len(chunk)
            body_end = end - 1 if chunk.endswith("\r", start, end) else end
            line = chunk[start : min(body_end, start + MAX_SEARCH_LINE_COLUMNS)]
            ending = chunk[body_end : end + 1]
            start = end + 1
            if self.has_context and line == "--":
                self._new_group = True
                continue
            if not line.strip():
                continue
            if self._new_group or not self.has_context:
                if self.max_groups > 0 and self.groups >= self.max_groups:
                    return False
                if self.has_context and self.groups:
                    self._output.write("--\n")
                    self._total_bytes += 3
                self.groups += 1
                self._new_group = False
                self._group_bytes = 0
            entry = (line + ending).encode("utf-8", errors="replace")
            if (
                self._group_bytes + len(entry) > MAX_SEARCH_GROUP_BYTES
                or self._total_bytes + len(entry) > MAX_SEARCH_OUTPUT_BYTES
            ):
                return False
            self._output.write(line)
            self._output.write(ending)
            self._group_bytes += len(entry)
            self._total_bytes += len(entry)
        return True

    def text(self) -> str:
        return self._output.getvalue()


def bounded_join(
    chunks: Iterable[str],
    *,
    max_groups: int,
    has_context: bool,
    chunks_are_files: bool = False,
) -> tuple[str, bool]:
    """Collect complete lines from rg or per-file strings from python-ripgrep."""
    output = SearchOutput(max_groups, has_context=has_context)
    for chunk in chunks:
        if not output.append(chunk, new_file=chunks_are_files):
            return output.text(), True
    return output.text(), False
