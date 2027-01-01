"""Markdown 感知分块器

根据 Markdown 标题层级结构进行分块，保持每个章节的语义完整性。
对于超过 chunk_size 的章节，表格按行分块，其余文本使用递归字符分割。
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from io import StringIO
from itertools import chain, islice, pairwise

from .base import BaseChunker
from .recursive import RecursiveCharacterChunker

_MAX_TABLE_CELLS = 4096
_LINE_ENDINGS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
_LINE_BREAK = re.compile(r"\r\n|[" + _LINE_ENDINGS + "]")
_BLOCK_WHITESPACE = " \t" + _LINE_ENDINGS
_INDENTED_CODE = re.compile(r" {4}| {0,3}\t")
_QUOTE_MARKER = re.compile(r" {0,3}>[ \t]?")
# Consume normal marker padding, including mixed spaces and tabs.  Treating
# only the first space as padding makes ``-  >`` and ``-\t>`` leave a different
# container from their indented quoted continuation lines.  Keep the original
# four-space maximum for a plain space run so indented code remains excluded.
_LIST_MARKER = re.compile(
    r" {0,3}(?:[-+*]|[0-9]{1,9}[.)])(?: {1,4}(?:\t[ \t]*)?(?! )|[ \t])"
)
_ATX_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_SECTION_HEADING = re.compile(r" {0,3}(#{1,6})(?!#)[ \t]*(.+)")
# Setext heading underlines and thematic breaks end inline parsing.
# After three markers, a character class matches the rest without keeping
# a backtracking frame for every marker in a long table cell.
_PARAGRAPH_END = re.compile(
    r" {0,3}(?:=+|-+|"
    r"(?:\*[ \t]*){2}\*[* \t]*|"
    r"(?:_[ \t]*){2}_[_ \t]*|"
    r"(?:-[ \t]*){2}-[- \t]*)$"
)
# Capture the full backslash prefix so only an odd run escapes an opener.
_BACKTICK_RUN = re.compile(r"(?<!\\)(\\*)(`+)")

# GFM HTML blocks 1–5 have explicit terminators. Block tags (type 6) and
# standalone tags (type 7) run until a blank line, even past a closing tag.
_BLANK_LINE = re.compile(r"^$")
_HTML_BLOCKS = (
    (
        re.compile(r"<(?:script|pre|style|textarea)(?=[ \t>]|$)", re.IGNORECASE),
        re.compile(r"</(?:script|pre|style|textarea)>", re.IGNORECASE),
    ),
    (re.compile(r"<!--"), re.compile(r"-->")),
    (re.compile(r"<\?"), re.compile(r"\?>")),
    (re.compile(r"<![A-Za-z]"), re.compile(r">")),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>")),
    (
        re.compile(
            r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|"
            r"center|col|colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|"
            r"figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|"
            r"hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|"
            r"ol|optgroup|option|p|param|search|section|summary|table|tbody|"
            r"td|tfoot|th|thead|title|tr|track|ul)(?=[ \t]|/?>|$)",
            re.IGNORECASE,
        ),
        _BLANK_LINE,
    ),
)
_HTML_TAG = re.compile(
    r"</[A-Za-z][A-Za-z0-9-]*[ \t]*>|"
    r"<[A-Za-z][A-Za-z0-9-]*(?:[ \t]+[A-Za-z_:][A-Za-z0-9_.:-]*"
    r"""(?:[ \t]*=[ \t]*(?:'[^']*'|"[^"]*"|[^\s"'=<>`]+))?)*[ \t]*/?>"""
)


def _iter_lines(
    text: str, start: int = 0, end: int | None = None, *, keepends: bool = False
) -> Iterator[str]:
    """Stream text[start:end] with str.splitlines semantics and original offsets."""
    if end is None:
        end = len(text)
    for match in _LINE_BREAK.finditer(text, start, end):
        yield text[start : match.end() if keepends else match.start()]
        start = match.end()
    if start < end:
        yield text[start:end]


def _strip_block(text: str) -> str:
    """Trim outer blank lines without stripping table indentation or row padding."""
    if "|" not in text:
        return text.strip()
    start = len(text) - len(text.lstrip(_BLOCK_WHITESPACE))
    end = len(text.rstrip(_BLOCK_WHITESPACE))
    while start and text[start - 1] in " \t":
        start -= 1
    while end < len(text) and text[end] in " \t":
        end += 1
    return text[start:end]


def _strip_quotes(
    line: str, outer_depth: int = 0, list_indent: int = 0
) -> tuple[str, int]:
    """Leave quotes inside a list for after its continuation indent is removed."""
    depth = end = 0
    while match := _QUOTE_MARKER.match(line, end):
        if list_indent and depth == outer_depth:
            padding_end = end
            while padding_end < len(line) and line[padding_end] in " \t":
                padding_end += 1
            padding = line[end:padding_end]
            if len(padding.expandtabs(4)) >= list_indent:
                break
        end = match.end()
        # A tab after a quote marker is commonly used as its spacing in a
        # list continuation.  Consume adjacent tabs for recognition while
        # leaving the source line unchanged.  Spaces remain governed by the
        # one-space marker rule so four-space indented code stays excluded.
        if list_indent and end < len(line) and line[end] == "\t":
            tab_end = end
            while tab_end < len(line) and line[tab_end] in " \t":
                tab_end += 1
            # Tabs before another quote marker are indentation, not spacing
            # after the quote just consumed.
            if tab_end == len(line) or line[tab_end] != ">":
                end = tab_end
        depth += 1
    return line[end:], depth


@dataclass
class _Heading:
    start: int
    end: int
    level: int
    title: str


@dataclass
class _Section:
    """解析后的 Markdown 章节"""

    heading_path: list[str]
    text: str
    has_body: bool
    title: str = ""


class MarkdownChunker(BaseChunker):
    """Markdown 感知分块器

    按 Markdown 标题层级划分章节，子章节可选继承父级标题作为上下文前缀。

    chunk_size 是每块的目标字符数。为保留完整的表头、分隔行和数据行，
    表头或数据行过长时，表格块可以超过该目标。长度超过 chunk_size 的
    数据行单独成块，短行可合并到同一块中。

    chunk_overlap 仅用于非表格正文的递归切分。表格续块无条件重复完整的
    表头和分隔行，以此代替字符重叠。
    """

    def __init__(
        self,
        chunk_size: int = 1024,
        chunk_overlap: int = 50,
        include_heading_context: bool = True,
        max_heading_depth: int = 4,
        min_chunk_size: int = 0,
        continuation_prefix: str = "...",
    ) -> None:
        """初始化 Markdown 分块器

        Args:
            chunk_size: 每个 chunk 的目标字符数。为保留完整的表头、分隔行和数据行，
                表格分块可能超过此目标。
            chunk_overlap: 仅用于非表格正文递归切分的重叠字符数。
            include_heading_context: 是否在子章节 chunk 前附加父级标题路径
            max_heading_depth: 最大识别的标题深度 (1-6)
            min_chunk_size: 最小 chunk 大小，低于此值的相邻同级 chunk 会被合并
            continuation_prefix: 续接 chunk 的前缀标记（默认 "..."）

        """
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.include_heading_context = include_heading_context
        # Markdown 的 ATX 标题最多支持六级。
        self.max_heading_depth = max(1, min(int(max_heading_depth), 6))
        self.min_chunk_size = min_chunk_size
        self.continuation_prefix = continuation_prefix
        self._fallback_chunker = RecursiveCharacterChunker(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

    async def chunk(self, text: str, **kwargs) -> list[str]:
        """按 Markdown 标题层级分块

        Every table chunk repeats the full header and separator unconditionally.
        Data rows stay intact, and a single oversized row can exceed the target.
        This chunker has no provider limit or repeat cap. Callers must check
        provider-specific token limits on the final embedding input, which may
        also include a document title.

        Args:
            text: Markdown 格式的输入文本
            chunk_size: 覆盖默认的目标字符数。过长的表头或数据行可使分块超出此目标。
            chunk_overlap: 覆盖非表格正文递归切分时的重叠字符数。

        Returns:
            list[str]: 分块后的文本列表

        """
        chunk_size = kwargs.get("chunk_size", self.chunk_size)
        chunk_overlap = kwargs.get("chunk_overlap", self.chunk_overlap)

        if chunk_size <= 0:
            raise ValueError("chunk_size must be greater than 0")
        if chunk_overlap < 0:
            raise ValueError("chunk_overlap must be non-negative")
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be less than chunk_size")

        if not text or not text.strip():
            return []

        # 解析 Markdown 结构
        sections = self._parse_sections(text)
        if not sections and len(text) <= chunk_size:
            return [text]

        raw_chunks = await self._sections_to_chunks(
            sections or [_Section(heading_path=[], text=text, has_body=True)],
            chunk_size,
            chunk_overlap,
        )
        if not sections:
            # Preserve whitespace and recursive chunk boundaries for unheaded text.
            return [content for content, *_ in raw_chunks]

        # 合并纯标题节到下一个有内容的 chunk
        merged = self._merge_heading_only_chunks(raw_chunks, chunk_size)

        # 合并过短的相邻 chunk
        merged = self._merge_short_chunks(merged, chunk_size)

        return merged

    def _estimate_prefix_length(self, heading_path: list[str]) -> int:
        """估算标题上下文前缀的最大长度（用于扣除子块可用空间）"""
        if not self.include_heading_context or not heading_path:
            return 0
        title = " > ".join(heading_path)
        # 续接前缀格式: "{continuation_prefix} {title}\n\n"
        continuation = f"{self.continuation_prefix} {title}\n\n"
        return len(continuation)

    async def _sections_to_chunks(
        self, sections: list[_Section], chunk_size: int, chunk_overlap: int
    ) -> list[tuple[str, bool, list[str], bool]]:
        """Convert parsed sections to (content, has_body, heading_path, is_continuation)."""
        raw_chunks: list[tuple[str, bool, list[str], bool]] = []
        # Reserve at least a quarter of each chunk for new content.
        min_content_size = (chunk_size + 3) // 4

        for section in sections:
            section_text = section.text
            heading_path = section.heading_path
            has_body = section.has_body

            if (
                len(self._build_context_prefix(heading_path)) + len(section_text)
                <= chunk_size
            ):
                raw_chunks.append((section_text, has_body, heading_path, False))
                continue

            prose_size = chunk_size - self._estimate_prefix_length(heading_path)
            # If the ancestors do not fit, reserve space for the current title
            # on prose continuations, including those before the first table.
            use_continuation_path = prose_size < min_content_size
            if use_continuation_path:
                heading_path = []

            # Only the first chunk contains the section's heading line.
            continuation_path = [*heading_path, section.title] if section.title else []
            continuation_size = chunk_size - self._estimate_prefix_length(
                continuation_path
            )
            mark_continuation = continuation_size >= min_content_size
            if not mark_continuation:
                # Keep the current title in preference to ancestors and the marker.
                title = section.title[: max(0, chunk_size - min_content_size - 2)]
                continuation_path = [title] if title else []
                continuation_size = chunk_size - len(
                    self._build_context_prefix(continuation_path)
                )

            continuation = False
            # A table immediately after the heading already has the current title.
            first_path = continuation_path[:-1]
            for block, is_table in self._iter_blocks(
                section,
                chunk_size,
                first_table_size=chunk_size
                - len(self._build_context_prefix(first_path)),
                table_size=continuation_size,
            ):
                if is_table:
                    use_continuation_path = True
                    if not continuation:
                        heading_path = first_path
                    sub_chunks = [block]
                else:
                    size = continuation_size if use_continuation_path else prose_size
                    sub_chunks = await self._fallback_chunker.chunk(
                        block,
                        chunk_size=size,
                        chunk_overlap=chunk_overlap * size // chunk_size,
                    )
                for sub_chunk in sub_chunks:
                    if continuation and use_continuation_path:
                        raw_chunks.append(
                            (sub_chunk, True, continuation_path, mark_continuation)
                        )
                    else:
                        raw_chunks.append((sub_chunk, True, heading_path, continuation))
                    continuation = True

        return raw_chunks

    def _iter_blocks(
        self,
        section: _Section,
        chunk_size: int,
        *,
        first_table_size: int,
        table_size: int,
    ) -> Iterator[tuple[str, bool]]:
        """Yield prose for recursive splitting and table chunks with whole rows."""
        text = section.text
        start = 0
        for table_start, table_end in self._find_table_ranges(text):
            prose = text[start:table_start].strip("\r\n")
            heading = ""
            if not start and section.title and "\n" not in prose:
                heading = prose + "\n"
            elif prose.strip():
                yield prose, False

            rows = _iter_lines(text, table_start, table_end)
            header, separator = next(rows), next(rows)
            # Repeat both lines even when they exceed chunk_size (#12189).
            prefix = f"{header}\n{separator}\n"
            row_size = max(0, table_size - len(prefix))
            first_row_size = first_table_size - len(heading) - len(prefix)
            # When the prefix exceeds twice the space left for rows, batch
            # more data, up to a full prefix's worth as that space vanishes.
            min_data = max(0, len(prefix) - 2 * row_size)
            block = StringIO()
            for row in rows:
                length = block.tell()
                # Only the first batch pays for the literal heading. Always
                # keep its first row, even if those lines alone exceed the target.
                combined = length + 1 + len(row)
                # An oversized data row is kept whole in its own chunk, even
                # when the header itself leaves no target space.
                if len(row) > chunk_size:
                    if length:
                        yield heading + prefix + block.getvalue(), True
                        heading = ""
                        block = StringIO()
                    yield heading + prefix + row, True
                    heading = ""
                    continue
                full = (
                    combined > first_row_size
                    if heading
                    else combined > row_size
                    and (length >= min_data or len(row) >= min_data)
                )
                if length and full:
                    yield heading + prefix + block.getvalue(), True
                    heading = ""
                    block = StringIO()
                if block.tell():
                    block.write("\n")
                block.write(row)
            if block.tell():
                yield heading + prefix + block.getvalue(), True
            start = table_end

        tail = text[start:].lstrip("\r\n") if start else text
        if tail.strip():
            yield tail, False

    def _find_table_ranges(self, text: str) -> Iterator[tuple[int, int]]:
        """Locate tables with at least one data row outside code and raw HTML."""
        if "|" not in text:
            return
        for block in self._iter_structures(text):
            if not isinstance(block, _Heading):
                yield block

    def _iter_structures(self, text: str) -> Iterator[_Heading | tuple[int, int]]:
        """Use the same code-span boundaries for headings and table ranges."""
        table_start = None
        table_container = None
        separator_offset = None
        has_data_row = False
        backticks = self._iter_paragraph_backticks(text)
        paragraph_end = code_width = 0
        last_runs: dict[int, int] = {}
        # Look ahead one line to distinguish "- | n/a" data from the start
        # of a list table. The final empty line closes a table at EOF.
        eof = (len(text), "", False, False, (0, 0, 0))
        lines = chain(self._iter_markdown_lines(text), (eof, eof))
        for current, following in pairwise(lines):
            offset, line, new_block, is_list_marker, container = current
            if offset == separator_offset or (code_width and "`" not in line):
                continue
            next_offset, next_line, next_block, _, _ = following
            # A data row needs just one delimiter. Keep its original text
            # for output without parsing the remaining cells.
            has_cells = (
                "|" in line
                and not _INDENTED_CODE.match(line)
                and next(self._iter_table_cells(line), None) is not None
            )
            if table_start is not None and not new_block and has_cells:
                has_data_row = True
                continue
            starts_table = (
                has_cells
                and not next_block
                and "|" in next_line
                and "-" in next_line
                and not _INDENTED_CODE.match(next_line)
                and self._is_separator(next_line, line)
            )
            if table_start is not None and new_block and has_cells:
                # "- item | value" can be a bare data row. Allow it and the
                # return to the original container, never a change of quote
                # depth or a sibling item of a table inside a list.
                outer, _, inner = container
                if is_list_marker:
                    new_block = (
                        table_container != (outer, 0, 0) or inner != 0 or starts_table
                    )
                else:
                    new_block = container != table_container
            if new_block or not has_cells:
                if table_start is not None and has_data_row:
                    yield table_start, offset
                table_start = None
                has_data_row = False
            if table_start is not None:
                has_data_row = True
            else:
                # Only screen candidates. Once a table starts, backticks in
                # separate data cells cannot form a multiline code span.
                inside_code = bool(code_width)
                # Compact headings (#Title) are supported outside spans, but a
                # bare table cell like "#123 | description" is not a heading.
                if (
                    not inside_code
                    and container == (0, 0, 0)
                    and line.lstrip(" ").startswith("#")
                    and ("|" not in line or _ATX_HEADING.match(line))
                    and (heading := _SECTION_HEADING.fullmatch(line))
                ):
                    # Match one logical line. Keep the original trailing padding
                    # in the heading text without including any line terminator.
                    end = _LINE_BREAK.search(text, offset + len(line))
                    yield _Heading(
                        offset,
                        end.start() if end else len(text),
                        len(heading[1]),
                        heading[2].strip(),
                    )
                if "`" in line and not _ATX_HEADING.match(line):
                    while offset >= paragraph_end:
                        paragraph_end, last_runs = next(backticks)
                    code_width = self._advance_code_span(
                        line, offset, code_width, last_runs
                    )
                if starts_table and not inside_code and not code_width:
                    table_start = offset
                    table_container = container
                    separator_offset = next_offset

    def _is_separator(self, line: str, header: str) -> bool:
        """Validate every delimiter before counting the candidate header."""
        count = 0
        for cell in self._iter_table_cells(line):
            if not re.fullmatch(r":?-+:?", cell.strip()):
                return False
            count += 1
        if not count:
            return False
        cells = self._table_cells(header)
        columns = len(cells) if cells is not None else self._wide_columns(header)
        return count == columns

    def _iter_paragraph_backticks(
        self, text: str
    ) -> Iterator[tuple[int, dict[int, int]]]:
        """Index the last run of each length in one paragraph at a time.

        A second cursor lets us check for a matching closer without buffering
        table rows or rescanning the paragraph for every unmatched opener.
        """
        last: dict[int, int] = {}
        for offset, line, new_block, _, _ in self._iter_markdown_lines(text):
            boundary = (
                not line or _ATX_HEADING.match(line) or _PARAGRAPH_END.match(line)
            )
            if last and (new_block or boundary):
                yield offset, last
                last = {}
            if not boundary and "`" in line:
                for run in _BACKTICK_RUN.finditer(line):
                    last[len(run[2])] = offset + run.start(2)
        if last:
            yield len(text), last

    @staticmethod
    def _advance_code_span(
        line: str, offset: int, width: int, last_runs: dict[int, int]
    ) -> int:
        """Return the open backtick run length at the end of this line, or zero."""
        for run in _BACKTICK_RUN.finditer(line):
            length = len(run[2])
            if width:
                # Backslashes inside a code span are literal.
                if length == width:
                    width = 0
            else:
                # Outside a span an escape consumes the first backtick.
                length -= len(run[1]) % 2
                # An unmatched run is literal, so later runs can still open.
                if last_runs.get(length, -1) > offset + run.start(2):
                    width = length
        return width

    def _wide_columns(self, text: str) -> int:
        """Count wide candidates without storing every cell."""
        text = text.strip()
        if "\\" in text:
            return sum(1 for _ in self._iter_table_cells(text))
        return text.count("|") + 1 - text.startswith("|") - text.endswith("|")

    @classmethod
    def _table_cells(cls, text: str) -> list[str] | None:
        """Return cells, an empty list for prose, or None for a wider row."""
        cells = list(islice(cls._iter_table_cells(text), _MAX_TABLE_CELLS + 1))
        return cells if len(cells) <= _MAX_TABLE_CELLS else None

    @staticmethod
    def _iter_table_cells(text: str) -> Iterator[str]:
        """Split a table line on unescaped pipes after removing container markers.

        A pipe preceded by an odd number of backslashes is escaped cell
        content. After an even run it is a delimiter.
        """
        text = text.strip()
        if re.match(r"#{1,6}[ \t]", text):
            return  # A heading containing pipes cannot introduce a table.
        start = 0
        backslashes = 0
        for index, char in enumerate(text):
            if char == "|" and backslashes % 2 == 0:
                if index:  # Skip the optional leading delimiter.
                    yield text[start:index]
                start = index + 1
            backslashes = backslashes + 1 if char == "\\" else 0
        if 0 < start < len(text):
            yield text[start:]

    def _build_context_prefix(self, heading_path: list[str]) -> str:
        """构建标题路径前缀"""
        if self.include_heading_context and heading_path:
            return " > ".join(heading_path) + "\n\n"
        return ""

    def _apply_heading_context(
        self, heading_path: list[str], content: str, is_continuation: bool
    ) -> str:
        """为 chunk 内容添加标题上下文"""
        if not self.include_heading_context or not heading_path:
            return _strip_block(content)

        title = " > ".join(heading_path)
        if is_continuation:
            return _strip_block(f"{self.continuation_prefix} {title}\n\n{content}")
        return _strip_block(f"{title}\n\n{content}")

    def _merge_heading_only_chunks(
        self,
        raw_chunks: list[tuple[str, bool, list[str], bool]],
        chunk_size: int,
    ) -> list[str]:
        """合并没有实质正文的 chunk 到下一个有正文的 chunk"""

        def normalized_length(value: str) -> int:
            """Count CRLF/CR line endings as one character for merge budgeting."""
            return len(value.replace("\r\n", "\n").replace("\r", "\n"))

        merged: list[str] = []
        pending = ""
        pending_path: list[str] = []
        pending_prefix = ""

        for chunk_text, has_body, heading_path, is_continuation in raw_chunks:
            if not chunk_text:
                continue
            if not has_body:
                if pending and (
                    heading_path[: len(pending_path)] != pending_path
                    or normalized_length(pending_prefix + pending + chunk_text)
                    > chunk_size
                ):
                    merged.append((pending_prefix + pending).strip())
                    pending = ""
                    pending_path = []
                    pending_prefix = ""
                if not pending:
                    pending_path = heading_path
                    pending_prefix = self._build_context_prefix(heading_path)
                pending += chunk_text + "\n\n"
            else:
                if pending:
                    combined = pending_prefix + pending + chunk_text
                    if (
                        heading_path[: len(pending_path)] == pending_path
                        and normalized_length(combined) <= chunk_size
                    ):
                        merged.append(_strip_block(combined))
                    else:
                        merged.append((pending_prefix + pending).strip())
                        merged.append(
                            self._apply_heading_context(
                                heading_path, chunk_text, is_continuation
                            )
                        )
                    pending = ""
                    pending_path = []
                    pending_prefix = ""
                else:
                    merged.append(
                        self._apply_heading_context(
                            heading_path, chunk_text, is_continuation
                        )
                    )

        if pending:
            pending_text = pending.strip()
            if (
                not pending_prefix
                and merged
                and normalized_length(merged[-1] + "\n\n" + pending_text) <= chunk_size
            ):
                merged[-1] = merged[-1] + "\n\n" + pending_text
            else:
                merged.append((pending_prefix + pending_text).strip())

        return [c for c in merged if c.strip()]

    def _merge_short_chunks(self, chunks: list[str], chunk_size: int) -> list[str]:
        """合并过短的相邻 chunk（低于 min_chunk_size）"""
        if self.min_chunk_size <= 0 or len(chunks) <= 1:
            return chunks

        final: list[str] = []
        buf = ""

        for c in chunks:
            if buf:
                combined = buf + "\n\n" + c
                if len(combined) <= chunk_size:
                    buf = combined
                else:
                    final.append(buf)
                    buf = c if len(c) < self.min_chunk_size else ""
                    if len(c) >= self.min_chunk_size:
                        final.append(c)
            elif len(c) < self.min_chunk_size:
                buf = c
            else:
                final.append(c)

        if buf:
            if final and len(final[-1] + "\n\n" + buf) <= chunk_size:
                final[-1] = final[-1] + "\n\n" + buf
            else:
                final.append(buf)

        return final

    def _parse_sections(self, text: str) -> list[_Section]:
        """解析 Markdown 文本为章节列表

        Skip headings inside fenced code and raw HTML blocks.

        Returns:
            list[_Section]: 章节列表

        """
        if "#" not in text:
            return []

        headings = [
            block
            for block in self._iter_structures(text)
            if isinstance(block, _Heading) and block.level <= self.max_heading_depth
        ]

        if not headings:
            return []

        sections: list[_Section] = []

        # 处理第一个标题之前的内容（如果有）
        preamble = _strip_block(text[: headings[0].start])
        if preamble:
            sections.append(_Section(heading_path=[], text=preamble, has_body=True))

        # 维护标题栈来追踪层级路径
        heading_stack: list[_Heading] = []

        for i, heading in enumerate(headings):
            # 更新标题栈
            while heading_stack and heading_stack[-1].level >= heading.level:
                heading_stack.pop()
            heading_stack.append(heading)

            # 获取当前章节的内容范围
            content_start = heading.end
            if i + 1 < len(headings):
                content_end = headings[i + 1].start
            else:
                content_end = len(text)

            # 提取内容（标题行 + 正文）
            heading_line = text[heading.start : heading.end]
            body = _strip_block(text[content_start:content_end])

            # 组合章节文本
            section_text = heading_line
            if body:
                section_text += "\n" + body

            # 构建标题路径
            heading_path = [h.title for h in heading_stack[:-1]]

            sections.append(
                _Section(
                    heading_path=heading_path,
                    text=section_text,
                    has_body=bool(body),
                    title=heading.title,
                )
            )

        return sections

    @staticmethod
    def _iter_markdown_lines(
        text: str,
    ) -> Iterator[tuple[int, str, bool, bool, tuple[int, int, int]]]:
        """Yield source offsets, Markdown content and container boundaries.

        The container records outer quote depth, list indent and inner quote
        depth. Strip prefixes only for recognition. Code and raw HTML
        interrupt a table and hide any headings or block openers inside them.
        """
        fence_pattern = re.compile(r" {0,3}(`{3,}|~{3,})")
        offset = quote_depth = list_quote_depth = 0
        list_indents = [0]
        container = (0, 0, 0)
        open_fence = ""
        html_end = None
        in_paragraph = False
        for raw in _iter_lines(text, keepends=True):
            start = offset
            offset += len(raw)
            line, depth = _strip_quotes(
                raw.rstrip(_BLOCK_WHITESPACE), quote_depth, list_indents[-1]
            )
            new_block = depth != quote_depth
            inner_depth = 0
            if not new_block and list_indents[-1] and line:
                # A tab in the continuation indent advances to a four-column
                # tab stop. Leave tabs inside the actual content untouched.
                spaces = len(line) - len(line.lstrip(" \t"))
                if "\t" in line[:spaces]:
                    padding = line[:spaces].expandtabs(4)
                    line = padding + line[spaces:]
                    spaces = len(padding)
                # Dedenting out of a child still leaves its parent active.
                while list_indents[-1] > spaces:
                    list_indents.pop()
                    new_block = True
                if list_indents[-1]:
                    line, inner_depth = _strip_quotes(
                        line[list_indents[-1] :], list_indent=list_indents[-1]
                    )

            # A deeper quote marker inside literal content is just text.
            if (open_fence or html_end) and (
                depth > quote_depth
                or (not new_block and inner_depth > list_quote_depth)
            ):
                if html_end and html_end.search(raw.rstrip(_BLOCK_WHITESPACE)):
                    html_end = None
                yield start, "", True, False, container
                continue

            if depth != quote_depth:
                list_indents = [0]
            quote_depth = depth
            new_block = new_block or inner_depth != list_quote_depth
            list_quote_depth = inner_depth

            if new_block:
                # Leaving a container implicitly closes its literal blocks.
                open_fence = ""
                html_end = None
                in_paragraph = False
            if open_fence:
                # A closing fence must match the opener and have no info string.
                match = fence_pattern.fullmatch(line)
                if match and match.group(1).startswith(open_fence):
                    open_fence = ""
                yield start, "", True, False, container
                continue
            if html_end:
                if html_end.search(line):
                    html_end = None
                yield start, "", True, False, container
                continue

            marker = _LIST_MARKER.match(line)
            is_list_marker = False
            # A short delimiter row such as "- | -" can resemble a bullet.
            if marker and not re.fullmatch(r"[ \t:|-]+", line):
                is_list_marker = True
                # Several list items can start on the same line, e.g. "- - ```".
                while marker:
                    marker_end = marker.end()
                    indent = list_indents[-1] + len(marker[0])
                    if marker[0].endswith("\t"):
                        indent += -indent % 4
                    list_indents.append(indent)
                    marker = _LIST_MARKER.match(line, marker_end)
                line, list_quote_depth = _strip_quotes(
                    line[marker_end:], list_indent=list_indents[-1]
                )
                new_block = True
                in_paragraph = False

            if _INDENTED_CODE.match(line):
                # Indented code cannot interrupt a paragraph. Its continuation
                # lines can contain an opener or closer for an inline code span.
                if not in_paragraph:
                    line = ""
            elif (match := fence_pattern.match(line)) and (
                match.group(1).startswith("~") or "`" not in line[match.end() :]
            ):
                # Backtick fence info strings cannot contain backticks.
                open_fence = match.group(1)
                line = ""
            elif line.lstrip(" ").startswith("<"):
                tag = line.lstrip(" ")
                for opener, end in _HTML_BLOCKS:
                    if opener.match(tag):
                        html_end = end
                        break
                else:
                    # Only a standalone tag cannot interrupt a paragraph.
                    if not in_paragraph and _HTML_TAG.fullmatch(tag):
                        html_end = _BLANK_LINE
                if html_end:
                    if html_end.search(tag):
                        html_end = None
                    line = ""

            container = (quote_depth, list_indents[-1], list_quote_depth)
            yield start, line, new_block, is_list_marker, container
            in_paragraph = bool(line) and not (
                _ATX_HEADING.match(line) or _PARAGRAPH_END.match(line)
            )
