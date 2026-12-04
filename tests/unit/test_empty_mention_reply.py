from types import SimpleNamespace

import pytest

from astrbot.builtin_stars.astrbot import main as astrbot_main
from astrbot.core.utils.quoted_message.chain_parser import ReplyChainParser


def test_empty_mention_accepts_transcribed_reply_chain(
    monkeypatch: pytest.MonkeyPatch,
):
    """A Reply-only turn is content when its chain transcribes to text."""
    event = SimpleNamespace(message_str="")
    monkeypatch.setattr(
        ReplyChainParser,
        "format_embedded_replies",
        lambda self, _event: "[Voice] 참고 자료",
    )

    assert astrbot_main._empty_mention_has_content(event) is True


def test_empty_mention_still_rejects_an_empty_chain(
    monkeypatch: pytest.MonkeyPatch,
):
    event = SimpleNamespace(message_str="")
    monkeypatch.setattr(
        ReplyChainParser,
        "format_embedded_replies",
        lambda self, _event: "",
    )

    assert astrbot_main._empty_mention_has_content(event) is False
