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
@pytest.mark.parametrize(
    ("constructor_kwargs", "call_kwargs", "text", "message"),
    [
        (
            {"chunk_size": 0, "chunk_overlap": 0},
            {},
            "",
            "chunk_size must be greater than 0",
        ),
        (
            {"chunk_size": -1, "chunk_overlap": 0},
            {},
            "",
            "chunk_size must be greater than 0",
        ),
        (
            {"chunk_size": 5, "chunk_overlap": -1},
            {},
            "abc",
            "chunk_overlap must be non-negative",
        ),
        (
            {"chunk_size": 5, "chunk_overlap": 5},
            {},
            "abc",
            "chunk_overlap must be less than chunk_size",
        ),
        (
            {},
            {"chunk_size": 0, "chunk_overlap": 0},
            "",
            "chunk_size must be greater than 0",
        ),
        (
            {},
            {"chunk_size": 5, "chunk_overlap": -1},
            "abc",
            "chunk_overlap must be non-negative",
        ),
        (
            {},
            {"chunk_size": 5, "chunk_overlap": 5},
            "abc",
            "chunk_overlap must be less than chunk_size",
        ),
    ],
)
async def test_fixed_size_chunker_rejects_invalid_parameters(
    constructor_kwargs: dict[str, int],
    call_kwargs: dict[str, int],
    text: str,
    message: str,
) -> None:
    chunker = FixedSizeChunker(**constructor_kwargs)

    with pytest.raises(ValueError, match=message):
        await chunker.chunk(text, **call_kwargs)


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
async def test_markdown_chunker_keeps_fence_with_info_string_inside_code() -> None:
    example = "# Example\n```markdown\n```python\n# code comment\nprint(1)\n```"
    following = "# Next section\nMore text"

    chunks = await MarkdownChunker().chunk(f"{example}\n\n{following}")

    assert chunks == [example, following]


@pytest.mark.asyncio
async def test_recursive_chunker_overlap_stays_within_chunk_size():
    text = "\n\n".join(f"p{i}-" + "a" * 35 for i in range(6))
    chunks = await RecursiveCharacterChunker(chunk_size=50, chunk_overlap=20).chunk(
        text
    )

    assert len(chunks) > 1
    assert all(len(c) <= 50 for c in chunks)
