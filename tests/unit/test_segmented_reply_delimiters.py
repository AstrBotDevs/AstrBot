import re

import pytest

from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage


def _make_stage(split_words: list[str]) -> ResultDecorateStage:
    stage = ResultDecorateStage()
    stage.split_words = split_words
    if split_words:
        escaped_words = sorted(
            [re.escape(word) for word in split_words], key=len, reverse=True
        )
        stage.split_words_pattern = re.compile(
            f"(.*?({'|'.join(escaped_words)})|.+$)", re.DOTALL
        )
    else:
        stage.split_words_pattern = None
    return stage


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
    ],
    ids=[
        "short-delimiter-first",
        "long-delimiter-first",
        "consecutive-delimiters",
        "default-delimiters",
    ],
)
def test_split_text_by_words_strips_matched_delimiter(
    split_words: list[str], text: str, expected: list[str]
) -> None:
    stage = _make_stage(split_words)

    assert stage._split_text_by_words(text) == expected


def test_split_text_by_words_without_pattern_returns_text_unchanged() -> None:
    stage = _make_stage([])

    assert stage._split_text_by_words("第一句。第二句") == ["第一句。第二句"]
