"""Regression tests for knowledge base chunkers."""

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

    # Long ancestor heading scales overlap instead of raising ValueError (#9998)
    chunks = await MarkdownChunker(chunk_size=256, chunk_overlap=100).chunk(
        f"# {'A' * 200}\n\n## Child\n" + "B" * 600
    )
    assert chunks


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
        if chunk in (f"{title}\n{intro}", note):
            continue
        context, body = chunk.split("\n\n", 1)
        assert context == f"... {title.removeprefix('# ')}"
        lines = body.splitlines()
        assert all(line.startswith("|") for line in lines)
        assert lines[:2] == [header, separator]
        assert len(lines) > 2
        actual_rows.extend(lines[2:])
    assert actual_rows == rows
    assert intro in chunks[0] and note in chunks[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("width", [52, 4096])
async def test_markdown_chunker_bounds_table_header_repetition(width: int) -> None:
    header = f"|{'H' * width}|\n|---|"
    rows = [f"|{i}|" for i in range(200)]
    doc = "\n".join([header, *rows])

    chunks = await MarkdownChunker(chunk_size=64, chunk_overlap=10).chunk(doc)

    assert all(len(chunk) <= 64 for chunk in chunks)
    assert sum(map(len, chunks)) <= len(doc)
    output = "\n".join(chunks)
    assert output.count("H") == width
    assert output.endswith("\n".join(rows))


@pytest.mark.asyncio
async def test_markdown_chunker_splits_only_oversized_table_rows() -> None:
    prefix = "| 名称 | 说明 |\n| --- | --- |\n"
    exact = f"| 甲 | {'文本' * 43} |"
    # One character over two full chunks must not leave a lone pipe.
    oversized = f"| 乙 | {'长文本' * 60}！ |"
    short = "| 丙 | 短文本 |"
    doc = prefix + "\n".join([exact, oversized, short])

    chunks = await MarkdownChunker(chunk_size=120, chunk_overlap=20).chunk(doc)

    assert all(len(chunk) <= 120 and chunk.startswith(prefix) for chunk in chunks)
    assert chunks[0] == prefix + exact
    assert chunks[-1] == prefix + short
    parts = [chunk.removeprefix(prefix) for chunk in chunks[1:-1]]
    assert "".join(parts) == oversized
    assert all(part.strip(" |") for part in parts)


@pytest.mark.asyncio
async def test_markdown_chunker_accounts_for_table_heading_context() -> None:
    header = "名称 | 说明\n:--- | ---:"
    rows = ["甲 | 123456", "乙 | 123456", "丙 | " + "长" * 16]
    doc = "\n".join(["# 配装推荐", "## 武器", header, *rows])

    chunker = MarkdownChunker(chunk_size=56, chunk_overlap=10)
    chunks = await chunker.chunk(doc)

    # The first two rows exactly fill the budget with one copy of the full path.
    context = "... 配装推荐 > 武器\n\n"
    prefix = f"{context}{header}\n"
    assert all(len(chunk) <= 56 for chunk in chunks)
    assert chunks[1:] == [prefix + "\n".join(rows[:2]), prefix + rows[2]]

    # At the original budget the combined prefixes would leave only seven
    # characters for data. Keep the heading and emit the table header once.
    chunks = await chunker.chunk(doc, chunk_size=42)
    assert all(len(chunk) <= 42 for chunk in chunks)
    assert chunks[1:] == [
        context + header,
        context + "\n".join(rows[:2]),
        context + rows[2],
    ]

    # A long ancestor must not displace the current section title.
    chunks = await chunker.chunk(doc.replace("配装推荐", "A" * 35))
    assert all(len(chunk) <= 56 for chunk in chunks)
    assert chunks[1:] == [
        f"武器\n\n{header}\n" + "\n".join(rows[:2]),
        f"武器\n\n{header}\n{rows[2]}",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("indent", "fence", "separator"),
    [
        (" ", "```", "| --- | --- |"),
        ("   ", "~~~", "| --- | --- |"),
        ("    ", "", "| --- | --- |"),
        ("", "", "| - | --- |"),
        ("", "", "| --- | :--: |"),
    ],
)
async def test_markdown_chunker_skips_table_lookalikes(
    indent: str, fence: str, separator: str
) -> None:
    lines = ["| A | B |", separator, *(f"| {i} | data |" for i in range(8))]
    if fence:
        doc = f"{indent}{fence}md\n" + "\n".join(lines) + f"\n{indent}{fence}"
    else:
        doc = "\n".join(indent + line for line in lines)

    chunks = await MarkdownChunker(chunk_size=48, chunk_overlap=0).chunk(doc)

    assert chunks == await RecursiveCharacterChunker(
        chunk_size=48, chunk_overlap=0
    ).chunk(doc)


@pytest.mark.asyncio
async def test_recursive_chunker_overlap_stays_within_chunk_size():
    text = "\n\n".join(f"p{i}-" + "a" * 35 for i in range(6))
    chunks = await RecursiveCharacterChunker(chunk_size=50, chunk_overlap=20).chunk(
        text
    )

    assert len(chunks) > 1
    assert all(len(c) <= 50 for c in chunks)
