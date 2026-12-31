import asyncio
import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qqbot import GroupEvent, Intents

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Plain, Reply
from astrbot.api.platform import MessageType
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    QQOfficialPlatformAdapter,
)


def adapter(queue, **options):
    return QQOfficialPlatformAdapter(
        {
            "id": "qq-test",
            "appid": "123",
            "secret": "secret",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
            **options,
        },
        {},
        queue,
    )


def payload(name="GROUP_MEMBER_ADD", **fields):
    return {
        "op": 0,
        "id": "evt",
        "t": name,
        "s": 1,
        "d": {
            "timestamp": 1784276757,
            "group_openid": "group",
            "member_openid": "member",
            **fields,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options", [{}, {"enable_group_c2c": False, "enable_group_member_event": True}]
)
async def test_membership_requires_both_switches(options):
    queue = asyncio.Queue()
    platform = adapter(queue, **options)
    try:
        assert not platform.intents & Intents.GROUP_MEMBER_EVENT
        await platform.client.dispatch(payload())
        assert queue.empty()
    finally:
        await platform.client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "kind"),
    [("GROUP_MEMBER_ADD", "group_increase"), ("GROUP_MEMBER_REMOVE", "group_decrease")],
)
async def test_member_notice_dispatch_and_proactive_send(name, kind, monkeypatch):
    queue = asyncio.Queue()
    platform = adapter(queue, enable_group_member_event=True)
    client = platform.client
    try:
        assert platform.intents & Intents.GROUP_MEMBER_EVENT
        await client.dispatch({"op": 0, "t": "READY", "d": {"user": {"id": "bot-42"}}})
        await client.dispatch({"op": 0, "t": "RESUMED", "d": ""})
        platform.remember_session_message_id("group", "previous")
        data = payload(name, user_openid="user", union_group_openid="union")
        await client.dispatch(data)
        await client.dispatch(data)
        event = queue.get_nowait()
        assert queue.empty()
        assert platform._session_last_message_id["group"] == "previous"
        assert platform._session_scene["group"] == "group"
        msg = event.message_obj
        assert msg.type == MessageType.GROUP_MESSAGE
        assert msg.message == [] and msg.message_str == ""
        raw = msg.raw_message
        assert isinstance(raw.sdk_event, GroupEvent)
        assert raw.post_type == "notice"
        assert raw.notice_type == raw["notice_type"] == kind
        assert raw.group_id == event.get_group_id() == msg.session_id == "group"
        assert raw.user_id == event.get_sender_id() == "member"
        assert raw.time == msg.timestamp == 1784276757
        assert raw.event_type == name.lower()
        assert raw.event_id == msg.message_id == "evt"
        assert raw.operator_id == raw.sub_type == ""
        assert raw["self_id"] == raw.self_id == msg.self_id == "bot-42"
        assert raw.get("user_openid") == "user"
        assert dict(raw)["union_group_openid"] == "union"
        assert raw.raw_data == data["d"]
        send = AsyncMock(return_value={"id": "sent"})
        monkeypatch.setattr(client.messages, "send_group", send)
        await event.send(
            MessageChain([At(qq="all"), Plain(" Welcome")]).use_markdown(False)
        )
        kwargs = send.await_args.kwargs
        assert kwargs["group_openid"] == "group"
        assert kwargs["content"] == "<qqbot-at-everyone /> Welcome"
        assert "msg_id" not in kwargs and "event_id" not in kwargs
        await event.send(MessageChain([Plain("Follow-up")]).use_markdown(False))
        assert [call.kwargs["msg_seq"] for call in send.await_args_list] == [1, 2]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["GROUP_MEMBER_ADD", "GROUP_MEMBER_REMOVE", "GROUP_MESSAGE_CREATE"]
)
async def test_auto_quote_only_references_group_messages(name, monkeypatch):
    queue = asyncio.Queue()
    platform = adapter(queue, enable_group_member_event=True)
    data = payload(name)
    if name == "GROUP_MEMBER_REMOVE":
        del data["id"]  # The generated UUID must not become a quote either.
    elif name == "GROUP_MESSAGE_CREATE":
        data["d"].update(
            id="msg",
            content="hello",
            author={"member_openid": "member"},
            message_scene={"ext": ["msg_idx=REFIDX_1"]},
        )
    config = deepcopy(DEFAULT_CONFIG)
    config["platform_settings"]["reply_with_quote"] = True
    context = SimpleNamespace(
        get_config=lambda **_: config,
        get_using_tts_provider_async=AsyncMock(return_value=None),
    )
    ctx = SimpleNamespace(
        astrbot_config=config, plugin_manager=SimpleNamespace(context=context)
    )
    decorate, respond = ResultDecorateStage(), RespondStage()
    await decorate.initialize(ctx)
    await respond.initialize(ctx)
    async with platform.client as client:
        monkeypatch.setattr(client.groups, "get", AsyncMock(return_value={}))
        send = AsyncMock(return_value={"id": "sent"})
        monkeypatch.setattr(client.messages, "send_group", send)
        await client.dispatch(data)
        event = queue.get_nowait()
        event.set_result(event.plain_result("Welcome"))
        async for _ in decorate.process(event):
            pass
        assert isinstance(event.get_result().chain[0], Reply)
        await respond.process(event)
        send.assert_awaited_once()
        kwargs = send.await_args.kwargs
        if name == "GROUP_MESSAGE_CREATE":
            assert kwargs["message_reference"] == {"message_id": "REFIDX_1"}
        else:
            assert not {"message_reference", "msg_id", "event_id"}.intersection(kwargs)


@pytest.mark.asyncio
async def test_invalid_identifiers_and_missing_event_metadata():
    queue = asyncio.Queue()
    platform = adapter(queue, enable_group_member_event=True)
    try:
        for fields in (
            {"group_openid": " "},
            {"member_openid": 123},
            {"member_openid": []},
        ):
            await platform.client.dispatch(payload(**fields))
        assert queue.empty()
        ids = set()
        for timestamp in (None, "invalid", -1, True):
            data = payload(timestamp=timestamp)
            del data["id"]
            before = int(time.time())
            await platform.client.dispatch(data)
            msg = queue.get_nowait().message_obj
            assert before <= msg.timestamp <= int(time.time())
            assert msg.timestamp == msg.raw_message.time
            assert msg.self_id == msg.raw_message.self_id == "123"
            assert msg.message_id and msg.message_id not in ids
            ids.add(msg.message_id)
    finally:
        await platform.client.close()
