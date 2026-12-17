from copy import deepcopy
from types import SimpleNamespace

import pytest

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage


async def _make_stage(split_words: list[str]) -> ResultDecorateStage:
    config = deepcopy(DEFAULT_CONFIG)
    config["platform_settings"]["segmented_reply"]["split_words"] = split_words
    stage = ResultDecorateStage()
    await stage.initialize(SimpleNamespace(astrbot_config=config))
    return stage


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("split_words", "text", "expected"),
    [
        (["。", "。。"], "abc。。", ["abc"]),
        (["。。", "。"], "abc。。", ["abc"]),
        (["。", "。。"], "甲。。。乙。。丙", ["甲", "乙", "丙"]),
        (
            ["。", "？", "！", "~", "…"],
            "第一句。第二句？第三段",
            ["第一句", "第二句", "第三段"],
        ),
        ([""], "abc。def", ["abc。def"]),
        (["", "。"], "abc。def", ["abc", "def"]),
    ],
    ids=[
        "short-delimiter-first",
        "long-delimiter-first",
        "consecutive-delimiters",
        "default-delimiters",
        "empty-delimiter-only",
        "empty-delimiter-mixed-with-valid",
    ],
)
async def test_split_text_by_words_strips_matched_delimiter(
    split_words: list[str], text: str, expected: list[str]
) -> None:
    stage = await _make_stage(split_words)

    assert stage._split_text_by_words(text) == expected


@pytest.mark.asyncio
async def test_split_text_by_words_without_pattern_returns_text_unchanged() -> None:
    stage = await _make_stage([])

    assert stage._split_text_by_words("第一句。第二句") == ["第一句。第二句"]
