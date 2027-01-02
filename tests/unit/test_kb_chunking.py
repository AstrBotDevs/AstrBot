"""Regression tests for knowledge base chunkers."""

from random import Random

import pytest

from astrbot.core.knowledge_base.chunking.fixed_size import FixedSizeChunker
from astrbot.core.knowledge_base.chunking.markdown import MarkdownChunker
from astrbot.core.knowledge_base.chunking.recursive import RecursiveCharacterChunker


@pytest.mark.asyncio
async def test_fixed_size_chunker_stops_after_covering_the_input() -> None:
    chunker = FixedSizeChunker(chunk_size=5, chunk_overlap=3)

    assert await chunker.chunk("abcde") == ["abcde"]
    assert await chunker.chunk("abcdefgh") == ["abcde", "cdefg", "efgh"]


@pytest.mark.asyncio
async def test_markdown_chunker_heading_merge_depth_and_overlap():
    # Nested heading-only sections do not duplicate ancestors (#11798)
    assert await MarkdownChunker(chunk_size=1024).chunk(
        "# 配装推荐\n\n## 武器\n\n### 主武器\n\n正文\n"
    ) == ["# 配装推荐\n\n## 武器\n\n### 主武器\n正文"]
    assert await MarkdownChunker(chunk_size=1024).chunk(
        "# A\n\nintro\n\n## A\n\n### C\n\ntext\n"
    ) == ["# A\nintro", "A\n\n## A\n\n### C\ntext"]

    # Headings deeper than max_heading_depth stay in parent body (#10938)
    assert await MarkdownChunker(chunk_size=1024, max_heading_depth=2).chunk(
        "# Top\n\n## Sub\n\n### Deep\n\ndetails\n"
    ) == ["# Top\n\n## Sub\n### Deep\n\ndetails"]


@pytest.mark.asyncio
async def test_markdown_chunker_merges_crlf_empty_parent_heading_before_table() -> None:
    lines = ["# A", "## B", "| H |", "| --- |", "| 1 |"]
    document = "\r\n".join(lines)

    assert await MarkdownChunker(chunk_size=30, chunk_overlap=0).chunk(document) == [
        "# A\n\n## B\n| H |\r\n| --- |\r\n| 1 |"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r", "\u2028"])
async def test_markdown_chunker_bounds_table_heading_to_one_line(ending: str) -> None:
    row = "|0123456789abcdefghijklmnopqrst|"
    doc = ending.join(["#", "## B", "|A|", "|-|", row, "|end|"])

    chunks = await MarkdownChunker(chunk_size=24, chunk_overlap=4).chunk(doc)

    assert chunks == ["#", f"## B\n|A|\n|-|\n{row}", "... B\n\n|A|\n|-|\n|end|"]


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_child_context_after_long_ancestor() -> None:
    # The shorter path must still leave room for the scaled overlap (#9998).
    chunks = await MarkdownChunker(chunk_size=256, chunk_overlap=100).chunk(
        f"# {'A' * 200}\n\n## Child\n" + "B" * 600
    )

    assert len(chunks) > 2
    assert chunks[0] == f"# {'A' * 200}\n\n## Child"
    assert all(chunk.startswith("... Child\n\n") for chunk in chunks[1:])
    assert all(len(chunk) <= 256 for chunk in chunks)


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "overlap"), [(48, 20), (3, 2)])
async def test_markdown_chunker_keeps_prose_budget_after_long_table_title(
    size: int, overlap: int
) -> None:
    heading = "# " + "T" * 300
    table = "| A |\n| - |\n| 1 |"
    trailing = "".join(chr(0x1000 + index) for index in range(100))
    doc = f"{heading}\n{table}\n\n{trailing}"

    chunks = await MarkdownChunker(chunk_size=size, chunk_overlap=overlap).chunk(doc)

    assert chunks[0] == f"{heading}\n{table}"
    assert all(len(chunk) <= size for chunk in chunks[1:])

    trailing_chars = set(trailing)
    parts = [
        "".join(char for char in chunk if char in trailing_chars) for chunk in chunks
    ]
    actual = ""
    for part in parts:
        overlap_size = max(
            (
                size
                for size in range(1, min(len(actual), len(part)) + 1)
                if actual.endswith(part[:size])
            ),
            default=0,
        )
        actual += part[overlap_size:]
    assert actual == trailing


@pytest.mark.asyncio
@pytest.mark.parametrize("indent", [" ", "  ", "   ", "    "])
async def test_markdown_chunker_parses_atx_headings_with_up_to_three_spaces(
    indent: str,
) -> None:
    chunker = MarkdownChunker()
    sections = chunker._parse_sections(f"{indent}# Parent\n\n## Child\ntext")

    if len(indent) <= 3:
        assert [section.title for section in sections] == ["Parent", "Child"]
        assert sections[1].heading_path == ["Parent"]
    else:
        assert "Parent" not in [section.title for section in sections]
        assert sections[-1].heading_path == []


@pytest.mark.asyncio
@pytest.mark.parametrize("indent", ["", "  "])
async def test_markdown_chunker_keeps_fence_with_info_string_inside_code(
    indent: str,
) -> None:
    example = (
        f"# Example\n```markdown\n```python\n# code comment\nprint(1)\n{indent}```"
    )
    following = "# Next section\nMore text"

    chunks = await MarkdownChunker().chunk(f"{example}\n\n{following}")

    assert chunks == [example, following]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\u2028"])
async def test_markdown_chunker_recognizes_long_section_after_fence(
    ending: str,
) -> None:
    example = "# Example\n```md\n# Code comment\n```"
    following = "## Details\n" + "More text here.\n" * 10

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=0).chunk(
        f"{example}{ending}\n{following}"
    )

    assert chunks[0] == example
    assert chunks[1].startswith("Example\n\n## Details\n")


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_weapon_table_rows_with_headers() -> None:
    # Reproduction from #12189. Even the shortest row exceeds the overlap.
    doc = """# 武器突破素材一览

本节汇总各武器的突破素材与获取途径。

| 名称 | 类型 | 突破素材 | 备注 |
| --- | --- | --- | --- |
| 断浪长鳍 | 双手剑 | 远海夷地的瑰宝 | 限定祈愿 |
| 苇海信标 | 双手剑 | 混沌方舟 | 常驻祈愿 |
| 裁叶萃光 | 单手剑 | 绿洲花园的追忆 | 限定祈愿 |
| 苍古自由之誓 | 单手剑 | 风徽之翎 | 活动奖励 |
| 千岩长枪 | 长柄武器 | 玄岩黑晶 | 常驻祈愿 |
| 竭泽 | 弓 | 遗迹窥视者 | 钓鱼兑换 |
| 饰铁之花 | 双手剑 | 猎鹰的羽毛 | 活动锻造 |
| 腰包琥珀 | 法器 | 混沌回路 | 常驻祈愿 |
| 髓刀 | 单手剑 | 苍鸦羽饰 | 限定祈愿 |
| 星锋剑 | 单手剑 | 共鸣强化 | 特殊交互 |

表格结束后的补充说明：以上素材按武器档位对应不同怪物掉落等级。"""
    title, intro, table, note = doc.split("\n\n")
    header, separator, *rows = table.splitlines()

    chunks = await MarkdownChunker(chunk_size=120, chunk_overlap=20).chunk(doc)

    actual_rows = []
    for chunk in chunks:
        assert len(chunk) <= 120
        if chunk == f"{title}\n{intro}":
            continue
        context, body = chunk.split("\n\n", 1)
        assert context == f"... {title.removeprefix('# ')}"
        if body == note:
            continue
        lines = body.splitlines()
        assert all(line.startswith("|") for line in lines)
        assert lines[:2] == [header, separator]
        assert len(lines) > 2
        actual_rows.extend(lines[2:])
    assert actual_rows == rows
    assert intro in chunks[0] and note in chunks[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("chunk_size", [64, 68])
async def test_markdown_chunker_batches_rows_with_small_row_budget(
    chunk_size: int,
) -> None:
    prefix = f"|{'H' * 52}|\n|---|\n"
    rows = [f"|{i}|" for i in range(200)]
    doc = prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=chunk_size, chunk_overlap=0).chunk(doc)

    # Even with room for a short row, avoid copying the header for each row.
    assert len(chunks) > 1
    assert sum(map(len, chunks)) <= 3 * len(doc)
    assert all(chunk.startswith(prefix) for chunk in chunks)
    assert [
        row for chunk in chunks for row in chunk[len(prefix) :].splitlines()
    ] == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header_size", "chunk_size"),
    [(52, 3), pytest.param(52, 62, id="one-character-left"), (70_000, 1024)],
)
async def test_markdown_chunker_bounds_output_while_repeating_large_headers(
    header_size: int, chunk_size: int
) -> None:
    prefix = f"|{'H' * header_size}|\n|---|\n"
    # Keep the short rows within the target even at size 3.
    rows = [f"|{chr(0x4E00 + i)}|" if chunk_size == 3 else f"|{i}|" for i in range(512)]
    oversized = f"|{'x' * (2 * header_size)}|"
    rows.insert(256, oversized)
    doc = prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=chunk_size, chunk_overlap=0).chunk(doc)

    assert len(chunks) > 1
    assert sum(map(len, chunks)) <= 2 * len(doc)
    assert prefix + oversized in chunks
    actual_rows = []
    for chunk in chunks:
        assert chunk.startswith(prefix)
        assert len(chunk) > len(prefix)
        actual_rows.extend(chunk[len(prefix) :].splitlines())
    assert actual_rows == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "data"), [(64, "x" * 80), (3, "10")])
async def test_markdown_chunker_isolates_row_shorter_than_oversized_header(
    size: int, data: str
) -> None:
    prefix = f"|{'H' * 100}|\n|---|\n"
    rows = ["|a|", f"|{data}|", "|b|"]

    chunks = await MarkdownChunker(chunk_size=size, chunk_overlap=0).chunk(
        prefix + "\n".join(rows)
    )

    assert chunks == [prefix + row for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", [0, 63])
async def test_markdown_chunker_batches_short_rows_around_oversized_rows(
    overlap: int,
) -> None:
    prefix = f"|{'H' * 100}|\n|---|\n"
    # The 64-character row can stay in a batch. Both longer rows are
    # shorter than the 109-character prefix but must stand alone.
    before = f"|a|\n|{'e' * 62}|\n|b|"
    over_by_one = f"|{'x' * 63}|"
    oversized = f"|{'y' * 80}|"
    after = "|c|\n|d|"
    doc = f"{prefix}{before}\n{over_by_one}\n{oversized}\n{after}"

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=overlap).chunk(doc)

    assert chunks == [
        prefix + before,
        prefix + over_by_one,
        prefix + oversized,
        prefix + after,
    ]


def test_markdown_chunker_rejects_pipe_heavy_table_candidates() -> None:
    pipes = "|" * 1_000_000
    assert MarkdownChunker._table_cells(pipes) is None
    assert not list(MarkdownChunker()._find_table_ranges(f"{pipes}\n{pipes}\n| x |"))
    assert MarkdownChunker._table_cells("|" + "abc|" * 256) == ["abc"] * 256


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("columns", "last"), [(4096, "last"), (4097, "last"), (4097, r"last \| cell")]
)
async def test_markdown_chunker_keeps_wide_tables_intact(
    columns: int, last: str
) -> None:
    header = "H|" * (columns - 1) + last
    separator = "|-" * (columns - 1) + "| :---: |"
    prefix = f"{header}\n{separator}\n"
    rows = ["|" + f"{value}|" * columns for value in ("a", "b", "c")]

    chunks = await MarkdownChunker(chunk_size=1024, chunk_overlap=50).chunk(
        prefix + "\n".join(rows)
    )

    assert chunks == [prefix + row for row in rows]


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_pipe_heavy_rows_in_an_existing_table() -> None:
    prefix = "| H |\n| - |\n"
    rows = ["| before |", "|" * 1_000_000, "| after |"]

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=0).chunk(
        prefix + "\n".join(rows)
    )

    assert chunks == [prefix + row for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", ["-", "*", "_"])
async def test_markdown_chunker_keeps_long_marker_runs_in_table_cells(
    marker: str,
) -> None:
    # The first pipe comes after a long run resembling a thematic break.
    prefix = "A|B\n-|-\n"
    rows = ["a|1", marker * 65_536 + "|2", "c|3"]
    doc = prefix + "\n".join(rows)
    chunker = MarkdownChunker(chunk_size=1024, chunk_overlap=0)

    expected = [prefix + row for row in rows]
    assert await chunker.chunk(doc) == expected
    assert await chunker.chunk(doc, chunk_overlap=1023) == expected


@pytest.mark.parametrize("tail", ["-", "-|-|-", "-|invalid"])
def test_markdown_chunker_checks_the_entire_wide_separator(tail: str) -> None:
    header = "H|" * 4097 + "H"
    separator = "-|" * 4096 + tail
    doc = f"{header}\n{separator}\n| data |"

    assert not list(MarkdownChunker()._find_table_ranges(doc))


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
async def test_markdown_chunker_keeps_oversized_table_row_in_its_own_chunk(
    ending: str,
) -> None:
    prefix = "| 名称 | 说明 |\n| --- | --- |\n"
    exact = f"| 甲 | {'文本' * 43} |"
    oversized = f"| 乙 | {'长文本' * 60}！ |"
    short = "| 丙 | 短文本 |"
    doc = ending.join([*prefix.splitlines(), exact, oversized, short])

    chunks = await MarkdownChunker(chunk_size=120, chunk_overlap=20).chunk(doc)

    assert chunks == [prefix + exact, prefix + oversized, prefix + short]
    assert len(chunks[1]) > 120


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_heading_with_oversized_first_table_row() -> None:
    heading = "# Stats"
    header = "| Name |\n| --- |"
    rows = [f"| {'x' * 80} |", "| short |"]
    doc = "\n".join([heading, header, *rows])

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == [
        f"{heading}\n{header}\n{rows[0]}",
        f"... Stats\n\n{header}\n{rows[1]}",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("row", "size"),
    [("- item | value", 30), ("- | n/a", 36), ("- | n/a |", 36), ("1. | value", 36)],
)
async def test_markdown_chunker_keeps_bare_list_marker_data_row_in_table(
    row: str,
    size: int,
) -> None:
    prefix = "| A | B |\n| --- | --- |\n"
    rows = ["|x|y|", row, "|z|q|"]

    chunks = await MarkdownChunker(chunk_size=size, chunk_overlap=0).chunk(
        prefix + "\n".join(rows)
    )

    assert chunks == [prefix + row for row in rows]


@pytest.mark.asyncio
async def test_markdown_chunker_recognizes_list_table_after_plain_table() -> None:
    first = "| A | B |\n| --- | --- |\n|x|y|"
    prefix = "- | Name |\n  | --- |\n"
    rows = ["  | first |", "  | second |"]
    doc = first + "\n" + prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=30, chunk_overlap=0).chunk(doc)

    assert chunks == [first, *(prefix + row for row in rows)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("heading", "size", "context"),
    [("###### Stats", 34, "... Stats\n\n"), ("# Stats", 24, "")],
)
async def test_markdown_chunker_budgets_first_table_heading_separately(
    heading: str, size: int, context: str
) -> None:
    prefix = "|A|\n|-|\n"
    rows = ["|00000|", "|11111|", "|22222|"]
    doc = heading + "\n" + prefix + "\n".join(rows)

    chunks = await MarkdownChunker(
        chunk_size=size,
        chunk_overlap=0,
        max_heading_depth=6,
        include_heading_context=bool(context),
    ).chunk(doc)

    assert chunks == [
        f"{heading}\n{prefix}{rows[0]}",
        context + prefix + "\n".join(rows[1:]),
    ]
    assert all(len(chunk) <= size for chunk in chunks)


@pytest.mark.asyncio
async def test_markdown_chunker_accounts_for_table_heading_context() -> None:
    header = "名称 | 说明\n:--- | ---:"
    rows = ["甲 | 123456", "乙 | 123456", "丙 | " + "长" * 16]
    doc = "\n".join(["# 配装推荐", "## 武器", header, *rows])

    chunker = MarkdownChunker(chunk_size=56, chunk_overlap=10)
    chunks = await chunker.chunk(doc)

    # Keep both headings with the first two rows and use the path on continuations.
    context = "... 配装推荐 > 武器\n\n"
    prefix = f"{context}{header}\n"
    first = f"# 配装推荐\n\n## 武器\n{header}\n"
    assert all(len(chunk) <= 56 for chunk in chunks)
    assert chunks == [first + "\n".join(rows[:2]), prefix + rows[2]]

    # Prose after a table also needs space for the current section title.
    trailing = "".join(chr(0x1100 + index) for index in range(90))
    chunks = await chunker.chunk(doc + "\n\n" + trailing)
    assert all(len(chunk) <= 56 for chunk in chunks)
    trailing_chars = set(trailing)
    assert all(
        chunk.startswith(context)
        for chunk in chunks
        if any(char in trailing_chars for char in chunk)
    )
    parts = [
        "".join(char for char in chunk if char in trailing_chars) for chunk in chunks
    ]
    actual = ""
    for part in parts:
        overlap_size = max(
            (
                size
                for size in range(1, min(len(actual), len(part)) + 1)
                if actual.endswith(part[:size])
            ),
            default=0,
        )
        actual += part[overlap_size:]
    assert actual == trailing

    # Only seven characters remain for data. Keep both titles on every row.
    chunks = await chunker.chunk(doc, chunk_size=42)
    assert chunks == [
        "# 配装推荐",
        f"配装推荐\n\n## 武器\n{header}\n{rows[0]}",
        prefix + rows[1],
        prefix + rows[2],
    ]

    # A long ancestor must not displace the current section title.
    chunks = await chunker.chunk(doc.replace("配装推荐", "A" * 35))
    assert all(len(chunk) <= 56 for chunk in chunks)
    assert chunks == [
        f"# {'A' * 35}",
        f"## 武器\n{header}\n" + "\n".join(rows[:2]),
        f"武器\n\n{header}\n{rows[2]}",
    ]


@pytest.mark.asyncio
async def test_markdown_chunker_random_table_row_invariants() -> None:
    rng = Random(12318)
    for _ in range(100):
        size = rng.randint(3, 128)
        newline = rng.choice(["\n", "\r\n"])
        marker, indent = rng.choice(
            [("", ""), ("> ", "> "), ("- ", "  "), ("10. > ", "    > ")]
        )
        header = f"{marker}ID | {'H' * rng.randint(1, 150)}"
        separator = f"{indent}--- | :---:"
        rows = [
            f"{indent}#{i} | {'表' * rng.randint(1, size * 2)}"
            for i in range(rng.randint(2, 12))
        ]
        doc = newline.join([header, separator, *rows])
        chunker = MarkdownChunker(chunk_size=size, chunk_overlap=0)

        chunks = await chunker.chunk(doc)
        assert chunks == await chunker.chunk(doc, chunk_overlap=size - 1)
        actual = []
        for chunk in chunks:
            lines = chunk.splitlines()
            assert lines[:2] == [header, separator]
            batch = lines[2:]
            assert batch
            if any(len(row) > size for row in batch):
                assert len(batch) == 1
            actual.extend(batch)
        assert actual == rows


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_issue_numbers_in_bare_table_rows() -> None:
    prefix = "ID | Description\n--- | ---\n"
    rows = [f"#{i} | {'x' * 50}" for i in range(123, 126)]
    doc = prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=32, chunk_overlap=8).chunk(doc)

    assert chunks == [prefix + row for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("context", [True, False])
async def test_markdown_chunker_preserves_table_whitespace_under_heading(
    context: bool,
) -> None:
    header = "  - | Name |"
    separator = "    | --- |"
    rows = [f"    | {i} {'x' * 30} |  " for i in range(3)]
    doc = "\r\n".join(["# T", "", header, separator, *rows, ""])
    prefix = f"{header}\n{separator}\n"
    continuation = "... T\n\n" if context else ""

    chunks = await MarkdownChunker(
        chunk_size=32, chunk_overlap=4, include_heading_context=context
    ).chunk(doc)

    assert chunks == [
        f"# T\n{prefix}{rows[0]}",
        *(continuation + prefix + row for row in rows[1:]),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", ["\u3000", "\u00a0"])
async def test_markdown_chunker_counts_unicode_row_padding(padding: str) -> None:
    prefix = "|" + "H" * 40 + "|\n|---|\n"
    last = "|" + "x" * 22 + "|" + padding
    doc = "# T\n" + prefix + "|a|\n|b|\n" + last

    chunks = await MarkdownChunker(chunk_size=24, chunk_overlap=4).chunk(doc)

    assert chunks[-1] == "... T\n\n" + prefix + last


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_table_after_triple_backtick_span() -> None:
    example = "```inline example```"
    prefix = "| Name |\n| --- |\n"
    rows = [f"| {i} {'x' * 20} |" for i in range(3)]
    doc = example + "\n\n" + prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == [example, *(prefix + row for row in rows)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "indent"),
    [
        ("10. - ```inline```", "    "),
        ("10. parent\n    - ```inline```", "    "),
        ("- parent\n\n  # Heading", "    "),
        ("10. parent", "\t"),
    ],
)
async def test_markdown_chunker_keeps_parent_list_table(
    before: str, indent: str
) -> None:
    header = f"{indent}|A|\n{indent}|-|\n"
    rows = [indent + "|" + "x" * 30 + "|", indent + "|end|"]
    doc = before + "\n\n" + header + "\n".join(rows)
    chunker = MarkdownChunker(chunk_size=24, chunk_overlap=4)

    assert (await chunker.chunk(doc))[-2:] == [header + row for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marker", "indent", "inside"),
    [
        ("- - ", "    ", "    example"),
        ("- ", "  ", "\tcontinuation"),
        ("", "", "```\u00a0"),
    ],
)
async def test_markdown_chunker_closes_only_the_actual_fence(
    marker: str, indent: str, inside: str
) -> None:
    # The inline example must not open a fence. The next line really does.
    example = "\r\n".join(
        [
            "```inline```",
            marker + "```md",
            inside,
            *(indent + s for s in ["|Demo|", "|---|", "|x|", "|y|", "```"]),
        ]
    )
    lines = [indent + s for s in ["|Real|", "|---|", "|" + "r" * 30 + "|", "|z|"]]
    doc = example + "\r\n\r\n" + "\r\n".join(lines)
    chunker = MarkdownChunker(chunk_size=24, chunk_overlap=0)

    assert list(chunker._find_table_ranges(doc)) == [(len(example) + 4, len(doc))]
    prose = await RecursiveCharacterChunker(chunk_size=24, chunk_overlap=0).chunk(
        example
    )
    prefix = "\n".join(lines[:2]) + "\n"
    assert await chunker.chunk(doc) == [*prose, *(prefix + row for row in lines[2:])]


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_blockquoted_table_rows_with_header() -> None:
    header = "> | A | B |"
    separator = "> | --- | --- |"
    rows = [f"> | {i} | {'x' * 20} |" for i in range(6)]
    doc = "\n".join([header, separator, *rows])

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=0).chunk(doc)

    assert len(chunks) > 1
    actual_rows = []
    for chunk in chunks:
        assert len(chunk) <= 64
        lines = chunk.splitlines()
        assert lines[:2] == [header, separator]
        actual_rows.extend(lines[2:])
    assert actual_rows == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header_marker", "continuation_marker"),
    [
        ("-  > ", "   > "),
        ("-\t>\t", "\t>\t"),
        ("- \t> \t", "\t> \t"),
        ("10. > ", "    > "),
        ("> 10.\t> \t", ">     > \t"),
        ("> > 1.\t>\t", "> >     >\t"),
        ("> > > 10)\t>", "> > >     >"),
        ("> > > > 10) > ", "> > > >     > "),
    ],
)
async def test_markdown_chunker_keeps_list_nested_quote_table_rows_with_spacing_variants(
    header_marker: str, continuation_marker: str
) -> None:
    header = f"{header_marker}| A | B |"
    separator = f"{continuation_marker}| --- | --- |"
    rows = [f"{continuation_marker}| {index} | {'x' * 20} |" for index in range(6)]

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=0).chunk(
        "\n".join([header, separator, *rows])
    )

    assert len(chunks) > 1
    actual_rows = []
    for chunk in chunks:
        lines = chunk.splitlines()
        assert lines[:2] == [header, separator]
        assert len(lines) > 2
        actual_rows.extend(lines[2:])
    assert actual_rows == rows


@pytest.mark.asyncio
async def test_markdown_chunker_excludes_indented_code_for_nested_quote_lookalike() -> (
    None
):
    doc = (
        "    - > | A | B |\n"
        "      > | --- | --- |\n"
        "      > | 1 | xxxxxxxxxxxxxxxxxxxx |\n"
        "      > | 2 | yyyyyyyyyyyyyyyyyyyy |"
    )

    assert not list(MarkdownChunker()._find_table_ranges(doc))


@pytest.mark.asyncio
async def test_markdown_chunker_rejects_heading_inside_list_nested_quote_table_candidate() -> (
    None
):
    doc = (
        "- > # A | B |\n"
        "  > --- | --- |\n"
        "  > | 1 | xxxxxxxxxxxxxxxxxxxx |\n"
        "  > | 2 | yyyyyyyyyyyyyyyyyyyy |"
    )

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == await RecursiveCharacterChunker(
        chunk_size=48, chunk_overlap=0
    ).chunk(doc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "doc",
    [
        "| A | B |\n| --- | --- |",
        "| A | B |\n| --- | --- |\n\nFollowing prose",
        "| A | B |\n| --- | :--x: |\n| 1 | x |",
        "| A | B |\n| --- |\n| 1 | x |",
        "| A | B |\n| 1 | x |\n| 2 | y |",
        "| A | B |\n\n| --- | --- |\n| 1 | x |",
        "- > | A | B |\n  > | --- | :--x: |\n  > | 1 | x |",
    ],
)
async def test_markdown_chunker_keeps_empty_and_malformed_tables_as_prose(
    doc: str,
) -> None:
    chunker = MarkdownChunker(chunk_size=48, chunk_overlap=0)

    assert not list(chunker._find_table_ranges(doc))
    assert await chunker.chunk(doc) == await RecursiveCharacterChunker(
        chunk_size=48, chunk_overlap=0
    ).chunk(doc)


@pytest.mark.asyncio
async def test_markdown_chunker_repeats_header_for_table_with_empty_header_cell() -> (
    None
):
    header = "||"
    separator = "| --- |"
    rows = ["| 1 | xxxxxxxxxx |", "| 2 | yyyyyyyyyy |"]
    doc = "\n".join([header, separator, *rows])

    chunks = await MarkdownChunker(chunk_size=24, chunk_overlap=0).chunk(doc)

    assert chunks == [
        f"{header}\n{separator}\n{rows[0]}",
        f"{header}\n{separator}\n{rows[1]}",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marker", "indent"),
    [
        ("- ", "  "),
        ("10. ", "    "),
        ("> * ", ">   "),
        ("- > ", "  > "),
        ("10. > ", "    > "),
        ("> - > ", ">   > "),
    ],
)
async def test_markdown_chunker_preserves_list_table_and_stops_at_next_item(
    marker: str, indent: str
) -> None:
    prefix = f"{marker}| A | B |\n{indent}| --- | --- |\n"
    rows = [f"{indent}| {i} | {'x' * 20} |" for i in range(4)]
    following = f"{marker}Other item | text"
    doc = prefix + "\n".join([*rows, following])

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=10).chunk(doc)

    assert chunks == [*(prefix + row for row in rows), following]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "marker", "indent", "following"),
    [
        ("", "> ", "> ", "- next | item"),
        ("", "", "", "> - next | item"),
        ("- note\n\n", "  ", "  ", "- next | item"),
    ],
)
async def test_markdown_chunker_stops_table_at_container_change(
    before: str, marker: str, indent: str, following: str
) -> None:
    prefix = f"{marker}| H |\n{indent}| - |\n"
    rows = [f"{indent}| {i} {'x' * 20} |" for i in range(2)]
    doc = before + prefix + "\n".join([*rows, following])

    chunks = await MarkdownChunker(chunk_size=44, chunk_overlap=0).chunk(doc)

    assert chunks[-3:] == [*(prefix + row for row in rows), following]


@pytest.mark.asyncio
async def test_markdown_chunker_keeps_quote_after_bare_list_data_row() -> None:
    first = "| A | B |\n| --- | --- |\n- item | value"
    prefix = "> | Name |\n> | --- |\n"
    rows = [f"> | {i} {'x' * 20} |" for i in range(2)]
    doc = first + "\n" + prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == [first, *(prefix + row for row in rows)]


@pytest.mark.asyncio
async def test_markdown_chunker_counts_pipes_by_backslash_parity() -> None:
    # The header delimiter follows an even run of backslashes, so it is a
    # real delimiter; the escaped pipe inside the cell is not.
    header = r"| a\\|b \| c |"
    separator = "| --- | --- |"
    rows = [f"| {i} | {'x' * 20} |" for i in range(6)]
    doc = "\n".join([header, separator, *rows])

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=0).chunk(doc)

    assert len(chunks) > 1
    actual_rows = []
    for chunk in chunks:
        assert len(chunk) <= 64
        lines = chunk.splitlines()
        assert lines[:2] == [header, separator]
        actual_rows.extend(lines[2:])
    assert actual_rows == rows


@pytest.mark.asyncio
@pytest.mark.parametrize("separator", ["| - | --- |", "| --- | :--: |", ":- | -:"])
async def test_markdown_chunker_accepts_short_delimiters(separator: str) -> None:
    header = f"| A | B |\n{separator}"
    rows = [f"| {i} | {'x' * 18} |" for i in range(3)]
    doc = "\n".join([header, *rows])

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == [f"{header}\n{row}" for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "\n\nFollowing prose"])
async def test_markdown_chunker_preserves_table_without_data_rows(suffix: str) -> None:
    doc = "Introduction. " * 4 + "\n\n| A | B |\n| --- | --- |" + suffix

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert all(len(chunk) <= 48 for chunk in chunks)
    assert "".join(chunks) == doc


@pytest.mark.asyncio
async def test_markdown_chunker_does_not_repeat_pipe_heading_as_table_header() -> None:
    heading = "## Name | Value"
    rows = [f"{i} | data" for i in range(12)]
    doc = "\n".join([heading, "--- | ---", *rows])

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert len(chunks) > 1
    assert sum(chunk.count(heading) for chunk in chunks) == 1
    assert sum(chunk.count("--- | ---") for chunk in chunks) == 1
    assert [
        line
        for chunk in chunks
        for line in chunk.splitlines()
        if line.endswith(" | data")
    ] == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("indent", "fence", "separator"),
    [
        (" ", "```", "| --- | --- |"),
        ("   ", "~~~", "| --- | --- |"),
        ("> ", "```", "| --- | --- |"),
        ("  > > ", "~~~", "| --- | --- |"),
        ("    ", "", "| --- | --- |"),
        (">     ", "", "| --- | --- |"),
        ("  > > \t", "", "| --- | --- |"),
        ("", "", "| : | --- |"),
        ("", "", "| --- | :--x: |"),
    ],
)
async def test_markdown_chunker_skips_table_lookalikes(
    indent: str, fence: str, separator: str
) -> None:
    lines = ["| A | B |", separator, *(f"| {i} | data |" for i in range(8))]
    if fence:
        lines = [f"{fence}md", *lines, fence]
    doc = "\n".join(indent + line for line in lines)

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == await RecursiveCharacterChunker(
        chunk_size=48, chunk_overlap=0
    ).chunk(doc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opening", "closing"),
    [
        ("Example `start", "end` here"),
        ("Earlier `ok`, then `start", "end` before `more`"),
        ("Before ``one ` tick", "another ` tick``"),
        ("Before ```start ````", "end``` after"),
        ("Unmatched ``` before ``start", "end``"),
        (r"Even \\`start", r"end\`"),
        ("`", "`"),
        ("Before `start", "    end`"),
        ("Before ``start", "\tend``"),
        ("Before\n    `start", "end`"),
        ("Before `start\n#tag", "end`"),
        ("Before `start", "#tag\nend`"),
        ("```inline``` and `start", "end`"),
    ],
)
async def test_markdown_chunker_skips_tables_in_multiline_code_spans(
    opening: str, closing: str
) -> None:
    example = "| A | B |\n| --- | --- |\n" + "\n".join(
        f"| {i} | data |" for i in range(8)
    )
    prose = f"{opening}\n{example}\n{closing}"
    prefix = "| `Name` |\n| --- |\n"
    rows = [f"| `{i}` {'x' * 20} |" for i in range(3)]
    doc = prose + "\n" + prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    expected = await RecursiveCharacterChunker(chunk_size=48, chunk_overlap=0).chunk(
        prose
    )
    assert chunks == [*expected, *(prefix + row for row in rows)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marker", "indent"), [("> ", "> "), ("- ", "  "), ("> 1. ", ">    ")]
)
async def test_markdown_chunker_skips_inline_table_in_container(
    marker: str, indent: str
) -> None:
    lines = ["| `H |", "| - |", *(f"| row {i} |" for i in range(8)), "| last` |"]
    doc = "\r\n".join([marker + lines[0], *(indent + line for line in lines[1:])])

    chunks = await MarkdownChunker(chunk_size=32, chunk_overlap=0).chunk(doc)

    assert chunks == await RecursiveCharacterChunker(
        chunk_size=32, chunk_overlap=0
    ).chunk(doc)


@pytest.mark.asyncio
@pytest.mark.parametrize(("marker", "indent"), [("", ""), ("> ", "> "), ("- ", "  ")])
async def test_markdown_chunker_does_not_pair_backticks_across_table_rows(
    marker: str, indent: str
) -> None:
    prefix = f"{marker}| Name |\n{indent}| --- |\n"
    rows = [f"{indent}| {value} |" for value in ("one `", "two `", "three")]
    doc = prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=30, chunk_overlap=0).chunk(doc)

    assert chunks == [prefix + row for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opening", "suffix"),
    [
        ("Unclosed `", ""),
        ("Different ``", "\nend`"),
        (r"Escaped \`", "\nend`"),
        ("Unclosed `", "\n\nNew paragraph`"),
        ("Unclosed `", "\n###### Heading`"),
        ("Unclosed `", "\n---\nNew paragraph`"),
        ("Unclosed `", "\n- -\t- -\nNew paragraph`"),
        ("Unclosed `", "\n_\t_  _\nNew paragraph`"),
        ("Unclosed `", "\n*****\nNew paragraph`"),
        ("Unclosed `", "\n```md\ninside`\n```"),
        ("Unclosed `", "\n<pre>inside`</pre>"),
        ("Unclosed `", "\n> quote`"),
        ("Unclosed `", "\n- item`"),
    ],
)
async def test_markdown_chunker_keeps_table_after_literal_backticks(
    opening: str, suffix: str
) -> None:
    prefix = "| Name |\n| --- |\n"
    rows = [f"| {i} {'x' * 20} |" for i in range(3)]
    doc = opening + "\n" + prefix + "\n".join(rows) + suffix

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    expected = [opening, *(prefix + row for row in rows)]
    if suffix:
        expected.append(suffix.lstrip("\n"))
    assert chunks == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opening", "closing"),
    [
        ("<PRE class='example'>\n\n# Example", "</pre>"),
        ("<!--\n```", "-->"),
        ("<div>", "</div>"),
        ('<custom-box title="a > b">', "</custom-box>"),
    ],
)
async def test_markdown_chunker_skips_raw_html_but_keeps_following_table(
    opening: str, closing: str
) -> None:
    example = "| A | B |\n| - | - |\n" + "\n".join(f"| {i} | data |" for i in range(8))
    html = f"{opening}\n{example}\n{closing}"
    prefix = "| Name |\n| --- |\n"
    rows = [f"| {i} {'x' * 20} |" for i in range(3)]
    doc = html + "\n\n" + prefix + "\n".join(rows)

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    expected = await RecursiveCharacterChunker(chunk_size=48, chunk_overlap=0).chunk(
        html
    )
    assert chunks == [*expected, *(prefix + row for row in rows)]


@pytest.mark.asyncio
async def test_recursive_chunker_overlap_stays_within_chunk_size():
    text = "\n\n".join(f"p{i}-" + "a" * 35 for i in range(6))
    chunks = await RecursiveCharacterChunker(chunk_size=50, chunk_overlap=20).chunk(
        text
    )

    assert len(chunks) > 1
    assert all(len(c) <= 50 for c in chunks)
