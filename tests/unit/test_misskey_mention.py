import asyncio

import pytest

import astrbot.api.message_components as Comp
from astrbot.core.platform.sources.misskey.misskey_adapter import MisskeyPlatformAdapter


def make_adapter(
    instance_url: str = "https://misskey.example",
) -> MisskeyPlatformAdapter:
    """Create a Misskey adapter with a known bot identity and no network client."""
    adapter = MisskeyPlatformAdapter(
        {"id": "misskey-test", "misskey_instance_url": instance_url},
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
        (
            "hello @AstrBot",
            [("plain", "hello "), ("at", "bot-id")],
            "hello ",
        ),
        (
            "hello @AstrBot@MISSKEY.EXAMPLE!",
            [("plain", "hello "), ("at", "bot-id"), ("plain", "!")],
            "hello !",
        ),
        (
            "@astrbot- hello",
            [("at", "bot-id"), ("plain", "- hello")],
            "- hello",
        ),
        (
            "-@astrbot hello",
            [("plain", "-"), ("at", "bot-id"), ("plain", " hello")],
            "- hello",
        ),
        (
            "@astrbot.dev@other.example hello",
            [("plain", "@astrbot.dev@other.example hello")],
            "@astrbot.dev@other.example hello",
        ),
        (
            "https://example.com/@astrbot and @astrbot",
            [("plain", "https://example.com/@astrbot and "), ("at", "bot-id")],
            "https://example.com/@astrbot and ",
        ),
        (
            "`@astrbot` hello",
            [("plain", "`@astrbot` hello")],
            "`@astrbot` hello",
        ),
        (
            "[@astrbot](https://example.com) hello",
            [("plain", "[@astrbot](https://example.com) hello")],
            "[@astrbot](https://example.com) hello",
        ),
        (
            "@astrbot. hello",
            [("at", "bot-id"), ("plain", ". hello")],
            ". hello",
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


def test_misskey_bot_mention_check_uses_mfm_boundaries() -> None:
    adapter = make_adapter()

    assert adapter._is_bot_mentioned({"text": "hello @AstrBot", "mentions": []})
    assert adapter._is_bot_mentioned(
        {"text": "hello @astrbot@MISSKEY.EXAMPLE", "mentions": []},
    )
    assert not adapter._is_bot_mentioned(
        {"text": "https://example.com/@astrbot", "mentions": []},
    )
    assert not adapter._is_bot_mentioned(
        {"text": "@astrbot.dev@other.example hello", "mentions": []},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected_segments", "expected_text"),
    [
        (
            "hello @AstrBot",
            [("plain", "hello "), ("at", "bot-id")],
            "hello ",
        ),
        (
            "hello @astrbot@misskey.example",
            [("plain", "hello "), ("at", "bot-id")],
            "hello ",
        ),
        (
            "https://example.com/@astrbot",
            [("plain", "https://example.com/@astrbot")],
            "https://example.com/@astrbot",
        ),
    ],
)
async def test_misskey_room_mention_uses_mfm_boundaries(
    text: str,
    expected_segments: list[tuple[str, str]],
    expected_text: str,
) -> None:
    adapter = make_adapter()

    message = await adapter.convert_room_message(
        {
            "id": "message-1",
            "text": text,
            "fromUserId": "sender-id",
            "fromUser": {"id": "sender-id", "username": "sender"},
            "toRoomId": "room-id",
            "toRoom": {"id": "room-id", "name": "AstrBot room"},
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
