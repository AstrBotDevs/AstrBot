"""Behavioral regression tests for RespondStage._word_cnt."""

import pytest

from astrbot.core.pipeline.respond.stage import RespondStage


def _legacy_word_cnt(text: str) -> int:
    if all(ord(c) < 128 for c in text):
        return len(text.split())
    return len([c for c in text if c.isalnum()])


@pytest.mark.asyncio
async def test_word_cnt_matches_legacy_behavior() -> None:
    stage = RespondStage()
    cases = [
        ("", 0),
        (" \t\r\n ", 0),
        ("hello", 1),
        ("  hello   world  ", 2),
        ("line one\nline two\r\n\tline three", 6),
        ("你好世界", 4),
        ("你好，世界！", 4),
        ("Hello 世界", 7),
        ("你好 hello 123", 10),
        ("abc123 !!!", 2),
        ("a1 + b2 = c3", 5),
        ("😀😀", 0),
        ("hi 😀 3", 3),
        ("café", 4),
        ("１２３", 3),
    ]
    for text, expected in cases:
        result = await stage._word_cnt(text)
        assert type(result) is int
        assert result == expected
        assert result == _legacy_word_cnt(text)
