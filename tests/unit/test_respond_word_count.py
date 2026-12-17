"""Behavioral regression tests for RespondStage._word_cnt."""

import pytest

from astrbot.core.pipeline.respond.stage import RespondStage


def _legacy_word_cnt(text: str) -> int:
    if all(ord(c) < 128 for c in text):
        return len(text.split())
    return len([c for c in text if c.isalnum()])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("", 0, id="empty"),
        pytest.param(" \t\r\n ", 0, id="ascii-whitespace"),
        pytest.param("hello", 1, id="ascii-word"),
        pytest.param("  hello   world  ", 2, id="ascii-words"),
        pytest.param("line one\nline two\r\n\tline three", 6, id="ascii-multiline"),
        pytest.param("你好世界", 4, id="chinese"),
        pytest.param("你好，世界！", 4, id="chinese-punctuation"),
        pytest.param("Hello 世界", 7, id="mixed-ascii-chinese"),
        pytest.param("你好 hello 123", 10, id="mixed-cjk-ascii-digits"),
        pytest.param("abc123 !!!", 2, id="ascii-digits-symbols"),
        pytest.param("a1 + b2 = c3", 5, id="ascii-symbols-as-words"),
        pytest.param("😀😀", 0, id="emoji-only"),
        pytest.param("hi 😀 3", 3, id="mixed-ascii-emoji"),
        pytest.param("café", 4, id="non-ascii-letter"),
        pytest.param("１２３", 3, id="fullwidth-digits"),
    ],
)
async def test_word_cnt_matches_legacy_behavior(text: str, expected: int) -> None:
    stage = RespondStage()
    result = await stage._word_cnt(text)
    assert type(result) is int
    assert result == expected
    assert result == _legacy_word_cnt(text)
