import asyncio

import pytest

import astrbot.api.message_components as Comp
from astrbot.core.platform.sources.misskey.misskey_adapter import MisskeyPlatformAdapter


def make_adapter() -> MisskeyPlatformAdapter:
    """Create a Misskey adapter with a known bot identity and no network client."""
    adapter = MisskeyPlatformAdapter(
        {"id": "misskey-test"},
        {},
        asyncio.Queue(),
    )
    adapter.bot_self_id = "bot-id"
    adapter._bot_username = "astrbot"
    return adapter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected_segments", "expected_text"),
    [
        (
            "@astrbot hello",
            [("at", "bot-id"), ("plain", " hello")],
            " hello",
        ),
        (
            "hello @astrbot",
            [("plain", "hello "), ("at", "bot-id")],
            "hello ",
        ),
        (
            "hello @astrbot please help",
            [("plain", "hello "), ("at", "bot-id"), ("plain", " please help")],
            "hello  please help",
        ),
        (
            "hello,@astrbot!",
            [("plain", "hello,"), ("at", "bot-id"), ("plain", "!")],
            "hello,!",
        ),
        (
            "@astrbotx hello",
            [("plain", "@astrbotx hello")],
            "@astrbotx hello",
        ),
        (
            "@astrbot@example.com hello",
            [("plain", "@astrbot@example.com hello")],
            "@astrbot@example.com hello",
        ),
    ],
)
async def test_misskey_mention_is_converted_to_at_segment(
    text: str,
    expected_segments: list[tuple[str, str]],
    expected_text: str,
) -> None:
    adapter = make_adapter()

    message = await adapter.convert_message(
        {
            "id": "note-1",
            "text": text,
            "user": {"id": "user-id", "username": "alice"},
        },
    )

    segments = [
        ("at", str(component.qq))
        if isinstance(component, Comp.At)
        else ("plain", component.text)
        for component in message.message
    ]
    assert segments == expected_segments
    assert message.message_str == expected_text
