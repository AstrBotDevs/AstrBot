import asyncio
import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
import pytest
from telegram import Message, MessageEntity, TextQuote
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut
from telegram.ext._utils.networkloop import network_retry_loop
from telegram.request import HTTPXRequest

import astrbot.api.message_components as Comp
from astrbot.api.event import MessageChain
from astrbot.api.platform import Group
from astrbot.core.platform.button_interaction import (
    decode_button_callback,
    encode_button_callback,
)
from astrbot.core.platform.register import unregister_platform_adapters_by_module
from astrbot.core.platform.sources.telegram.tg_adapter import (
    TelegramPlatformAdapter as RealTelegramPlatformAdapter,
)
from astrbot.core.platform.sources.telegram.tg_adapter import (
    _TelegramPollingRequest,
)
from astrbot.core.platform.sources.telegram.tg_event import (
    TelegramPlatformEvent as RealTelegramPlatformEvent,
)
from tests.fixtures.helpers import (
    NoopAwaitable,
    create_mock_file,
    create_mock_update,
    make_platform_config,
)
from tests.fixtures.mocks.telegram import (
    MockTelegramBuilder,
    MockTelegramNetworkError,
    create_mock_telegram_modules,
)

_TELEGRAM_PLATFORM_ADAPTER = None
_TELEGRAM_PLATFORM_EVENT = None
_TELEGRAM_MODULES: dict[str, object] = {}


def _build_telegram_patched_modules():
    mocks = create_mock_telegram_modules()
    return {
        "telegram": mocks["telegram"],
        "telegram.constants": mocks["telegram"].constants,
        "telegram.error": mocks["telegram"].error,
        "telegram.ext": mocks["telegram.ext"],
        "telegramify_markdown": mocks["telegramify_markdown"],
        "apscheduler": mocks["apscheduler"],
        "apscheduler.schedulers": mocks["apscheduler"].schedulers,
        "apscheduler.schedulers.asyncio": mocks["apscheduler"].schedulers.asyncio,
        "apscheduler.schedulers.background": mocks["apscheduler"].schedulers.background,
    }


def _load_telegram_module(module_name: str):
    module = _TELEGRAM_MODULES.get(module_name)
    if module is not None:
        return module

    with patch.dict(sys.modules, _build_telegram_patched_modules()):
        if module_name == "astrbot.core.platform.sources.telegram.tg_adapter":
            unregister_platform_adapters_by_module(module_name)
        sys.modules.pop(module_name, None)
        module = importlib.import_module(module_name)

    sys.modules[module_name] = module
    _TELEGRAM_MODULES[module_name] = module
    return module


def _load_telegram_adapter():
    global _TELEGRAM_PLATFORM_ADAPTER
    if _TELEGRAM_PLATFORM_ADAPTER is not None:
        return _TELEGRAM_PLATFORM_ADAPTER

    module = _load_telegram_module("astrbot.core.platform.sources.telegram.tg_adapter")
    _TELEGRAM_PLATFORM_ADAPTER = module.TelegramPlatformAdapter
    return _TELEGRAM_PLATFORM_ADAPTER


def _load_telegram_platform_event():
    global _TELEGRAM_PLATFORM_EVENT
    if _TELEGRAM_PLATFORM_EVENT is not None:
        return _TELEGRAM_PLATFORM_EVENT

    module = _load_telegram_module("astrbot.core.platform.sources.telegram.tg_event")
    _TELEGRAM_PLATFORM_EVENT = module.TelegramPlatformEvent
    return _TELEGRAM_PLATFORM_EVENT


def _build_context() -> MagicMock:
    context = MagicMock()
    context.bot.username = "test_bot"
    context.bot.id = 12345678
    return context


@pytest.mark.asyncio
async def test_telegram_topic_with_missing_name_falls_back_to_group_name():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
    )
    update.message.chat.title = "Engineering"

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.group is not None
    assert result.group.group_id == "-100123#42"
    assert result.group.group_name == "Engineering"


@pytest.mark.asyncio
async def test_telegram_regular_supergroup_message_uses_group_name():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    update = create_mock_update(chat_type="supergroup", chat_id=-100123)
    update.message.chat.title = "Engineering"
    update.message.chat.is_forum = False

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.group is not None
    assert result.group.group_id == "-100123"
    assert result.group.group_name == "Engineering"


@pytest.mark.asyncio
async def test_telegram_forum_topic_name_is_learned_and_updated_from_events():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    created_update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
    )
    created_update.message.chat.title = "Engineering"
    created_update.message.chat.is_forum = True
    created_update.message.forum_topic_created = SimpleNamespace(name="Backend")

    created = await adapter.convert_message(created_update, _build_context())

    assert created is not None
    assert created.group is not None
    assert created.group.group_name == "Engineering-Backend"

    regular_update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
    )
    regular_update.message.chat.title = "Engineering"
    regular_update.message.chat.is_forum = True

    regular = await adapter.convert_message(regular_update, _build_context())

    assert regular is not None
    assert regular.group is not None
    assert regular.group.group_name == "Engineering-Backend"

    empty_edit_update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
    )
    empty_edit_update.message.chat.title = "Engineering"
    empty_edit_update.message.chat.is_forum = True
    empty_edit_update.message.forum_topic_edited = SimpleNamespace(name="   ")

    empty_edit = await adapter.convert_message(empty_edit_update, _build_context())

    assert empty_edit is not None
    assert empty_edit.group is not None
    assert empty_edit.group.group_name == "Engineering-Backend"

    edited_update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
    )
    edited_update.message.chat.title = "Engineering"
    edited_update.message.chat.is_forum = True
    edited_update.message.forum_topic_edited = SimpleNamespace(name="Platform")

    edited = await adapter.convert_message(edited_update, _build_context())

    assert edited is not None
    assert edited.group is not None
    assert edited.group.group_name == "Engineering-Platform"


@pytest.mark.asyncio
async def test_telegram_forum_topic_cache_evicts_oldest_entry():
    TelegramPlatformAdapter = _load_telegram_adapter()
    assert TelegramPlatformAdapter._FORUM_TOPIC_NAME_CACHE_MAX_SIZE == 1000
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    adapter._FORUM_TOPIC_NAME_CACHE_MAX_SIZE = 2

    for thread_id, topic_name in [(41, "One"), (42, "Two"), (43, "Three")]:
        update = create_mock_update(
            chat_type="supergroup",
            chat_id=-100123,
            message_thread_id=thread_id,
            is_topic_message=True,
        )
        update.message.chat.title = "Engineering"
        update.message.chat.is_forum = True
        update.message.forum_topic_created = SimpleNamespace(name=topic_name)
        await adapter.convert_message(update, _build_context())

    assert list(adapter._forum_topic_names) == [("-100123", 42), ("-100123", 43)]


@pytest.mark.asyncio
async def test_telegram_forum_topic_name_is_read_from_topic_root_reply():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    topic_root = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_id=42,
    ).message
    topic_root.forum_topic_created = SimpleNamespace(name="Backend")
    update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
        reply_to_message=topic_root,
    )
    update.message.chat.title = "Engineering"
    update.message.chat.is_forum = True

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.group is not None
    assert result.group.group_name == "Engineering-Backend"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message_thread_id", "is_topic_message"),
    [(None, False), (1, True)],
)
async def test_telegram_general_forum_topic_without_known_name_uses_group_name(
    message_thread_id, is_topic_message
):
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=message_thread_id,
        is_topic_message=is_topic_message,
    )
    update.message.chat.title = "Engineering"
    update.message.chat.is_forum = True

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.group is not None
    assert result.group.group_id == "-100123"
    assert result.group.group_name == "Engineering"


@pytest.mark.asyncio
async def test_telegram_general_forum_topic_uses_observed_custom_name():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    edited_update = create_mock_update(chat_type="supergroup", chat_id=-100123)
    edited_update.message.chat.title = "Engineering"
    edited_update.message.chat.is_forum = True
    edited_update.message.forum_topic_edited = SimpleNamespace(name="Lobby")

    edited = await adapter.convert_message(edited_update, _build_context())

    assert edited is not None
    assert edited.group is not None
    assert edited.group.group_name == "Engineering-Lobby"

    regular_update = create_mock_update(chat_type="supergroup", chat_id=-100123)
    regular_update.message.chat.title = "Engineering"
    regular_update.message.chat.is_forum = True

    regular = await adapter.convert_message(regular_update, _build_context())

    assert regular is not None
    assert regular.group is not None
    assert regular.group.group_name == "Engineering-Lobby"


@pytest.mark.asyncio
async def test_telegram_get_group_keeps_forum_topic_name():
    TelegramPlatformAdapter = _load_telegram_adapter()
    TelegramPlatformEvent = _load_telegram_platform_event()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    update = create_mock_update(
        chat_type="supergroup",
        chat_id=-100123,
        message_thread_id=42,
        is_topic_message=True,
    )
    update.message.chat.title = "Engineering"
    update.message.chat.is_forum = True
    update.message.forum_topic_created = SimpleNamespace(name="Backend")
    message = await adapter.convert_message(update, _build_context())
    assert message is not None

    event = TelegramPlatformEvent.__new__(TelegramPlatformEvent)
    event.message_obj = message
    event.client = SimpleNamespace(
        get_chat=AsyncMock(
            return_value=SimpleNamespace(title="Engineering 2", photo=None)
        ),
        get_chat_member_count=AsyncMock(return_value=24),
        get_chat_administrators=AsyncMock(return_value=[]),
    )

    group = await event.get_group()

    assert group is not None
    assert group.group_name == "Engineering 2-Backend"


@pytest.mark.asyncio
async def test_telegram_get_group_enriches_available_metadata():
    TelegramPlatformEvent = _load_telegram_platform_event()
    client = SimpleNamespace(
        get_chat=AsyncMock(
            return_value=SimpleNamespace(
                title="Engineering",
                photo=SimpleNamespace(big_file_id="photo-1"),
            )
        ),
        get_file=AsyncMock(
            return_value=SimpleNamespace(
                file_path="https://api.telegram.org/file/group.jpg"
            )
        ),
        get_chat_member_count=AsyncMock(return_value=24),
        get_chat_administrators=AsyncMock(
            return_value=[
                SimpleNamespace(status="creator", user=SimpleNamespace(id=1)),
                SimpleNamespace(status="administrator", user=SimpleNamespace(id=2)),
            ]
        ),
    )
    event = TelegramPlatformEvent.__new__(TelegramPlatformEvent)
    event.message_obj = SimpleNamespace(
        group=Group(group_id="-100123#42", group_name="Cached title"),
        group_id="-100123#42",
    )
    event.client = client

    group = await event.get_group()

    assert group is not None
    assert group.group_id == "-100123#42"
    assert group.group_name == "Engineering"
    assert group.group_avatar == "https://api.telegram.org/file/group.jpg"
    assert group.member_count == 24
    assert group.group_owner == "1"
    assert group.group_admins == ["2"]
    assert group.members is None
    client.get_chat.assert_awaited_once_with(chat_id=-100123)
    client.get_chat_member_count.assert_awaited_once_with(chat_id=-100123)
    client.get_chat_administrators.assert_awaited_once_with(chat_id=-100123)


@pytest.mark.asyncio
async def test_telegram_get_group_keeps_basic_metadata_when_apis_fail():
    TelegramPlatformEvent = _load_telegram_platform_event()
    client = SimpleNamespace(
        get_chat=AsyncMock(side_effect=RuntimeError("chat unavailable")),
        get_chat_member_count=AsyncMock(side_effect=RuntimeError("count unavailable")),
        get_chat_administrators=AsyncMock(
            side_effect=RuntimeError("administrators unavailable")
        ),
    )
    event = TelegramPlatformEvent.__new__(TelegramPlatformEvent)
    event.message_obj = SimpleNamespace(
        group=Group(group_id="-100123#42", group_name="Cached title"),
        group_id="-100123#42",
    )
    event.client = client

    group = await event.get_group()

    assert group == Group(group_id="-100123#42", group_name="Cached title")


@pytest.mark.asyncio
async def test_telegram_partial_quote_uses_exact_quote_text():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    original_text = "😀 prefix target suffix"
    quoted_text = "target"
    reply_update = create_mock_update(
        message_text=original_text,
        message_id=42,
        user_id=1001,
        username="original_sender",
    )
    quote = MagicMock(text=quoted_text, position=10)
    update = create_mock_update(
        message_text="What does this mean?",
        reply_to_message=reply_update.message,
        quote=quote,
    )

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    reply = result.message[0]
    assert isinstance(reply, Comp.Reply)
    assert reply.id == "42"
    assert reply.message_str == quoted_text
    assert reply.text == quoted_text
    assert reply.chain is not None
    assert len(reply.chain) == 1
    assert isinstance(reply.chain[0], Comp.Plain)
    assert reply.chain[0].text == quoted_text


@pytest.mark.asyncio
@pytest.mark.parametrize("quote_text", [None, ""])
async def test_telegram_reply_without_quote_text_uses_full_message(quote_text):
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    original_text = "Use the complete replied message"
    reply_update = create_mock_update(
        message_text=original_text,
        message_id=43,
        user_id=1002,
        username="original_sender",
    )
    quote = MagicMock(text=quote_text) if quote_text is not None else None
    update = create_mock_update(
        message_text="Follow-up question",
        reply_to_message=reply_update.message,
        quote=quote,
    )

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    reply = result.message[0]
    assert isinstance(reply, Comp.Reply)
    assert reply.message_str == original_text
    assert reply.text == original_text
    assert reply.chain is not None
    assert len(reply.chain) == 1
    assert isinstance(reply.chain[0], Comp.Plain)
    assert reply.chain[0].text == original_text


@pytest.mark.asyncio
@pytest.mark.parametrize("in_caption", [False, True], ids=["text", "caption"])
async def test_telegram_hidden_links_survive_conversion_and_reply(in_caption):
    """Preserve linked text and URLs in messages and full replies.

    Args:
        in_caption: Whether the linked text is a photo caption.
    """
    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    text = "😀 查看文档 和 示例"
    entities = [
        MessageEntity("bold", 3, 4),
        MessageEntity("text_link", 3, 4, url="https://example.com/docs"),
        MessageEntity("text_link", 10, 2, url="https://example.com/demo"),
    ]
    update = create_mock_update(
        message_text=None if in_caption else text,
        entities=None if in_caption else entities,
        caption=text if in_caption else None,
        caption_entities=entities if in_caption else None,
        photo=[create_mock_file()] if in_caption else None,
    )
    expected = (
        "😀 查看文档 (https://example.com/docs) 和 示例 (https://example.com/demo)"
    )

    result = await adapter.convert_message(update, _build_context())
    assert result.message_str == expected
    assert [part.text for part in result.message if isinstance(part, Comp.Plain)] == [
        expected
    ]

    reply_update = create_mock_update(
        message_text="Which link?", reply_to_message=update.message
    )
    result = await adapter.convert_message(reply_update, _build_context())
    reply = result.message[0]
    assert reply.message_str == reply.text == expected
    assert [part.text for part in reply.chain if isinstance(part, Comp.Plain)] == [
        expected
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("position", [5, 0], ids=["matched", "stale"])
async def test_telegram_partial_quote_preserves_only_overlapping_links(position):
    """Recover a quoted link without including links outside the selected text.

    Args:
        position: UTF-16 quote offset, either matching the source or stale.
    """
    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    original = create_mock_update(
        message_text="😀 查看文档 和 示例",
        entities=[
            MessageEntity("text_link", 3, 4, url="https://example.com/docs"),
            MessageEntity("text_link", 10, 2, url="https://example.com/demo"),
        ],
    )
    update = create_mock_update(
        reply_to_message=original.message,
        quote=TextQuote(text="文档", position=position),
    )

    result = await adapter.convert_message(update, _build_context())

    expected = "文档 (https://example.com/docs)" if position == 5 else "文档"
    reply = result.message[0]
    assert reply.message_str == reply.text == expected
    assert reply.chain == [Comp.Plain(expected)]


@pytest.mark.asyncio
async def test_telegram_hidden_links_and_mentions_use_original_offsets():
    """Keep link positions intact when self mentions are removed."""
    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    text = "😀 @test_bot 文档 @test_bot https://example.com"
    sdk_message = Message.de_json(
        {
            "message_id": 1,
            "date": 0,
            "chat": {"id": 123, "type": "private"},
            "text": text,
            "entities": [
                {"type": "mention", "offset": 3, "length": 9},
                MessageEntity(
                    "text_link", 13, 2, url="https://example.com/docs"
                ).to_dict(),
                {"type": "mention", "offset": 16, "length": 9},
                {"type": "url", "offset": 26, "length": 19},
            ],
        },
        bot=None,
    )
    update = create_mock_update(message_text=text, entities=sdk_message.entities)
    update.message.parse_entity = sdk_message.parse_entity

    result = await adapter.convert_message(update, _build_context())

    assert (
        result.message_str == "😀  文档 (https://example.com/docs)  https://example.com"
    )
    assert result.message == [
        Comp.Plain("😀 "),
        Comp.At(qq="test_bot", name="test_bot"),
        Comp.Plain(" 文档 (https://example.com/docs) "),
        Comp.At(qq="test_bot", name="test_bot"),
        Comp.Plain(" https://example.com"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "entities", "expected", "names"),
    [
        ("😀 @test_bot hello", [(3, 9)], "😀  hello", ["test_bot"]),
        ("😀😀 @test_bot hello", [(5, 9)], "😀😀  hello", ["test_bot"]),
        ("文字 @test_bot hello", [(3, 9)], "文字  hello", ["test_bot"]),
        ("@test_bot 😀 hello", [(0, 9)], " 😀 hello", ["test_bot"]),
        (
            "😀 @test_bot @alice @test_bot hello",
            [(3, 9), (13, 6), (20, 9)],
            "😀  @alice  hello",
            ["test_bot", "alice", "test_bot"],
        ),
        (
            "/help@test_bot 😀 @test_bot hello",
            [(18, 9)],
            "/help 😀  hello",
            ["test_bot"],
        ),
    ],
)
async def test_telegram_mentions_use_original_utf16_offsets(
    text, entities, expected, names
):
    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    adapter.client.username = "test_bot"
    sdk_message = Message.de_json(
        {
            "message_id": 1,
            "date": 0,
            "chat": {"id": -100123, "type": "supergroup"},
            "text": text,
            "entities": [
                {"type": "mention", "offset": offset, "length": length}
                for offset, length in entities
            ],
        },
        bot=None,
    )
    update = create_mock_update(
        message_text=text, chat_type="supergroup", entities=sdk_message.entities
    )
    update.message.parse_entity = sdk_message.parse_entity

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.message_str == expected
    assert [part.qq for part in result.message if isinstance(part, Comp.At)] == names
    rendered = "".join(
        f"@{part.name}" if isinstance(part, Comp.At) else part.text
        for part in result.message
    )
    assert rendered == text.replace("/help@test_bot ", "/help ", 1)
    assert any(
        isinstance(part, Comp.At) and part.qq == result.self_id
        for part in result.message
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("in_caption", [False, True], ids=["text", "photo-caption"])
@pytest.mark.parametrize(
    "name", ["ExampleBot", "examplebot", "EXAMPLEBOT", "eXaMpLeBoT", "OtherBot"]
)
async def test_telegram_self_mention_is_case_insensitive(in_caption, name):
    """Normalize self-mention IDs while preserving the original display name.

    Args:
        in_caption: Whether the mention appears in a photo caption.
        name: Username spelling used in the incoming mention.
    """
    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    context = _build_context()
    context.bot.username = "ExampleBot"
    text = f"😀 @{name} hello"
    sdk_message = Message.de_json(
        {
            "message_id": 1,
            "date": 0,
            "chat": {"id": -100123, "type": "supergroup"},
            "caption" if in_caption else "text": text,
            "caption_entities" if in_caption else "entities": [
                {"type": "mention", "offset": 3, "length": len(name) + 1}
            ],
        },
        bot=None,
    )
    if in_caption:
        update = create_mock_update(
            message_text=None,
            chat_type="supergroup",
            photo=[create_mock_file()],
            caption=text,
            caption_entities=sdk_message.caption_entities,
        )
        update.message.parse_caption_entity = sdk_message.parse_caption_entity
    else:
        update = create_mock_update(
            message_text=text, chat_type="supergroup", entities=sdk_message.entities
        )
        update.message.parse_entity = sdk_message.parse_entity

    result = await adapter.convert_message(update, context)

    assert result is not None
    mentions = [part for part in result.message if isinstance(part, Comp.At)]
    assert len(mentions) == 1
    is_self = name != "OtherBot"
    assert mentions[0].qq == ("ExampleBot" if is_self else name)
    assert mentions[0].name == name
    assert (mentions[0].qq == result.self_id) is is_self
    assert result.message_str == (text if in_caption or not is_self else "😀  hello")


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["photo", "document", "video"])
async def test_telegram_media_caption_mention_uses_utf16_offsets(media_type):
    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    caption = "😀 @test_bot hello"
    sdk_message = Message.de_json(
        {
            "message_id": 1,
            "date": 0,
            "chat": {"id": -100123, "type": "supergroup"},
            "caption": caption,
            "caption_entities": [{"type": "mention", "offset": 3, "length": 9}],
        },
        bot=None,
    )
    media = create_mock_file()
    media.file_name = "example"
    update = create_mock_update(
        message_text=None,
        chat_type="supergroup",
        caption=caption,
        caption_entities=sdk_message.caption_entities,
        **{media_type: [media] if media_type == "photo" else media},
    )
    update.message.parse_caption_entity = sdk_message.parse_caption_entity

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.message_str == caption
    assert result.message[1:] == [
        Comp.Plain("😀 "),
        Comp.At(qq="test_bot", name="test_bot"),
        Comp.Plain(" hello"),
    ]


@pytest.mark.asyncio
async def test_telegram_document_caption_populates_message_text_and_plain():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    document = create_mock_file("https://api.telegram.org/file/test/report.md")
    document.file_name = "report.md"
    mention = MagicMock(type="mention", offset=0, length=6)
    update = create_mock_update(
        message_text=None,
        document=document,
        caption="@alice 请总结这份文档",
        caption_entities=[mention],
    )
    update.message.parse_caption_entity.return_value = "@alice"

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.message_str == "@alice 请总结这份文档"
    assert any(isinstance(component, Comp.File) for component in result.message)
    assert result.message[1:] == [
        Comp.At(qq="alice", name="alice"),
        Comp.Plain(" 请总结这份文档"),
    ]


@pytest.mark.asyncio
async def test_telegram_video_caption_populates_message_text_and_plain():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    video = create_mock_file("https://api.telegram.org/file/test/lesson.mp4")
    video.file_name = "lesson.mp4"
    update = create_mock_update(
        message_text=None,
        video=video,
        caption="这段视频讲了什么",
    )

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.message_str == "这段视频讲了什么"
    assert any(isinstance(component, Comp.Video) for component in result.message)
    assert any(
        isinstance(component, Comp.Plain) and component.text == "这段视频讲了什么"
        for component in result.message
    )


_STICKER_URL = "https://api.telegram.org/file/test/sticker_1.webp"
_ANIMATED_URL = "https://api.telegram.org/file/test/sticker_1.tgs"
_VIDEO_URL = "https://api.telegram.org/file/test/sticker_1.webm"
_THUMBNAIL_URL = "https://api.telegram.org/file/test/thumb_1.webp"


def _make_sticker(
    file_path: str,
    *,
    is_animated: bool = False,
    is_video: bool = False,
    thumbnail_path: str | None = None,
):
    sticker = create_mock_file(file_path)
    sticker.emoji = "🙄"
    sticker.is_animated = is_animated
    sticker.is_video = is_video
    sticker.thumbnail = (
        create_mock_file(thumbnail_path) if thumbnail_path is not None else None
    )
    return sticker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("file_path", "flags", "expected_url"),
    [
        (_STICKER_URL, {}, _STICKER_URL),
        (_ANIMATED_URL, {"is_animated": True}, _THUMBNAIL_URL),
        (_VIDEO_URL, {"is_video": True}, _THUMBNAIL_URL),
    ],
    ids=["static", "animated", "video"],
)
async def test_telegram_sticker_uses_thumbnail_only_when_animated(
    file_path, flags, expected_url
):
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    sticker = _make_sticker(file_path, thumbnail_path=_THUMBNAIL_URL, **flags)
    update = create_mock_update(message_text=None, sticker=sticker)

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    images = [c for c in result.message if isinstance(c, Comp.Image)]
    assert len(images) == 1
    assert images[0].url == expected_url
    assert result.message_str == "Sticker: 🙄"


@pytest.mark.asyncio
async def test_telegram_animated_sticker_without_thumbnail_skips_image():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    sticker = _make_sticker(_ANIMATED_URL, is_animated=True, thumbnail_path=None)
    update = create_mock_update(message_text=None, sticker=sticker)

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert not any(isinstance(c, Comp.Image) for c in result.message)
    assert result.message_str == "Sticker: 🙄"


@pytest.mark.asyncio
async def test_telegram_video_note_becomes_video_component():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    file_path = "https://api.telegram.org/file/test/note.mp4"
    update = create_mock_update(
        message_text=None,
        video_note=create_mock_file(file_path),
    )

    result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert len(result.message) == 1
    assert isinstance(result.message[0], Comp.Video)
    assert result.message[0].file == file_path
    assert result.message[0].path == file_path


@pytest.mark.asyncio
async def test_telegram_voice_message_creates_record_component(tmp_path):
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    voice = create_mock_file("https://api.telegram.org/file/test/voice.oga")
    update = create_mock_update(
        message_text=None,
        voice=voice,
    )
    wav_path = tmp_path / "voice.oga.wav"
    convert_message_globals = adapter.convert_message.__func__.__globals__

    with (
        patch.dict(
            convert_message_globals,
            {
                "get_astrbot_temp_path": MagicMock(return_value=str(tmp_path)),
                "download_file": AsyncMock(),
            },
        ),
        patch(
            "astrbot.core.utils.media_utils.ensure_wav",
            AsyncMock(return_value=str(wav_path)),
        ),
    ):
        result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert len(result.message) == 1
    assert isinstance(result.message[0], Comp.Record)
    assert result.message[0].file == str(wav_path)
    assert result.message[0].path == str(wav_path)
    assert result.message[0].url == str(wav_path)


@pytest.mark.asyncio
async def test_telegram_audio_caption_populates_message_text_and_plain(tmp_path):
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    audio = create_mock_file("https://api.telegram.org/file/test/song.mp3")
    update = create_mock_update(
        message_text=None,
        audio=audio,
        caption="这首歌是什么",
    )
    wav_path = tmp_path / "song.mp3.wav"
    convert_message_globals = adapter.convert_message.__func__.__globals__

    with (
        patch.dict(
            convert_message_globals,
            {
                "get_astrbot_temp_path": MagicMock(return_value=str(tmp_path)),
                "download_file": AsyncMock(),
            },
        ),
        patch(
            "astrbot.core.utils.media_utils.ensure_wav",
            AsyncMock(return_value=str(wav_path)),
        ),
    ):
        result = await adapter.convert_message(update, _build_context())

    assert result is not None
    assert result.message_str == "这首歌是什么"
    assert len(result.message) == 2
    assert isinstance(result.message[0], Comp.Record)
    assert result.message[0].file == str(wav_path)
    assert result.message[0].path == str(wav_path)
    assert result.message[0].url == str(wav_path)
    assert isinstance(result.message[1], Comp.Plain)
    assert result.message[1].text == "这首歌是什么"


@pytest.mark.asyncio
async def test_telegram_mp3_survives_wav_preprocessing(tmp_path, monkeypatch):
    import base64

    from astrbot.core.astr_agent_runtime.main_agent.request import (
        collect_initial_request,
    )
    from astrbot.core.pipeline.preprocess_stage import stage as preprocess
    from astrbot.core.utils import media_utils
    from tests.test_preprocess_stage import FakeEvent

    adapter = _load_telegram_adapter()(
        make_platform_config("telegram"), {}, asyncio.Queue()
    )
    mp3 = (bytes.fromhex("fffb9000") + bytes(413)) * 5
    wav = tmp_path / "compat.wav"
    wav.write_bytes(b"RIFF" + bytes(4) + b"WAVE" + bytes(32))

    async def download(url, path):
        with open(path, "wb") as f:
            f.write(mp3)

    update = create_mock_update(
        message_text=None, audio=create_mock_file("https://example.org/song.mp3")
    )
    globals_ = adapter.convert_message.__func__.__globals__
    monkeypatch.setitem(globals_, "download_file", download)
    monkeypatch.setitem(globals_, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(preprocess, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(media_utils, "ensure_wav", AsyncMock(return_value=str(wav)))
    received = await adapter.convert_message(update, _build_context())
    assert received is not None
    event = FakeEvent(received.message)
    event.get_extra = lambda key: None
    event.set_extra = lambda key, value: None
    config = SimpleNamespace(provider_wake_prefix="", provider_settings={})
    stage = preprocess.PreProcessStage()
    await stage.initialize(
        SimpleNamespace(
            astrbot_config={},
            plugin_manager=SimpleNamespace(
                context=SimpleNamespace(get_config=lambda **_: {})
            ),
        )
    )
    await stage.process(event)
    req, _ = await collect_initial_request(event, None, config)
    assert req is not None and req.audio_urls == [str(wav)]
    assert len(set(event.temporary_local_files)) == 2
    for enabled, expected in ((False, wav.read_bytes()), (True, mp3)):
        ctx = await req.assemble_context(preserve_mp3=enabled)
        uri = next(
            p["audio_url"]["url"] for p in ctx["content"] if p["type"] == "audio_url"
        )
        assert base64.b64decode(uri.partition(",")[2]) == expected

    source = next(path for path in tmp_path.iterdir() if path != wav)
    # Also cover the original disappearing after request collection.
    source.unlink()
    ctx = await req.assemble_context(preserve_mp3=True)
    uri = next(
        p["audio_url"]["url"] for p in ctx["content"] if p["type"] == "audio_url"
    )
    assert base64.b64decode(uri.partition(",")[2]) == wav.read_bytes()
    source.write_bytes(mp3)
    # Same-length edits with a restored timestamp must still take precedence.
    before = wav.stat()
    wav.write_bytes(wav.read_bytes()[:-1] + b"x")
    os.utime(wav, ns=(before.st_atime_ns, before.st_mtime_ns))
    ctx = await req.assemble_context(preserve_mp3=True)
    uri = next(
        p["audio_url"]["url"] for p in ctx["content"] if p["type"] == "audio_url"
    )
    assert base64.b64decode(uri.partition(",")[2]) == wav.read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["enqueue", "cancel", "album", "success"])
async def test_telegram_audio_ownership_across_dispatch(tmp_path, monkeypatch, failure):
    from astrbot.core.utils import media_utils

    queue = asyncio.Queue(maxsize=1)
    adapter = _load_telegram_adapter()(make_platform_config("telegram"), {}, queue)
    update = create_mock_update(
        message_text=None, audio=create_mock_file("https://example.org/song.mp3")
    )
    update.message.media_group_id = None
    ctx = _build_context()
    wav = tmp_path / "decoded.wav"

    async def download(url, path):
        Path(path).write_bytes(b"ID3" + bytes(64))
        if wav.exists():
            raise OSError("second download failed")

    async def decode(path):
        wav.write_bytes(b"RIFF" + bytes(4) + b"WAVE" + bytes(32))
        return str(wav)

    globals_ = adapter.convert_message.__func__.__globals__
    monkeypatch.setitem(globals_, "download_file", download)
    monkeypatch.setitem(globals_, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(media_utils, "ensure_wav", decode)
    if failure == "album":
        adapter.media_group_cache["album"] = {"items": [(update, ctx), (update, ctx)]}
        await adapter.process_media_group("album")
        assert queue.empty()
    elif failure == "cancel":
        monkeypatch.setattr(
            adapter, "handle_msg", AsyncMock(side_effect=asyncio.CancelledError)
        )
        with pytest.raises(asyncio.CancelledError):
            await adapter.message_handler(update, ctx)
    elif failure == "enqueue":
        queue.put_nowait(None)
        with pytest.raises(asyncio.QueueFull):
            await adapter.message_handler(update, ctx)
    else:
        await adapter.message_handler(update, ctx)
        assert len(list(tmp_path.iterdir())) == 2
        queue.get_nowait().cleanup_temporary_local_files()
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_telegram_renders_common_buttons_as_inline_keyboard():
    TelegramPlatformEvent = _load_telegram_platform_event()
    client = MockTelegramBuilder.create_bot()
    inline_button = MagicMock(
        side_effect=lambda text, **kwargs: {"text": text, **kwargs}
    )
    inline_markup = MagicMock(side_effect=lambda rows: {"inline_keyboard": rows})
    message = MessageChain(
        [
            Comp.Plain("Pick one"),
            Comp.ActionRow(
                buttons=[
                    Comp.Button(
                        id="approve",
                        label="Approve",
                        action=Comp.Button.CallbackAction(data={"request_id": 7}),
                    ),
                    Comp.Button(
                        id="docs",
                        label="Docs",
                        action=Comp.Button.UrlAction(url="https://example.com/docs"),
                    ),
                ]
            ),
        ]
    )

    with patch.dict(
        TelegramPlatformEvent._build_inline_keyboard.__func__.__globals__,
        {
            "InlineKeyboardButton": inline_button,
            "InlineKeyboardMarkup": inline_markup,
        },
    ):
        await TelegramPlatformEvent.send_with_client(client, message, "123456")

    client.send_message.assert_awaited_once()
    reply_markup = client.send_message.await_args.kwargs["reply_markup"]
    callback_button, url_button = reply_markup["inline_keyboard"][0]
    assert callback_button["text"] == "Approve"
    assert decode_button_callback(callback_button["callback_data"]) == (
        "approve",
        {"request_id": 7},
    )
    assert url_button == {
        "text": "Docs",
        "url": "https://example.com/docs",
    }


@pytest.mark.asyncio
async def test_telegram_callback_data_uses_compact_token_without_data_loss():
    TelegramPlatformEvent = _load_telegram_platform_event()
    inline_button = MagicMock(
        side_effect=lambda text, **kwargs: {"text": text, **kwargs}
    )
    inline_markup = MagicMock(side_effect=lambda rows: {"inline_keyboard": rows})
    row = Comp.ActionRow(
        buttons=[
            Comp.Button(
                id="approve",
                label="Approve",
                action=Comp.Button.CallbackAction(data={"value": "x" * 100}),
            )
        ]
    )

    with patch.dict(
        TelegramPlatformEvent._build_inline_keyboard.__func__.__globals__,
        {
            "InlineKeyboardButton": inline_button,
            "InlineKeyboardMarkup": inline_markup,
        },
    ):
        markup = TelegramPlatformEvent._build_inline_keyboard([row])

    assert markup is not None
    callback_data = markup["inline_keyboard"][0][0]["callback_data"]
    assert len(callback_data.encode("utf-8")) <= 64
    assert decode_button_callback(callback_data) == (
        "approve",
        {"value": "x" * 100},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fallback", "expected"),
    [("Try again?", "Try again?"), (" \n ", "Choose an option:")],
)
async def test_telegram_button_only_message_uses_fallback_text(fallback, expected):
    TelegramPlatformEvent = _load_telegram_platform_event()
    client = MockTelegramBuilder.create_bot()
    inline_button = MagicMock(
        side_effect=lambda text, **kwargs: {"text": text, **kwargs}
    )
    inline_markup = MagicMock(side_effect=lambda rows: {"inline_keyboard": rows})
    message = MessageChain(
        [
            Comp.ActionRow(
                buttons=[
                    Comp.Button(
                        id="retry",
                        label="Retry",
                        action=Comp.Button.CallbackAction(),
                    )
                ],
                fallback_text=fallback,
            )
        ]
    )

    with patch.dict(
        TelegramPlatformEvent._build_inline_keyboard.__func__.__globals__,
        {
            "InlineKeyboardButton": inline_button,
            "InlineKeyboardMarkup": inline_markup,
        },
    ):
        await TelegramPlatformEvent.send_with_client(client, message, "123456")

    client.send_message.assert_awaited_once()
    assert client.send_message.await_args.kwargs["text"] == expected
    assert "reply_markup" in client.send_message.await_args.kwargs


@pytest.mark.asyncio
async def test_telegram_callback_query_becomes_button_interaction():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    adapter.handle_msg = AsyncMock()
    chat = MagicMock(id=-100123, type="supergroup")
    source_message = MagicMock(
        chat=chat,
        message_id=77,
        is_topic_message=False,
        message_thread_id=None,
    )
    sender = MagicMock(id=1001, username="alice")
    query = MagicMock(
        id="callback-1",
        data=encode_button_callback("approve", {"request_id": 7}),
        message=source_message,
        from_user=sender,
    )
    query.answer = AsyncMock()
    update = MagicMock(callback_query=query, effective_chat=chat)

    await adapter.callback_query_handler(update, _build_context())

    query.answer.assert_awaited_once_with()
    adapter.handle_msg.assert_awaited_once()
    message = adapter.handle_msg.await_args.args[0]
    assert message.session_id == "-100123"
    assert message.group_id == "-100123"
    assert message.message_id == "callback-1"
    assert len(message.message) == 1
    interaction = message.message[0]
    assert isinstance(interaction, Comp.ButtonInteraction)
    assert interaction.action_id == "approve"
    assert interaction.data == {"request_id": 7}
    assert interaction.interaction_id == "callback-1"
    assert interaction.source_message_id == "77"
    assert interaction.callback_data == query.data


@pytest.mark.asyncio
async def test_telegram_expired_button_shows_bilingual_alert(monkeypatch):
    from astrbot.core.platform import button_interaction

    clock = [100.0]
    monkeypatch.setattr(button_interaction.time, "time", lambda: clock[0])
    adapter = object.__new__(_load_telegram_adapter())
    adapter.handle_msg = AsyncMock()
    query = MagicMock(data=encode_button_callback("approve", expires_at=160))
    query.answer = AsyncMock()
    clock[0] = 160.0

    for _ in range(2):
        await adapter.callback_query_handler(
            MagicMock(callback_query=query), _build_context()
        )

    assert query.answer.await_count == 2
    query.answer.assert_awaited_with(
        text="按钮已过期，请重新发起操作。 / This button has expired. Please start again.",
        show_alert=True,
    )
    adapter.handle_msg.assert_not_awaited()


@pytest.mark.asyncio
async def test_telegram_foreign_callback_query_is_answered_and_ignored():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    adapter.handle_msg = AsyncMock()
    query = MagicMock(data="foreign-callback")
    query.answer = AsyncMock()
    update = MagicMock(callback_query=query)

    await adapter.callback_query_handler(update, _build_context())

    query.answer.assert_awaited_once_with()
    adapter.handle_msg.assert_not_awaited()


@pytest.mark.asyncio
async def test_telegram_group_stream_keeps_text_across_message_limits():
    limit = RealTelegramPlatformEvent.MAX_MESSAGE_LENGTH
    payload = {"chat_id": "-100123", "message_thread_id": "42"}
    messages: dict[int, str] = {}
    destinations: list[dict] = []

    async def send_message(*, text, **kwargs):
        if not text.strip():
            raise BadRequest("Message text is empty")
        if len(text) > limit:
            raise BadRequest("Message_too_long")
        destinations.append(kwargs)
        message_id = len(messages) + 1
        messages[message_id] = text
        return SimpleNamespace(message_id=message_id)

    async def edit_message_text(*, text, message_id, **kwargs):
        if len(text) > limit:
            raise BadRequest("Message_too_long")
        if messages[message_id] == text and "parse_mode" not in kwargs:
            raise BadRequest("Message is not modified")
        messages[message_id] = text

    client = SimpleNamespace(
        send_message=send_message,
        edit_message_text=edit_message_text,
        send_chat_action=AsyncMock(),
    )
    event = RealTelegramPlatformEvent(
        "msg", MagicMock(), MagicMock(), "session", client
    )

    async def stream(parts):
        for text in parts:
            yield MessageChain(chain=[Comp.Plain(text)])

    parts = ["intro", "x" * (limit - 6) + "😀  " + "y" * limit, "tail"]
    with patch("asyncio.sleep", new_callable=AsyncMock):
        await event._send_streaming_edit("-100123", "42", payload.copy(), stream(parts))
        assert messages[1].endswith("😀")
        assert "".join(messages.values()) == "".join(parts)
        assert destinations == [payload] * 3

        messages.clear()
        await event._send_streaming_edit(
            "-100123", "42", payload.copy(), stream(["a" * (limit - 1) + "Z", "\n"])
        )
        assert messages == {1: "a" * (limit - 1) + "Z"}

        messages.clear()
        html = "**a**\n\n<pre>some code here</pre>"
        await event._send_streaming_edit(
            "-100123", "42", payload.copy(), stream([html])
        )
        assert messages == {1: html}


@pytest.mark.asyncio
async def test_telegram_group_stream_retries_edits_and_flood_control(monkeypatch):
    monkeypatch.setenv("PTB_TIMEDELTA", "1")
    limit = RealTelegramPlatformEvent.MAX_MESSAGE_LENGTH
    first = "**bold** " + "x" * (limit - 9)
    client = MagicMock(
        send_chat_action=AsyncMock(),
        send_message=AsyncMock(
            side_effect=[
                SimpleNamespace(message_id=1),
                RetryAfter(2),
                SimpleNamespace(message_id=2),
            ]
        ),
        edit_message_text=AsyncMock(side_effect=[TimedOut(), True, True]),
    )
    event = RealTelegramPlatformEvent("msg", MagicMock(), MagicMock(), "group", client)

    async def stream():
        yield MessageChain(chain=[Comp.Plain(first[:10])])
        yield MessageChain(chain=[Comp.Plain(first[10:] + "`tail`")])

    with patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
        await event._send_streaming_edit("-123", None, {"chat_id": "-123"}, stream())

    edits = client.edit_message_text.await_args_list
    assert edits[0] == edits[1]
    assert edits[1].kwargs["text"] == "*bold* " + "x" * (limit - 9)
    assert edits[2].kwargs["text"] == "`tail`"
    assert all(call.kwargs["parse_mode"] == "MarkdownV2" for call in edits)
    sleep.assert_any_await(2)


@pytest.mark.asyncio
async def test_telegram_preserves_mention_on_whitespace_only_text():
    message = MessageChain([Comp.At(qq="123", name="alice"), Comp.Plain("  ")])
    client = SimpleNamespace(send_chat_action=AsyncMock(), send_message=AsyncMock())

    await RealTelegramPlatformEvent.send_with_client(client, message, "123456")

    client.send_message.assert_awaited_once()
    assert client.send_message.await_args.kwargs["text"].strip() == "@alice"


@pytest.mark.asyncio
async def test_telegram_skips_blank_chunks_and_keeps_buttons_on_last_text():
    limit = RealTelegramPlatformEvent.MAX_MESSAGE_LENGTH
    body = "A" * (limit + 10)
    message = MessageChain(
        [
            Comp.Plain("\n\n" + body),
            Comp.Plain("  "),
            Comp.ActionRow(
                buttons=[
                    Comp.Button(
                        id="docs",
                        label="Docs",
                        action=Comp.Button.UrlAction(url="https://example.com/docs"),
                    )
                ]
            ),
        ]
    )
    client = SimpleNamespace(send_chat_action=AsyncMock(), send_message=AsyncMock())

    await RealTelegramPlatformEvent.send_with_client(client, message, "123456")

    sent = [call.kwargs for call in client.send_message.await_args_list]
    assert [part["text"] for part in sent] == [body[:limit], body[limit:]]
    assert "reply_markup" not in sent[0]
    assert sent[1]["reply_markup"].inline_keyboard[0][0].text == "Docs"


@pytest.mark.asyncio
async def test_telegram_final_segment_splits_long_markdown_messages():
    TelegramPlatformEvent = _load_telegram_platform_event()
    client = MagicMock()
    client.send_message = AsyncMock()
    event = TelegramPlatformEvent("msg", MagicMock(), MagicMock(), "session", client)

    delta = "A" * (TelegramPlatformEvent.MAX_MESSAGE_LENGTH + 32)
    payload = {"chat_id": "123456"}

    await event._send_final_segment(delta, payload)

    assert client.send_message.await_count == 2
    first_call = client.send_message.await_args_list[0].kwargs
    second_call = client.send_message.await_args_list[1].kwargs
    assert len(first_call["text"]) == TelegramPlatformEvent.MAX_MESSAGE_LENGTH
    assert len(second_call["text"]) == 32
    assert first_call["parse_mode"] == "MarkdownV2"
    assert second_call["parse_mode"] == "MarkdownV2"


@pytest.mark.asyncio
async def test_telegram_final_segment_splits_long_plaintext_when_markdown_fails():
    TelegramPlatformEvent = _load_telegram_platform_event()
    client = MagicMock()
    client.send_message = AsyncMock()
    event = TelegramPlatformEvent("msg", MagicMock(), MagicMock(), "session", client)

    delta = "B" * (TelegramPlatformEvent.MAX_MESSAGE_LENGTH + 18)
    payload = {"chat_id": "123456"}

    with patch(
        "astrbot.core.platform.sources.telegram.tg_event.telegramify_markdown.markdownify",
        side_effect=Exception("boom"),
    ):
        await event._send_final_segment(delta, payload)

    assert client.send_message.await_count == 2
    first_call = client.send_message.await_args_list[0].kwargs
    second_call = client.send_message.await_args_list[1].kwargs
    assert len(first_call["text"]) == TelegramPlatformEvent.MAX_MESSAGE_LENGTH
    assert len(second_call["text"]) == 18
    assert "parse_mode" not in first_call
    assert "parse_mode" not in second_call


@pytest.mark.asyncio
async def test_telegram_polling_error_requests_rebuild_after_threshold():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    adapter._loop = asyncio.get_running_loop()

    assert not adapter._polling_recovery_requested.is_set()

    for _ in range(adapter._polling_recovery_threshold):
        adapter._on_polling_error(MockTelegramNetworkError("proxy disconnected"))

    await asyncio.sleep(0)

    assert adapter._polling_recovery_requested.is_set()


@pytest.mark.asyncio
async def test_telegram_run_rebuilds_application_after_repeated_polling_errors():
    TelegramPlatformAdapter = _load_telegram_adapter()
    module_globals = TelegramPlatformAdapter.__init__.__globals__
    app_one = MockTelegramBuilder.create_application()
    app_one.updater.running = True
    app_two = MockTelegramBuilder.create_application()
    app_two.updater.running = True
    created_apps = [app_one, app_two]

    builder = MagicMock()
    builder.token.return_value = builder
    builder.base_url.return_value = builder
    builder.base_file_url.return_value = builder
    builder.get_updates_request.return_value = builder
    builder.build.side_effect = created_apps

    adapter = None

    def start_polling_side_effect(*args, **kwargs):
        nonlocal adapter
        error_callback = kwargs["error_callback"]
        assert adapter is not None

        async def _emit_errors():
            await asyncio.sleep(0)
            for _ in range(adapter._polling_recovery_threshold):
                error_callback(MockTelegramNetworkError("proxy disconnected"))

        asyncio.create_task(_emit_errors())
        return NoopAwaitable()

    app_one.updater.start_polling.side_effect = start_polling_side_effect

    async def second_start_polling(*args, **kwargs):
        assert adapter is not None
        adapter._terminating = True

    app_two.updater.start_polling.side_effect = second_start_polling

    with patch.dict(
        module_globals,
        {
            "ApplicationBuilder": MagicMock(return_value=builder),
            "AsyncIOScheduler": MagicMock(
                return_value=MockTelegramBuilder.create_scheduler()
            ),
        },
    ):
        adapter = TelegramPlatformAdapter(
            make_platform_config("telegram", telegram_polling_restart_delay=0.1),
            {},
            asyncio.Queue(),
        )
        await adapter.run()

    assert builder.build.call_count == 2
    app_one.updater.stop.assert_awaited()
    app_one.bot.delete_my_commands.assert_not_awaited()
    app_one.stop.assert_awaited()
    app_one.shutdown.assert_awaited()
    app_two.initialize.assert_awaited()
    app_two.start.assert_awaited()


@pytest.mark.asyncio
async def test_telegram_recreate_application_is_skipped_during_termination():
    TelegramPlatformAdapter = _load_telegram_adapter()
    adapter = TelegramPlatformAdapter(
        make_platform_config("telegram"),
        {},
        asyncio.Queue(),
    )
    adapter._terminating = True
    adapter._polling_recovery_requested.set()

    await adapter._recreate_application()

    assert not adapter._polling_recovery_requested.is_set()


@pytest.mark.asyncio
async def test_telegram_run_rebuilds_fresh_application_after_recreate_init_failure():
    TelegramPlatformAdapter = _load_telegram_adapter()
    module_globals = TelegramPlatformAdapter.__init__.__globals__
    app_one = MockTelegramBuilder.create_application()
    app_one.updater.running = True
    app_two = MockTelegramBuilder.create_application()
    app_three = MockTelegramBuilder.create_application()
    app_three.updater.running = True
    created_apps = [app_one, app_two, app_three]

    builder = MagicMock()
    builder.token.return_value = builder
    builder.base_url.return_value = builder
    builder.base_file_url.return_value = builder
    builder.get_updates_request.return_value = builder
    builder.build.side_effect = created_apps

    adapter = None

    def first_start_polling(*args, **kwargs):
        nonlocal adapter
        error_callback = kwargs["error_callback"]
        assert adapter is not None

        async def _emit_errors():
            await asyncio.sleep(0)
            for _ in range(adapter._polling_recovery_threshold):
                error_callback(MockTelegramNetworkError("proxy disconnected"))

        asyncio.create_task(_emit_errors())
        return NoopAwaitable()

    app_one.updater.start_polling.side_effect = first_start_polling
    app_two.initialize.side_effect = TimeoutError("init timeout")

    async def final_start_polling(*args, **kwargs):
        assert adapter is not None
        adapter._terminating = True

    app_three.updater.start_polling.side_effect = final_start_polling

    with patch.dict(
        module_globals,
        {
            "ApplicationBuilder": MagicMock(return_value=builder),
            "AsyncIOScheduler": MagicMock(
                return_value=MockTelegramBuilder.create_scheduler()
            ),
        },
    ):
        adapter = TelegramPlatformAdapter(
            make_platform_config(
                "telegram",
                telegram_polling_restart_delay=0.1,
            ),
            {},
            asyncio.Queue(),
        )
        await adapter.run()

    assert builder.build.call_count == 3
    app_two.stop.assert_awaited()
    app_two.shutdown.assert_awaited()
    app_three.initialize.assert_awaited()
    app_three.start.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("detect_pool_timeouts", [False, True])
async def test_pool_timeout_recovery_bypasses_sdk_error_callback(detect_pool_timeouts):
    recovery = asyncio.Event()
    request = (
        _TelegramPollingRequest(recovery, 3)
        if detect_pool_timeouts
        else HTTPXRequest(connection_pool_size=1)
    )
    callback = Mock()
    async with request:
        with patch.object(
            request._client,
            "request",
            AsyncMock(side_effect=httpx.PoolTimeout("pool exhausted")),
        ) as send:

            async def poll():
                await request.do_request("https://example.invalid/getUpdates", "POST")

            with pytest.raises(TimedOut) as raised:
                await network_retry_loop(
                    action_cb=poll,
                    on_err_cb=callback,
                    description="polling recovery regression",
                    interval=0,
                    max_retries=2,
                )

    assert isinstance(raised.value.__cause__, httpx.PoolTimeout)
    assert send.await_count == 3
    callback.assert_not_called()
    assert recovery.is_set() is detect_pool_timeouts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "interruption",
    [
        httpx.Response(200, json={"ok": True, "result": []}),
        httpx.ReadTimeout("read timeout"),
        httpx.ConnectTimeout("connect timeout"),
        httpx.ConnectError("connection failed"),
    ],
    ids=["empty-poll", "read-timeout", "connect-timeout", "network-error"],
)
async def test_pool_timeout_streak_is_reset(interruption):
    recovery = asyncio.Event()
    pool_timeout = httpx.PoolTimeout("pool exhausted")
    outcomes = [pool_timeout, pool_timeout, interruption, pool_timeout, pool_timeout]
    async with _TelegramPollingRequest(recovery, 3) as request:
        with patch.object(request._client, "request", AsyncMock(side_effect=outcomes)):
            for outcome in outcomes:
                if isinstance(outcome, Exception):
                    with pytest.raises(NetworkError):
                        await request.do_request(
                            "https://example.invalid/getUpdates", "POST"
                        )
                else:
                    assert await request.do_request(
                        "https://example.invalid/getUpdates", "POST"
                    ) == (outcome.status_code, outcome.content)
                assert not recovery.is_set()


@pytest.mark.asyncio
async def test_pool_timeout_detection_preserves_cancellation():
    recovery = asyncio.Event()
    async with _TelegramPollingRequest(recovery, 3) as request:
        with patch.object(
            request._client, "request", AsyncMock(side_effect=asyncio.CancelledError)
        ):
            with pytest.raises(asyncio.CancelledError):
                await request.do_request("https://example.invalid/getUpdates", "POST")
    assert not recovery.is_set()


@pytest.mark.asyncio
async def test_adapter_rebuilds_pool_and_receives_update(monkeypatch):
    clients = []
    polling_requests = []
    received = asyncio.Event()
    broken_pool_attempts = 0
    delivered_update = False

    def build_client(request):
        if isinstance(request, _TelegramPollingRequest):
            polling_requests.append(request)
        broken_pool = len(polling_requests) == 1 and request is polling_requests[0]

        async def respond(http_request):
            nonlocal broken_pool_attempts, delivered_update
            method = http_request.url.path.rsplit("/", 1)[-1]
            if method == "getUpdates":
                if broken_pool:
                    broken_pool_attempts += 1
                    # Yield as a real pool acquisition would, allowing recovery to run.
                    await asyncio.sleep(0.01)
                    raise httpx.PoolTimeout("pool exhausted")
                if not delivered_update:
                    delivered_update = True
                    result = [
                        {
                            "update_id": 42,
                            "message": {
                                "message_id": 1,
                                "date": 0,
                                "chat": {"id": 123, "type": "private"},
                                "text": "recovered",
                            },
                        }
                    ]
                else:
                    await asyncio.sleep(0.01)
                    result = []
            elif method == "getMe":
                result = {
                    "id": 123456,
                    "is_bot": True,
                    "first_name": "Test",
                    "username": "test_bot",
                }
            else:
                assert method == "deleteWebhook"
                result = True
            return httpx.Response(200, json={"ok": True, "result": result})

        client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        clients.append(client)
        return client

    async def receive(update, context):
        assert update.message.text == "recovered"
        received.set()

    monkeypatch.setattr(HTTPXRequest, "_build_client", build_client)
    monkeypatch.setattr(
        RealTelegramPlatformAdapter, "message_handler", AsyncMock(side_effect=receive)
    )
    adapter = RealTelegramPlatformAdapter(
        make_platform_config(
            "telegram",
            telegram_token="123456:TEST",
            telegram_command_register=False,
            telegram_command_auto_refresh=False,
            telegram_polling_restart_delay=0.1,
        ),
        {},
        asyncio.Queue(),
    )
    first_application = adapter.application
    task = asyncio.create_task(adapter.run())
    try:
        await asyncio.wait_for(received.wait(), timeout=5)
        assert broken_pool_attempts >= 3
        assert len(polling_requests) == 2
        assert adapter.application is not first_application
        assert not first_application.running
        assert not first_application.updater.running
        assert all(client.is_closed for client in clients[:2])
        assert not any(client.is_closed for client in clients[2:])
        assert adapter._consecutive_polling_failures == 0
    finally:
        await adapter.terminate()
        await asyncio.wait_for(task, timeout=5)
    assert len(polling_requests) == 2
    assert all(client.is_closed for client in clients)
