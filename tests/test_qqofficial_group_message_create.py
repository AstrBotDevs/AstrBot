import asyncio
import base64
import re
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image as PILImage
from qqbot import (
    APIError,
    C2CMessage,
    ChannelMessage,
    DirectMessage,
    GroupMessage,
    parse_event,
)
from qqofficial_helpers import deliver

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Image, Plain, Reply
from astrbot.api.platform import AstrBotMessage, Group, MessageMember, PlatformMetadata
from astrbot.core.message.mention_render import follow_up_text
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.sources.qqofficial import qqofficial_group_info
from astrbot.core.platform.sources.qqofficial.qqofficial_group_info import get_qq_group
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialMessageEvent,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    QQOfficialClient,
    QQOfficialPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_adapter import (
    QQOfficialWebhookPlatformAdapter,
)


def _make_group_payload(
    *,
    message_id: str = "msg-1",
    content: str = "hello world",
    mentions: list[dict] | None = None,
    member_openid: str = "member-1",
    group_openid: str = "group-1",
    message_type: int | None = None,
    msg_elements: list[dict] | None = None,
    message_reference: dict | None = None,
    group_name: str | None = None,
) -> dict:
    data = {
        "id": f"event-{message_id}",
        "d": {
            "id": message_id,
            "content": content,
            "author": {"member_openid": member_openid},
            "group_openid": group_openid,
            "mentions": mentions or [],
            "attachments": [],
        },
    }
    if message_type is not None:
        data["d"]["message_type"] = message_type
    if msg_elements is not None:
        data["d"]["msg_elements"] = msg_elements
    if message_reference is not None:
        data["d"]["message_reference"] = message_reference
    if group_name is not None:
        data["d"]["group_name"] = group_name
    return data


def _dispatch_group_message(
    payload: dict, event_name: str = "group_message_create"
) -> tuple[str, GroupMessage]:
    message = parse_event({"op": 0, "t": event_name.upper(), **payload})
    assert isinstance(message, GroupMessage)
    return message.name.lower(), message


@pytest.mark.asyncio
async def test_group_message_create_parser_is_registered_and_dispatches_group_message():
    QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )

    event_name, message = _dispatch_group_message(_make_group_payload())

    assert event_name == "group_message_create"
    assert isinstance(message, GroupMessage)
    assert message.group_openid == "group-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["plain group message", ""])
async def test_parse_group_message_create_plain_message_has_no_at_component(content):
    _, message = _dispatch_group_message(
        _make_group_payload(
            content=content,
            group_name="Incoming Group",
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    assert abm.type == MessageType.GROUP_MESSAGE
    assert abm.sender.user_id == "member-1"
    assert abm.group_id == "group-1"
    assert abm.group is not None
    assert abm.group.group_name == "Incoming Group"
    assert abm.message_str == content
    assert not any(isinstance(component, At) for component in abm.message)
    assert [
        component.text for component in abm.message if isinstance(component, Plain)
    ] == [content]


@pytest.mark.asyncio
async def test_parse_group_message_create_quoted_context():
    _, message = _dispatch_group_message(
        _make_group_payload(
            content="answer",
            message_type=103,
            message_reference={"message_id": "quoted-1"},
            msg_elements=[
                {
                    "content": "quoted text",
                    "attachments": [
                        {
                            "content_type": "image/png",
                            "filename": "quoted.png",
                            "url": "img.example.com/quoted.png",
                        }
                    ],
                }
            ],
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    assert getattr(message, "message_type") == 103
    assert getattr(message, "msg_elements")[0]["content"] == "quoted text"
    reply = abm.message[0]
    assert isinstance(reply, Reply)
    assert reply.id == "quoted-1"
    assert reply.message_str == "quoted text"
    assert isinstance(reply.chain[0], Plain)
    assert reply.chain[0].text == "quoted text"
    assert isinstance(reply.chain[1], Image)
    assert reply.chain[1].file == "https://img.example.com/quoted.png"
    assert abm.message_str == "answer"
    assert [
        component.text for component in abm.message if isinstance(component, Plain)
    ][-1] == "answer"


@pytest.mark.parametrize(
    "mention_markup",
    ["<@bot-123>", "<@!bot-123>", '<qqbot-at-user id="bot-123" />'],
)
@pytest.mark.asyncio
async def test_parse_group_message_create_bot_mention_cleans_plain_text(
    mention_markup: str,
):
    _, message = _dispatch_group_message(
        _make_group_payload(
            content=f"{mention_markup} hello there",
            mentions=[{"id": "bot-123", "is_you": True}],
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    assert isinstance(abm.message[0], At)
    assert abm.message[0].qq == "bot-123"
    assert abm.self_id == "bot-123"
    assert isinstance(abm.message[1], Plain)
    assert abm.message[1].text == " hello there"
    assert abm.message_str == "hello there"
    assert abm.sender.user_id == "member-1"
    assert abm.group_id == "group-1"


@pytest.mark.parametrize(
    ("content", "mention_id", "expected"),
    [
        ("before<@bot-123>after", "bot-123", "before after"),
        ("before <@bot-123><@!bot-123> after", "bot-123", "before after"),
        (
            'before<qqbot-at-user id="bot-123" />after',
            "bot-123",
            "before after",
        ),
        ("before<@other-user>after", "bot-123", "before<@other-user>after"),
        ("before<@bot.123>after", "bot.123", "before after"),
    ],
)
def test_strip_bot_mention_markup_preserves_word_boundaries(
    content: str,
    mention_id: str,
    expected: str,
):
    normalized = QQOfficialPlatformAdapter._strip_bot_mention_markup(
        content,
        mention_id,
    )

    assert normalized.strip() == expected


@pytest.mark.asyncio
async def test_parse_to_qqofficial_preserves_at_component_order():
    parsed = await QQOfficialMessageEvent._parse_to_qqofficial(
        MessageChain(chain=[At(qq="member-1"), Plain(" hello"), At(qq="all")]),
        allow_at_everyone=True,
    )

    assert parsed[0] == '<qqbot-at-user id="member-1" /> hello<qqbot-at-everyone />'


@pytest.mark.asyncio
async def test_parse_to_qqofficial_ignores_at_everyone_by_default():
    parsed = await QQOfficialMessageEvent._parse_to_qqofficial(
        MessageChain(chain=[Plain("hello"), At(qq="all")])
    )

    assert parsed[0] == "hello"


@pytest.mark.parametrize("qq", [None, ""])
@pytest.mark.asyncio
async def test_parse_to_qqofficial_ignores_empty_at_component(qq: str | None):
    mention = At(qq="placeholder")
    mention.qq = cast(Any, qq)
    chain = MessageChain(chain=[mention, Plain("hello")])

    parsed = await QQOfficialMessageEvent._parse_to_qqofficial(chain)

    assert parsed[0] == "hello"


@pytest.mark.asyncio
@pytest.mark.parametrize("scene", ["c2c", "direct", "guild"])
async def test_reply_at_everyone_respects_destination(scene: str):
    if scene == "c2c":
        raw = C2CMessage(
            {
                "op": 0,
                "t": "C2C_MESSAGE_CREATE",
                "id": "event-c2c",
                "d": {
                    "id": "msg-c2c",
                    "author": {"user_openid": "user-1"},
                    "content": "ping",
                    "timestamp": "0",
                },
            }
        )
    elif scene == "direct":
        raw = DirectMessage(
            {
                "op": 0,
                "t": "DIRECT_MESSAGE_CREATE",
                "id": "event-direct",
                "d": {
                    "id": "msg-direct",
                    "guild_id": "guild-1",
                    "channel_id": "dm-channel-1",
                    "author": {"id": "user-1", "username": "User"},
                    "content": "ping",
                },
            }
        )
    else:
        raw = ChannelMessage(
            {
                "op": 0,
                "t": "AT_MESSAGE_CREATE",
                "id": "event-guild",
                "d": {
                    "id": "msg-guild",
                    "channel_id": "channel-1",
                    "author": {"id": "user-1", "username": "User"},
                    "content": "ping",
                },
            }
        )
    abm = AstrBotMessage()
    abm.type = (
        MessageType.GROUP_MESSAGE if scene == "guild" else MessageType.FRIEND_MESSAGE
    )
    abm.raw_message = raw
    abm.message_id = raw.id
    abm.session_id = "user-1" if scene == "c2c" else "channel-1"
    api = SimpleNamespace(
        send_channel=AsyncMock(),
        send_dm=AsyncMock(),
    )
    event = QQOfficialMessageEvent(
        "",
        abm,
        PlatformMetadata(name="qq_official", description="test", id="test"),
        abm.session_id,
        cast(Any, SimpleNamespace(messages=api)),
    )
    event.post_c2c_message = AsyncMock()
    chain = MessageChain(
        chain=[Plain("hello"), At(qq="all")],
        use_markdown_=False,
    )
    event.send_buffer = chain

    await event._post_send_one(chain)

    if scene == "c2c":
        kwargs = event.post_c2c_message.await_args.kwargs
    elif scene == "direct":
        kwargs = api.send_dm.await_args.kwargs
    else:
        kwargs = api.send_channel.await_args.kwargs
    expected = "hello<qqbot-at-everyone />" if scene == "guild" else "hello"
    assert kwargs["content"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True])
@pytest.mark.parametrize(
    ("event_name", "content", "mentions", "expected_chain"),
    [
        ("group_message_create", "hello", None, [Plain("hello")]),
        (
            "group_at_message_create",
            "hello",
            None,
            [At(qq="qq_official"), Plain("hello")],
        ),
        (
            "group_message_create",
            "hello",
            [{"id": "bot-1", "is_you": True, "username": "Bot"}],
            [At(qq="bot-1", name="Bot"), Plain("hello")],
        ),
        (
            "group_at_message_create",
            "before <@bot-1> after",
            [{"id": "bot-1", "is_you": True, "username": "Bot"}],
            [Plain("before "), At(qq="bot-1", name="Bot"), Plain(" after")],
        ),
    ],
)
async def test_group_message_handler_maps_group_session_and_mentions(
    webhook, event_name, content, mentions, expected_chain
):
    payload = _make_group_payload(content=content, mentions=mentions)
    if mentions is None:
        payload["d"].pop("mentions")
    _event, message = _dispatch_group_message(payload, event_name)
    committed: list = []
    remembered_scenes: list[tuple[str, str]] = []
    remembered_ids: list[tuple[str, str]] = []

    class PlatformStub:
        def remember_session_scene(self, session_id: str, scene: str) -> None:
            remembered_scenes.append((session_id, scene))

        def remember_session_message_id(self, session_id: str, message_id: str) -> None:
            remembered_ids.append((session_id, message_id))

        def create_event(self, message_obj):
            return message_obj

        def commit_event(self, event) -> None:
            committed.append(event)

    async with QQOfficialClient("123", "secret", cast(Any, PlatformStub())) as client:
        client.groups.get = AsyncMock(return_value={})
        await deliver(client, message.raw, webhook=webhook)

    assert remembered_scenes == [("group-1", "group")]
    assert remembered_ids == [("group-1", "msg-1")]
    assert committed[0].type == MessageType.GROUP_MESSAGE
    assert committed[0].group_id == "group-1"
    assert committed[0].session_id == "group-1"
    assert committed[0].message == expected_chain
    mentions_in_chain = [part.qq for part in expected_chain if isinstance(part, At)]
    if mentions_in_chain:
        assert committed[0].self_id == mentions_in_chain[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_webhook", [False, True])
async def test_get_group_uses_authenticated_client_for_ws_and_webhook(use_webhook):
    _, message = _dispatch_group_message(
        _make_group_payload(group_name="Incoming Group")
    )
    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )
    abm.session_id = abm.group_id

    if use_webhook:
        adapter = QQOfficialWebhookPlatformAdapter(
            {
                "id": "qq-official-webhook-test",
                "appid": "123",
                "secret": "secret",
            },
            {},
            asyncio.Queue(),
        )
    else:
        adapter = QQOfficialPlatformAdapter(
            {
                "id": "qq-official-test",
                "appid": "123",
                "secret": "secret",
                "enable_group_c2c": True,
                "enable_guild_direct_message": False,
            },
            {},
            asyncio.Queue(),
        )

    request = AsyncMock(
        return_value={
            "group_openid": "group-1",
            "group_name": "API Group",
            "group_member_num": 42,
        }
    )
    adapter.client.groups.get = request
    event = adapter.create_event(abm)

    group = await event.get_group()

    assert group is abm.group
    assert group.group_id == "group-1"
    assert group.group_name == "API Group"
    assert group.member_count == 42
    request.assert_awaited_once_with("group-1")


@pytest.mark.asyncio
async def test_get_group_keeps_incoming_metadata_when_group_info_api_fails():
    _, message = _dispatch_group_message(
        _make_group_payload(group_name="Incoming Group")
    )
    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )
    abm.session_id = abm.group_id
    bot = SimpleNamespace(
        groups=SimpleNamespace(get=AsyncMock(side_effect=PermissionError))
    )
    event = QQOfficialMessageEvent(
        abm.message_str,
        abm,
        SimpleNamespace(name="qq_official", id="qq-official-test"),
        abm.session_id,
        cast(Any, bot),
    )

    group = await event.get_group()

    assert group is abm.group
    assert group.group_id == "group-1"
    assert group.group_name == "Incoming Group"
    assert group.member_count is None


@pytest.mark.asyncio
@pytest.mark.parametrize("use_webhook", [False, True])
@pytest.mark.parametrize(
    "handler_name", ["on_group_message_create", "on_group_at_message_create"]
)
async def test_group_name_is_cached_before_event_creation(
    use_webhook, handler_name, monkeypatch
):
    """Enrich both QQ transports before creating and committing inbound events."""
    adapter_class = (
        QQOfficialWebhookPlatformAdapter if use_webhook else QQOfficialPlatformAdapter
    )
    adapter = adapter_class(
        {
            "id": "qq-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    started = asyncio.Event()
    release = asyncio.Event()

    async def fetch(_route):
        started.set()
        await release.wait()
        return {"group_name": "API Group", "group_member_num": 42}

    request = AsyncMock(side_effect=fetch)
    adapter.client.groups.get = request
    events = []
    create_event = adapter.create_event

    def create_enriched_event(abm):
        assert abm.group.group_name == "API Group"
        assert abm.group.member_count == 42
        return create_event(abm)

    monkeypatch.setattr(adapter, "create_event", create_enriched_event)
    monkeypatch.setattr(adapter, "commit_event", events.append)
    messages = [
        _dispatch_group_message(_make_group_payload(message_id=f"msg-{i}"))[1]
        for i in range(3)
    ]
    tasks = [
        asyncio.create_task(getattr(adapter.client, handler_name)(message))
        for message in messages
    ]
    await started.wait()
    assert not events
    release.set()
    await asyncio.gather(*tasks)

    assert len(events) == 3
    assert request.await_count == 1
    assert all(event.message_obj.group.group_name == "API Group" for event in events)
    assert (await events[0].get_group()).group_name == "API Group"
    assert request.await_count == 1


@pytest.mark.asyncio
async def test_group_info_cache_expiry_failure_and_client_isolation(monkeypatch):
    """Retry cached failures after five minutes and keep successful bot caches separate."""
    clock = [100.0]
    monkeypatch.setattr(qqofficial_group_info, "monotonic", lambda: clock[0])
    request = AsyncMock(
        side_effect=[
            PermissionError("not allowlisted"),
            {"group_name": "API Group"},
            {"group_name": "Renamed Group"},
        ]
    )
    bot = SimpleNamespace(groups=SimpleNamespace(get=request))
    for _ in range(2):
        group = Group(group_id="group-1", group_name="Incoming Group")
        assert (await get_qq_group(bot, group)).group_name == "Incoming Group"
    assert request.await_count == 1

    clock[0] += qqofficial_group_info.GROUP_INFO_FAILURE_TTL
    assert (
        await get_qq_group(bot, Group(group_id="group-1"))
    ).group_name == "API Group"
    clock[0] += qqofficial_group_info.GROUP_INFO_CACHE_TTL - 1
    assert (
        await get_qq_group(bot, Group(group_id="group-1"))
    ).group_name == "API Group"
    assert request.await_count == 2
    clock[0] += 1
    assert (
        await get_qq_group(bot, Group(group_id="group-1"))
    ).group_name == "Renamed Group"
    assert request.await_count == 3

    other_request = AsyncMock(return_value={"group_name": "Other Bot Group"})
    other_bot = SimpleNamespace(groups=SimpleNamespace(get=other_request))
    assert (
        await get_qq_group(other_bot, Group(group_id="group-1"))
    ).group_name == "Other Bot Group"
    other_request.assert_awaited_once()


@pytest.mark.asyncio
async def test_group_info_cache_is_bounded_and_timeout_preserves_messages(monkeypatch):
    """Evict least-recently-used groups and bound delays from unavailable APIs."""
    monkeypatch.setattr(qqofficial_group_info, "GROUP_INFO_CACHE_MAX_SIZE", 2)
    request = AsyncMock(return_value={"group_name": "Cached Group"})
    bot = SimpleNamespace(groups=SimpleNamespace(get=request))
    for group_id in ("1", "2", "1", "3"):
        await get_qq_group(bot, Group(group_id=group_id))
    assert list(bot._astrbot_group_info_cache) == ["1", "3"]
    assert request.await_count == 3

    monkeypatch.setattr(qqofficial_group_info, "GROUP_INFO_REQUEST_TIMEOUT", 0.01)

    async def never_responds(_route):
        await asyncio.Event().wait()

    request.side_effect = never_responds
    group = Group(group_id="timeout", group_name="Incoming Group")
    assert await get_qq_group(bot, group) is group
    assert group.group_name == "Incoming Group"
    await get_qq_group(bot, group)
    assert request.await_count == 4


@pytest.mark.asyncio
async def test_get_group_loads_channel_and_parent_guild_metadata():
    message = ChannelMessage(
        {
            "op": 0,
            "t": "AT_MESSAGE_CREATE",
            "id": "event-channel-1",
            "d": {
                "id": "channel-message-1",
                "content": "<@!bot-1> hello channel",
                "author": {"id": "user-1", "username": "Alice"},
                "channel_id": "channel-1",
                "channel_name": "Incoming Channel",
                "guild_id": "guild-1",
                "mentions": [{"id": "bot-1", "is_you": True}],
                "attachments": [],
            },
        }
    )
    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )
    abm.session_id = abm.group_id
    api = SimpleNamespace(
        get_channel=AsyncMock(
            return_value={
                "id": "channel-1",
                "guild_id": "guild-1",
                "name": "API Channel",
            }
        ),
        get_guild=AsyncMock(
            return_value={
                "id": "guild-1",
                "icon": "https://example.com/guild.png",
                "owner_id": "owner-1",
                "member_count": "128",
            }
        ),
    )
    event = QQOfficialMessageEvent(
        abm.message_str,
        abm,
        SimpleNamespace(name="qq_official", id="qq-official-test"),
        abm.session_id,
        cast(
            Any,
            SimpleNamespace(
                channels=SimpleNamespace(get=api.get_channel),
                guilds=SimpleNamespace(get=api.get_guild),
            ),
        ),
    )

    assert abm.group is not None
    assert abm.group.group_name == "Incoming Channel"

    group = await event.get_group()

    assert group.group_id == "channel-1"
    assert group.group_name == "API Channel"
    assert group.group_avatar == "https://example.com/guild.png"
    assert group.group_owner == "owner-1"
    assert group.member_count == 128
    api.get_channel.assert_awaited_once_with("channel-1")
    api.get_guild.assert_awaited_once_with("guild-1")


@pytest.mark.asyncio
async def test_ws_group_send_by_session_without_cached_msg_id_omits_msg_id():
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-1"}),
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=[Plain("proactive hello")]),
    )

    adapter.client.messages.send_group.assert_awaited_once()
    kwargs = adapter.client.messages.send_group.await_args.kwargs
    assert kwargs["group_openid"] == "group-1"
    assert kwargs["markdown"]["content"] == "proactive hello"
    assert kwargs["msg_type"] == 2
    assert "content" not in kwargs
    assert "msg_id" not in kwargs
    assert "msg_seq" in kwargs
    assert adapter._session_last_message_id["group-1"] == "sent-1"


@pytest.mark.asyncio
async def test_ws_group_send_by_session_with_cached_msg_id_still_omits_msg_id():
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-2"}),
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"
    adapter._session_last_message_id["group-1"] = "stale-msg-id"

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=[Plain("proactive with cache")]),
    )

    adapter.client.messages.send_group.assert_awaited_once()
    kwargs = adapter.client.messages.send_group.await_args.kwargs
    assert kwargs["group_openid"] == "group-1"
    assert kwargs["markdown"]["content"] == "proactive with cache"
    assert kwargs["msg_type"] == 2
    assert "content" not in kwargs
    assert "msg_id" not in kwargs
    assert "msg_seq" in kwargs


@pytest.mark.asyncio
async def test_ws_group_send_by_session_with_at_uses_text_chain_markup():
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-at"}),
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"
    chain = MessageChain(chain=[At(qq="member-1"), Plain(" hello"), At(qq="all")])
    chain.use_markdown(False)

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "group-1"),
        chain,
    )

    kwargs = adapter.client.messages.send_group.await_args.kwargs
    assert (
        kwargs["content"]
        == '<qqbot-at-user id="member-1" /> hello<qqbot-at-everyone />'
    )
    assert "markdown" not in kwargs


@pytest.mark.asyncio
async def test_media_upload_propagates_qq_api_error():
    """QQ upload errors propagate so callers cannot report a false success."""
    request = AsyncMock(
        side_effect=APIError("413 Request Entity Too Large", status=413)
    )
    send_helper = SimpleNamespace(
        bot=SimpleNamespace(files=SimpleNamespace(upload_group=request))
    )

    with pytest.raises(APIError, match="413 Request Entity Too Large"):
        await QQOfficialMessageEvent.upload_group_and_c2c_media(
            send_helper,
            "https://example.com/large.bin",
            QQOfficialMessageEvent.FILE_FILE_TYPE,
            group_openid="group-1",
        )


@pytest.mark.asyncio
async def test_webhook_group_send_by_session_without_cached_msg_id_omits_msg_id():
    adapter = QQOfficialWebhookPlatformAdapter(
        {
            "id": "qq-official-webhook-test",
            "appid": "123",
            "secret": "secret",
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-1"}),
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"

    await adapter.send_by_session(
        MessageSession("qq_official_webhook", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=[Plain("webhook proactive hello")]),
    )

    adapter.client.messages.send_group.assert_awaited_once()
    kwargs = adapter.client.messages.send_group.await_args.kwargs
    assert kwargs["group_openid"] == "group-1"
    assert kwargs["markdown"]["content"] == "webhook proactive hello"
    assert kwargs["msg_type"] == 2
    assert "content" not in kwargs
    assert "msg_id" not in kwargs
    assert "msg_seq" in kwargs
    assert adapter._session_last_message_id["group-1"] == "sent-1"


@pytest.mark.asyncio
async def test_webhook_send_by_session_sends_every_split_media_chain(tmp_path):
    adapter = QQOfficialWebhookPlatformAdapter(
        {
            "id": "qq-official-webhook-test",
            "appid": "123",
            "secret": "secret",
        },
        {},
        asyncio.Queue(),
    )
    images = []
    image_ids = {}
    for color in ("red", "blue"):
        image_path = tmp_path / f"{color}.png"
        PILImage.new("RGB", (2, 2), color).save(image_path)
        images.append(Image(file=str(image_path)))
        image_ids[image_path.read_bytes()] = color

    async def upload(group_openid, file_type, *, file_data, file_name):
        assert group_openid == "group-1" and file_type == 1 and file_name == "image.png"
        image_id = image_ids[base64.b64decode(file_data)]
        return {"file_uuid": image_id, "file_info": image_id, "ttl": 0}

    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-1"}),
    )
    adapter.client.files.upload_group = upload
    adapter._session_scene["group-1"] = "group"

    await adapter.send_by_session(
        MessageSession("qq_official_webhook", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=images),
    )

    calls = adapter.client.messages.send_group.await_args_list
    assert [call.kwargs["media"]["file_uuid"] for call in calls] == ["red", "blue"]
    for call in calls:
        assert call.kwargs["group_openid"] == "group-1"
        assert call.kwargs["msg_type"] == 7


def test_qqofficial_ws_is_not_excluded_from_segmented_reply():
    stage = RespondStage()
    stage.enable_seg = True
    stage.only_llm_result = False
    result = MessageEventResult(chain=[Plain("hello")])

    event = SimpleNamespace(
        get_result=lambda: result,
        get_platform_name=lambda: "qq_official",
    )

    assert stage.is_seg_reply_required(cast(Any, event)) is True


def test_qqofficial_webhook_remains_excluded_from_segmented_reply():
    stage = RespondStage()
    stage.enable_seg = True
    stage.only_llm_result = False
    result = MessageEventResult(chain=[Plain("hello")])

    event = SimpleNamespace(
        get_result=lambda: result,
        get_platform_name=lambda: "qq_official_webhook",
    )

    assert stage.is_seg_reply_required(cast(Any, event)) is False


@pytest.mark.asyncio
async def test_result_decorate_segments_qqofficial_ws_plain_result():
    stage = ResultDecorateStage()
    stage.reply_prefix = ""
    stage.content_safe_check_reply = False
    stage.enable_segmented_reply = True
    stage.only_llm_result = False
    stage.words_count_threshold = 100
    stage.split_mode = "words"
    stage.split_words = ["。"]
    stage.split_words_pattern = re.compile(r"(.*?(。)|.+$)", re.DOTALL)
    stage.content_cleanup_rule = ""
    stage.show_reasoning = False
    stage.tts_trigger_probability = 0
    stage.reply_with_mention = False
    stage.reply_with_quote = False
    stage.forward_threshold = 1000
    config = {
        "provider_tts_settings": {
            "enable": False,
            "use_file_service": False,
            "dual_output": False,
        },
        "callback_api_base": "",
        "t2i": False,
    }
    context = SimpleNamespace(
        get_config=lambda **_: config,
        get_using_tts_provider_async=AsyncMock(return_value=None),
    )
    setattr(
        stage,
        "ctx",
        SimpleNamespace(
            plugin_manager=SimpleNamespace(context=context),
            astrbot_config=config,
        ),
    )
    result = MessageEventResult(
        chain=[Plain("第一段。第二段。")],
        result_content_type=ResultContentType.LLM_RESULT,
    )

    event = SimpleNamespace(
        plugins_name=None,
        unified_msg_origin="qq_official:GroupMessage:group-1",
        get_result=lambda: result,
        get_platform_name=lambda: "qq_official",
        is_stopped=lambda: False,
        get_extra=lambda *_args, **_kwargs: None,
    )

    processed = stage.process(cast(Any, event))
    if hasattr(processed, "__aiter__"):
        async for _ in cast(Any, processed):
            pass
    else:
        yielded = await cast(Any, processed)
        if yielded is not None:
            async for _ in cast(Any, yielded):
                pass

    assert [comp.text for comp in result.chain if isinstance(comp, Plain)] == [
        "第一段",
        "第二段",
    ]


@pytest.mark.asyncio
async def test_ws_group_send_by_session_use_markdown_false_sends_content():
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-1"}),
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=[Plain("plain content")], use_markdown_=False),
    )

    kwargs = adapter.client.messages.send_group.await_args.kwargs
    assert kwargs["content"] == "plain content"
    assert "markdown" not in kwargs
    assert "msg_type" not in kwargs


@pytest.mark.asyncio
async def test_ws_group_send_by_session_with_media_uses_msg_type_7(tmp_path):
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(return_value={"id": "sent-media"}),
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"

    path = tmp_path / "image.png"
    PILImage.new("RGB", (2, 2), "red").save(path)
    upload = AsyncMock(return_value={"file_uuid": "u-1", "file_info": "i-1", "ttl": 0})
    adapter.client.files.upload_group = upload
    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=[Plain("caption"), Image(file=str(path))]),
    )

    upload.assert_awaited_once_with(
        "group-1",
        1,
        file_data=base64.b64encode(path.read_bytes()).decode(),
        file_name="image.png",
    )
    kwargs = adapter.client.messages.send_group.await_args.kwargs
    assert kwargs["msg_type"] == 7
    assert "markdown" not in kwargs
    assert kwargs["content"] == "caption"
    assert kwargs["media"]["file_uuid"] == "u-1"


@pytest.mark.asyncio
async def test_friend_send_by_session_renders_markdown():
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    request = AsyncMock(return_value={"id": "sent-c2c"})
    adapter.client.messages.send_c2c = request

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.FRIEND_MESSAGE, "user-1"),
        MessageChain(chain=[At(qq="all"), Plain("hello friend")]),
    )

    request.assert_awaited_once()
    json_payload = request.await_args.kwargs
    assert request.await_args.args == ("user-1",)
    assert json_payload["markdown"]["content"] == "hello friend"
    assert json_payload["msg_type"] == 2


@pytest.mark.asyncio
async def test_guild_channel_split_send_uses_original_msg_id(tmp_path):
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    adapter.client.messages = SimpleNamespace(
        send_group=AsyncMock(),
        send_channel=AsyncMock(return_value={"id": "sent-guild"}),
    )
    adapter._session_scene["guild-channel-1"] = "channel"
    adapter._session_last_message_id["guild-channel-1"] = "cached-msg-id"
    images = []
    for color in ("red", "blue"):
        path = tmp_path / f"{color}.png"
        PILImage.new("RGB", (2, 2), color).save(path)
        images.append(Image(file=str(path)))

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "guild-channel-1"),
        MessageChain(chain=[Plain("guild text"), At(qq="all"), *images]),
    )

    first, second = adapter.client.messages.send_channel.await_args_list
    assert first.kwargs["markdown"]["content"] == "guild text<qqbot-at-everyone />"
    for call in (first, second):
        assert call.kwargs["msg_id"] == "cached-msg-id"
        assert call.kwargs["channel_id"] == "guild-channel-1"
        assert "msg_type" not in call.kwargs


def test_split_message_chain_by_media_preserves_use_markdown():
    # Splitting a mixed text/media chain must keep use_markdown_ on every chunk,
    # otherwise _send_by_session_common would treat text chunks as Markdown even
    # when markdown was explicitly disabled. Regression test for the sourcery review.
    chain = MessageChain(
        chain=[
            Plain("text before"),
            Image(file="https://example.com/1.png"),
            Image(file="https://example.com/2.png"),
        ],
        use_markdown_=False,
    )
    chunks = QQOfficialMessageEvent._split_message_chain_by_media(chain)
    assert len(chunks) == 2
    assert chunks[0].chain[0].text == "text before"
    assert all(chunk.use_markdown_ is False for chunk in chunks)


@pytest.mark.asyncio
async def test_group_send_by_session_falls_back_to_content_when_markdown_rejected():
    # When QQ rejects a markdown payload, the proactive send must retry in content
    # mode instead of propagating the exception. Regression test for the sourcery
    # review of the proactive markdown payload.
    adapter = QQOfficialPlatformAdapter(
        {
            "id": "qq-official-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        asyncio.Queue(),
    )
    posting = AsyncMock(
        side_effect=[
            APIError("不允许发送原生 markdown", status=400, code=40034012),
            {"id": "sent-fallback"},
        ]
    )
    adapter.client.messages = SimpleNamespace(
        send_group=posting,
        send_channel=AsyncMock(),
    )
    adapter._session_scene["group-1"] = "group"

    await adapter.send_by_session(
        MessageSession("qq_official", MessageType.GROUP_MESSAGE, "group-1"),
        MessageChain(chain=[Plain("**bold** text")]),
    )

    assert posting.await_count == 2
    first = posting.await_args_list[0].kwargs
    second = posting.await_args_list[1].kwargs
    assert first["markdown"]["content"] == "**bold** text"
    assert first["msg_type"] == 2
    assert "markdown" not in second
    assert second["content"] == "**bold** text"
    assert second["msg_type"] == 0


@pytest.mark.asyncio
async def test_passive_reply_echo_builds_no_reply_component():
    """A `message_type=103` echo with no message id is not a user quote.

    QQ tags a passive reply with 103 and puts the previous message in
    `msg_elements`, so an ordinary `@bot` after a reply arrives looking like a
    quote. Downstream plugins then verify the wrong message.
    """
    _, message = _dispatch_group_message(
        _make_group_payload(
            content="is the earth flat?",
            message_type=103,
            message_reference=None,
            msg_elements=[
                {
                    "content": "the previous bot answer",
                    "attachments": [],
                }
            ],
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    assert not any(isinstance(component, Reply) for component in abm.message)
    assert [
        component.text for component in abm.message if isinstance(component, Plain)
    ] == ["is the earth flat?"]


@pytest.mark.asyncio
async def test_quoted_element_id_still_builds_reply_without_reference():
    """A quoted element carrying its own id is a real quote even without `message_reference`."""
    _, message = _dispatch_group_message(
        _make_group_payload(
            content="answer",
            message_type=103,
            message_reference=None,
            msg_elements=[
                {
                    "id": "element-7",
                    "content": "quoted text",
                    "attachments": [],
                }
            ],
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    reply = abm.message[0]
    assert isinstance(reply, Reply)
    assert reply.id == "element-7"
    assert reply.message_str == "quoted text"


@pytest.mark.asyncio
async def test_quoted_element_msg_idx_builds_reply_without_reference():
    """QQ group manual quotes identify the referenced element by `msg_idx`."""
    _, message = _dispatch_group_message(
        _make_group_payload(
            content="答案",
            message_type=103,
            message_reference=None,
            msg_elements=[
                {
                    "content": "测试消息",
                    "message_type": 103,
                    "msg_idx": "REFIDX_quoted_msg",
                }
            ],
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    reply = abm.message[0]
    assert isinstance(reply, Reply)
    assert reply.id == "REFIDX_quoted_msg"
    assert reply.message_str == "测试消息"
    assert reply.chain == [Plain("测试消息")]


@pytest.mark.parametrize(
    "quoted_content",
    [
        "[附件1] 类型:图片 URL:https://multimedia.example.com/chart.png",
        (
            "=== 消息 1 ===\n"
            "[消息类型] 引用消息\n"
            "[附件1] 类型:图片 文件名:chart.png 尺寸:2117x287 大小:57.3KB "
            "URL:https://multimedia.example.com/chart.png\n"
            "\n"
            "=== 消息 2 ===\n"
            "[消息内容] the old message text"
        ),
    ],
)
@pytest.mark.asyncio
async def test_quoted_attachment_like_text_stays_literal(quoted_content: str):
    """Text without structured attachment provenance must not become an image."""
    _, message = _dispatch_group_message(
        _make_group_payload(
            content="answer",
            message_type=103,
            message_reference={"message_id": "quoted-1"},
            msg_elements=[{"content": quoted_content, "attachments": []}],
        )
    )

    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message,
        MessageType.GROUP_MESSAGE,
    )

    reply = abm.message[0]
    assert isinstance(reply, Reply)
    assert reply.id == "quoted-1"
    assert reply.message_str == quoted_content
    assert not any(isinstance(component, Image) for component in reply.chain)
    assert (
        "".join(
            component.text for component in reply.chain if isinstance(component, Plain)
        )
        == quoted_content
    )


@pytest.mark.parametrize("platform", ["qq_official", "qq_official_webhook"])
@pytest.mark.asyncio
async def test_group_message_without_tag_keeps_plain_text(platform):
    _, message = _dispatch_group_message(
        _make_group_payload(content="plain group text", mentions=[])
    )
    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message, MessageType.GROUP_MESSAGE
    )

    assert len(abm.message) == 1
    assert isinstance(abm.message[0], Plain)
    assert abm.message[0].text == "plain group text"
    event = QQOfficialMessageEvent(
        abm.message_str,
        abm,
        SimpleNamespace(name=platform, id=platform),
        "group-1",
        None,
    )
    assert follow_up_text(event) == ("plain group text", None)


@pytest.mark.asyncio
async def test_guild_channel_does_not_generate_placeholder_mention():
    message = ChannelMessage(
        {
            "op": 0,
            "t": "AT_MESSAGE_CREATE",
            "id": "event-channel",
            "d": {
                "id": "channel-message",
                "channel_id": "channel-1",
                "content": "<@bot-123> channel text",
                "author": {"id": "user-1", "username": "User"},
                "mentions": [{"id": "bot-123", "username": "AstrBot"}],
            },
        }
    )
    abm = await QQOfficialPlatformAdapter._parse_from_qqofficial(
        message, MessageType.GROUP_MESSAGE
    )
    assert abm.message == [At(qq="bot-123", name="AstrBot"), Plain(" channel text")]
    event = QQOfficialMessageEvent(
        abm.message_str,
        abm,
        SimpleNamespace(name="qq_official", id="qq"),
        "channel-1",
        None,
    )
    text, reminder = follow_up_text(event)
    assert text == "@AstrBot channel text"
    assert reminder and "bot-123" in reminder


@pytest.mark.asyncio
async def test_qqofficial_none_raw_message_raises_and_suppresses_after_send_hook(
    monkeypatch,
):
    """#11725: unroutable raw_message=None must fail loudly and skip OnAfterMessageSent."""
    abm = AstrBotMessage()
    abm.type = MessageType.FRIEND_MESSAGE
    abm.self_id, abm.session_id, abm.message_id = "bot", "u1", "m1"
    abm.sender = MessageMember("u1", "User")
    abm.message, abm.message_str, abm.raw_message = [Plain("hi")], "hi", None
    event = QQOfficialMessageEvent(
        "hi", abm, SimpleNamespace(name="qq_official", id="qq"), "u1", MagicMock()
    )
    event.trace = MagicMock()

    with pytest.raises(ValueError):
        await event.send(MessageChain([Plain("reply")]))
    assert event.send_buffer is None and event._has_send_oper is False

    stage = RespondStage()
    stage.config, stage.platform_settings = {"provider_settings": {}}, {}
    stage.enable_seg, stage.only_llm_result = False, False
    hook = AsyncMock(return_value=False)
    monkeypatch.setattr("astrbot.core.pipeline.respond.stage.call_event_hook", hook)

    event.set_result(MessageEventResult(chain=[Plain("reply")]))
    send_spy = AsyncMock(wraps=event.send)
    event.send = send_spy
    await stage.process(event)
    assert send_spy.await_count == 1
    hook.assert_not_awaited()
    assert event.get_result() is None

    async def stream():
        yield MessageChain([Plain("chunk")])

    event.set_result(
        MessageEventResult()
        .set_result_content_type(ResultContentType.STREAMING_RESULT)
        .set_async_stream(stream())
    )
    with pytest.raises(ValueError):
        await stage.process(event)
    assert event.send_buffer is None
    event.trace.record.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("webhook", [False, True])
async def test_session_send_preserves_virtual_dm_and_inbound_context(webhook):
    adapter_type = (
        QQOfficialWebhookPlatformAdapter if webhook else QQOfficialPlatformAdapter
    )
    adapter = adapter_type(
        {
            "id": "qq-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": True,
        },
        {},
        asyncio.Queue(),
    )
    client = adapter.client
    client.messages.send_dm = AsyncMock(return_value={"id": "outgoing"})
    client.messages.send_c2c = AsyncMock(return_value={"id": "sent"})
    adapter.commit_event = MagicMock()
    try:
        await deliver(
            client,
            {
                "op": 0,
                "t": "DIRECT_MESSAGE_CREATE",
                "d": {
                    "id": "dm-input",
                    "guild_id": "virtual-dm-guild",
                    "channel_id": "dm-channel",
                    "author": {"id": "user-1", "username": "User"},
                    "content": "ping",
                },
            },
            webhook=webhook,
        )
        session = MessageSession(
            adapter.meta().name, MessageType.FRIEND_MESSAGE, "user-1"
        )
        for text in ("one", "two"):
            await adapter.send_by_session(session, MessageChain(chain=[Plain(text)]))
        assert client.messages.send_dm.await_count == 2
        for call in client.messages.send_dm.await_args_list:
            assert call.kwargs["guild_id"] == "virtual-dm-guild"
            assert call.kwargs["msg_id"] == "dm-input"
            assert "msg_seq" not in call.kwargs
            assert "msg_type" not in call.kwargs
        client.messages.send_c2c.assert_not_awaited()
        await deliver(
            client,
            {
                "op": 0,
                "t": "C2C_MESSAGE_CREATE",
                "d": {
                    "id": "c2c-input",
                    "author": {"user_openid": "user-1"},
                    "content": "ping",
                },
            },
            webhook=webhook,
        )
        await adapter.send_by_session(session, MessageChain(chain=[Plain("third")]))
        client.messages.send_c2c.assert_awaited_once()
        assert client.messages.send_c2c.await_args.args == ("user-1",)
        assert client.messages.send_dm.await_count == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_plugin_client_preserves_chat_targets_and_reply_arguments():
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    received = []

    async def handle(request):
        if request.path == "/app/getAppAccessToken":
            return web.json_response({"access_token": "token", "expires_in": 1800})
        received.append((request.path, await request.json()))
        return web.json_response({"id": str(len(received))})

    app = web.Application()
    app.router.add_post("/{tail:.*}", handle)
    config = {"id": "qq-test", "appid": "123", "secret": "secret"}
    adapter = QQOfficialWebhookPlatformAdapter(config, {}, asyncio.Queue())
    await adapter.client.close()
    async with (
        TestServer(app) as server,
        QQOfficialClient(
            "123", "secret", adapter, base_url=str(server.make_url("/"))
        ) as client,
    ):
        adapter.client = client
        api = adapter.get_client().api
        group = await api.post_group_message("group", 0, "hello", msg_id="incoming")
        dm = await api.post_c2c_message(
            openid="friend", msg_type=7, media={"file_info": "uploaded"}, msg_seq="2"
        )
        assert (group["id"], dm["id"]) == ("1", "2")
    assert received == [
        (
            "/v2/groups/group/messages",
            {"msg_type": 0, "content": "hello", "msg_id": "incoming", "msg_seq": 1},
        ),
        (
            "/v2/users/friend/messages",
            {"msg_type": 7, "media": {"file_info": "uploaded"}, "msg_seq": 2},
        ),
    ]
