"""Markdown 感知分块器

根据 Markdown 标题层级结构进行分块，保持每个章节的语义完整性。
对于超过 chunk_size 的章节，表格按行分块，其余文本使用递归字符分割。
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from io import StringIO
from itertools import chain

from .base import BaseChunker
from .recursive import RecursiveCharacterChunker

_MAX_TABLE_CELLS = 4096
_LINE_BREAK = re.compile(r"\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]")
_BLOCKQUOTE = re.compile(r"(?: {0,3}>[ \t]?)+")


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


@dataclass
class _Section:
    """解析后的 Markdown 章节"""

    heading_path: list[str]
    text: str
    has_body: bool
    title: str = ""


class MarkdownChunker(BaseChunker):
    """Markdown 感知分块器

    按照 Markdown 标题层级切分文档，每个章节作为独立的 chunk。
    表格按完整数据行分块，每块重复表头和分隔行。表头过长时会合并多行，
    以免重复的表头占用过多内存。
    子章节可选继承父级标题作为上下文前缀。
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
            chunk_overlap: 递归分割时的重叠字符数
            include_heading_context: 是否在子章节 chunk 前附加父级标题路径
            max_heading_depth: 最大识别的标题深度 (1-6)
            min_chunk_size: 最小 chunk 大小，低于此值的相邻同级 chunk 会被合并
            continuation_prefix: 续接 chunk 的前缀标记（默认 "..."）

        """
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.include_heading_context = include_heading_context
        # 限制 max_heading_depth 在 1-6 之间，防止无效值导致正则错误
        self.max_heading_depth = max(1, min(int(max_heading_depth), 6))
        self.min_chunk_size = min_chunk_size
        self.continuation_prefix = continuation_prefix
        self._fallback_chunker = RecursiveCharacterChunker(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

    async def chunk(self, text: str, **kwargs) -> list[str]:
        """按 Markdown 标题层级分块

        Table chunks preserve the full header, separator and each data row.
        A single oversized row can exceed the character target even on its own.
        Callers must check provider-specific token limits on the final embedding
        input, which may also include a document title.

        Args:
            text: Markdown 格式的输入文本
            chunk_size: 覆盖默认的目标字符数。过长的表头或数据行可使分块超出此目标。
            chunk_overlap: 覆盖默认的重叠大小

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
                raw_chunks.append((section_text.strip(), has_body, heading_path, False))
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
            pending_heading = ""
            for block, is_table in self._iter_blocks(section_text, continuation_size):
                if is_table:
                    use_continuation_path = True
                    if pending_heading:
                        block = f"{pending_heading}\n{block}"
                        pending_heading = ""
                        # The original heading already supplies the current title.
                        heading_path = continuation_path[:-1]
                    sub_chunks = [block]
                elif (
                    not continuation
                    and section.title
                    and has_body
                    and "\n" not in block
                ):
                    # The body starts with a table. Keep the heading with its
                    # first row, even when that row exceeds the target.
                    pending_heading = block
                    continue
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

    def _iter_blocks(self, text: str, table_size: int) -> Iterator[tuple[str, bool]]:
        """Yield prose for recursive splitting and table chunks with whole rows."""
        start = 0
        for table_start, table_end in self._find_table_ranges(text):
            prose = text[start:table_start].strip("\r\n")
            if prose.strip():
                yield prose, False

            rows = _iter_lines(text, table_start, table_end)
            header, separator = next(rows), next(rows)
            # Repeat both lines even when they exceed chunk_size (#12189).
            prefix = f"{header}\n{separator}\n"
            row_size = max(0, table_size - len(prefix))
            # When the prefix exceeds twice the space left for rows, batch
            # more data, up to a full prefix's worth as that space vanishes.
            min_data = max(0, len(prefix) - 2 * row_size)
            block = StringIO()
            for row in rows:
                length = block.tell()
                # A row large enough to fill a batch must stand alone even
                # when the preceding short rows haven't reached min_data.
                if (
                    length
                    and length + 1 + len(row) > row_size
                    and (length >= min_data or len(row) >= min_data)
                ):
                    yield prefix + block.getvalue(), True
                    block = StringIO()
                elif length:
                    block.write("\n")
                block.write(row)
            if block.tell():
                yield prefix + block.getvalue(), True
            start = table_end

        tail = text[start:].lstrip("\r\n") if start else text
        if tail.strip():
            yield tail, False

    def _find_table_ranges(self, text: str) -> Iterator[tuple[int, int]]:
        """Locate tables with at least one data row outside code blocks."""
        if "|" not in text:
            return

        fences = self._find_fenced_code_ranges(text)
        fence = next(fences, None)
        offset = 0
        previous_columns = 0
        previous_start = 0
        table_start = None
        has_data_row = False
        # The empty sentinel closes a table at EOF.
        for line in chain(_iter_lines(text, keepends=True), ("",)):
            while fence is not None and fence[1] <= offset:
                fence = next(fences, None)
            if (
                (fence is not None and fence[0] <= offset)
                or "|" not in line
                or not (cells := self._table_cells(line))
            ):
                if table_start is not None and has_data_row:
                    yield table_start, offset
                table_start = None
                has_data_row = False
                previous_columns = 0
            elif table_start is not None:
                has_data_row = True
            else:
                if previous_columns == len(cells) and all(
                    re.fullmatch(r":?-+:?", cell.strip()) for cell in cells
                ):
                    table_start = previous_start
                previous_columns = len(cells)
                previous_start = offset
            offset += len(line)

    @staticmethod
    def _table_cells(line: str) -> list[str]:
        """Split a table line on unescaped pipes, ignoring blockquote marks.

        A pipe preceded by an odd number of backslashes is escaped cell
        content. After an even run it is a delimiter. Lines without a
        delimiter or with more than _MAX_TABLE_CELLS are treated as prose.
        """
        # Only consume the optional space after each quote marker. Further
        # indentation can introduce a code block inside the quote.
        quote = _BLOCKQUOTE.match(line)
        text = line[quote.end() :] if quote else line
        if re.match(r" {4}| {0,3}\t", text):
            return []
        text = text.strip()
        if re.match(r"#{1,6}[ \t]", text):
            return []  # A heading containing pipes cannot introduce a table.
        cells = []
        start = 0
        backslashes = 0
        for index, char in enumerate(text):
            if char == "|" and backslashes % 2 == 0:
                if index:  # Skip the optional leading delimiter.
                    cells.append(text[start:index])
                start = index + 1
                if len(cells) >= _MAX_TABLE_CELLS and start < len(text):
                    return []
            backslashes = backslashes + 1 if char == "\\" else 0
        if 0 < start < len(text):
            cells.append(text[start:])
        return cells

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
            return content.strip()

        title = " > ".join(heading_path)
        if is_continuation:
            return f"{self.continuation_prefix} {title}\n\n{content}".strip()
        return f"{title}\n\n{content}".strip()

    def _merge_heading_only_chunks(
        self,
        raw_chunks: list[tuple[str, bool, list[str], bool]],
        chunk_size: int,
    ) -> list[str]:
        """合并没有实质正文的 chunk 到下一个有正文的 chunk"""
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
                    or len(pending_prefix) + len(pending) + len(chunk_text) > chunk_size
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
                        and len(combined) <= chunk_size
                    ):
                        merged.append(combined.strip())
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
                and len(merged[-1] + "\n\n" + pending_text) <= chunk_size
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

        会跳过围栏代码块（``` 或 ~~~）内的内容，避免误匹配代码中的 # 字符。

        Returns:
            list[_Section]: 章节列表

        """
        # 先标记围栏代码块的范围，解析时跳过
        fenced_ranges = self._find_fenced_code_ranges(text)
        fence = next(fenced_ranges, None)

        # Match Markdown headings up to max_heading_depth (do not partially match deeper hashes).
        heading_pattern = re.compile(
            r"^(#{1," + str(self.max_heading_depth) + r"})(?!#)[ \t]*(.+)$",
            re.MULTILINE,
        )

        # 找到所有标题及其位置（排除代码块内的）
        headings = []
        for match in heading_pattern.finditer(text):
            start = match.start()
            while fence is not None and fence[1] <= start:
                fence = next(fenced_ranges, None)
            if fence is not None and fence[0] <= start:
                continue
            level = len(match.group(1))
            title = match.group(2).strip()
            end = match.end()
            headings.append(
                {"level": level, "title": title, "start": start, "end": end}
            )

        if not headings:
            return []

        sections: list[_Section] = []

        # 处理第一个标题之前的内容（如果有）
        preamble = text[: headings[0]["start"]].strip()
        if preamble:
            sections.append(_Section(heading_path=[], text=preamble, has_body=True))

        # 维护标题栈来追踪层级路径
        heading_stack: list[dict] = []

        for i, heading in enumerate(headings):
            # 更新标题栈
            while heading_stack and heading_stack[-1]["level"] >= heading["level"]:
                heading_stack.pop()
            heading_stack.append({"level": heading["level"], "title": heading["title"]})

            # 获取当前章节的内容范围
            content_start = heading["end"]
            if i + 1 < len(headings):
                content_end = headings[i + 1]["start"]
            else:
                content_end = len(text)

            # 提取内容（标题行 + 正文）
            heading_line = text[heading["start"] : heading["end"]]
            body = text[content_start:content_end].strip()

            # 组合章节文本
            section_text = heading_line
            if body:
                section_text += "\n" + body

            # 构建标题路径
            heading_path = [h["title"] for h in heading_stack[:-1]]

            sections.append(
                _Section(
                    heading_path=heading_path,
                    text=section_text,
                    has_body=bool(body),
                    title=heading["title"],
                )
            )

        return sections

    @staticmethod
    def _find_fenced_code_ranges(text: str) -> Iterator[tuple[int, int]]:
        """Locate fenced code blocks, including those inside blockquotes."""
        if "```" not in text and "~~~" not in text:
            return

        fence_pattern = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*")
        offset = start = fence_depth = 0
        open_fence = ""
        for line in _iter_lines(text, keepends=True):
            quote = _BLOCKQUOTE.match(line)
            depth = quote.group().count(">") if quote else 0
            if open_fence and depth < fence_depth:
                # Leaving the blockquote implicitly ends its code block.
                yield start, offset
                open_fence = ""

            match = fence_pattern.match(line, quote.end() if quote else 0)
            if match:
                fence = match.group(1)
                if not open_fence:
                    start = offset
                    open_fence = fence
                    fence_depth = depth
                elif (
                    depth == fence_depth
                    and fence.startswith(open_fence)
                    # A closing fence can only be followed by the line ending.
                    and (
                        match.end() == len(line)
                        or _LINE_BREAK.fullmatch(line, match.end())
                    )
                ):
                    yield start, offset + len(line)
                    open_fence = ""
            offset += len(line)

        if open_fence:
            yield start, len(text)
