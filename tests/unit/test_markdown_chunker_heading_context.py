"""Regression tests for heading-only sections merged into the next chunk."""

import pytest

from astrbot.core.knowledge_base.chunking.markdown import MarkdownChunker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "# 配装推荐\n\n## 武器\n\n### 主武器\n\n正文段落……\n",
            ["# 配装推荐\n\n## 武器\n\n### 主武器\n正文段落……"],
        ),
        (
            "# A\n\nintro\n\n## B\n\n### C\n\ntext\n",
            ["# A\nintro", "A\n\n## B\n\n### C\ntext"],
        ),
    ],
)
async def test_heading_only_sections_do_not_duplicate_parent_path(text, expected):
    chunks = await MarkdownChunker(chunk_size=1024).chunk(text)

    assert chunks == expected
