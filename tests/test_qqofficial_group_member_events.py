import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import botpy
import pytest
from botpy import ConnectionSession

from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, Plain
from astrbot.api.platform import (
    AstrBotMessage,
    MessageType,
    PlatformMetadata,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialGroupMemberEvent,
    QQOfficialMessageEvent,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    _GROUP_MEMBER_EVENT_INTENT,
    QQOfficialPlatformAdapter,
    _install_group_member_parsers,
    _parse_group_member_event,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    botClient as QQOfficialBotClient,
)


def _make_connection_session(dispatched: list) -> ConnectionSession:
    return ConnectionSession(
        max_async=1,
        connect=lambda: None,
        dispatch=lambda event, payload: dispatched.append((event, payload)),
        loop=asyncio.get_running_loop(),
        api=None,
    )


def _make_group_member_payload(
    event_type: str,
    *,
    event_id: str = "event-1",
    group_openid: str = "group-1",
    member_openid: str = "member-1",
) -> dict:
    data = {
        "timestamp": 1784276757,
        "group_openid": group_openid,
        "member_openid": member_openid,
        "union_group_openid": "union-group-1",
    }
    if event_type == "group_member_remove":
        data["user_openid"] = "user-1"
    return {
        "op": 0,
        "id": event_id,
        "t": event_type.upper(),
        "s": 1,
        "d": data,
    }


@pytest.mark.parametrize("event_type", ["group_member_add", "group_member_remove"])
@pytest.mark.asyncio
async def test_group_member_parsers_dispatch_typed_events(event_type):
    dispatched = []
    connection = _make_connection_session(dispatched)
    _install_group_member_parsers(connection)
    payload = _make_group_member_payload(event_type)

    connection.parser[event_type](payload)

    assert len(dispatched) == 1
    dispatched_event, event = dispatched[0]
    assert dispatched_event == event_type
    assert isinstance(event, QQOfficialGroupMemberEvent)
    assert event.event_id == "event-1"
    assert event.event_type == event_type
    assert event.group_openid == "group-1"
    assert event.member_openid == "member-1"
    assert event.timestamp == 1784276757
    assert event.union_group_openid == "union-group-1"
    assert event.raw_data == payload["d"]
    if event_type == "group_member_remove":
        assert event.user_openid == "user-1"
    else:
        assert event.user_openid == ""


@pytest.mark.parametrize(
    ("key", "value"), [("group_openid", "  "), ("member_openid", ["id"])]
)
def test_invalid_gateway_openids_do_not_create_sessions(key, value):
    payload = _make_group_member_payload("group_member_add")
    payload["d"][key] = value
    event = _parse_group_member_event("group_member_add", payload)
    assert (
        QQOfficialPlatformAdapter._parse_group_member_event_from_qqofficial(event)
        is None
    )


@pytest.mark.parametrize("timestamp", [None, "invalid", -1, True])
def test_notice_and_message_share_fallback_time(timestamp):
    payload = _make_group_member_payload("group_member_remove")
    payload["d"]["timestamp"] = timestamp
    event = _parse_group_member_event("group_member_remove", payload)
    message = QQOfficialPlatformAdapter._parse_group_member_event_from_qqofficial(event)
    assert message.timestamp == event["time"] == event.timestamp > 1
    assert event.raw_data["timestamp"] == timestamp


@pytest.mark.asyncio
async def test_group_member_parsers_are_scoped_to_ws_connection():
    ws_connection = _make_connection_session([])
    other_connection = _make_connection_session([])

    _install_group_member_parsers(ws_connection)

    assert "group_member_add" in ws_connection.parser
    assert "group_member_remove" in ws_connection.parser
    assert "group_member_add" not in other_connection.parser
    assert "group_member_remove" not in other_connection.parser


@pytest.mark.parametrize("event_type", ["group_member_add", "group_member_remove"])
def test_parse_group_member_event_builds_onebot_compatible_notice(event_type):
    event = QQOfficialGroupMemberEvent(
        event_id="event-1",
        event_type=event_type,
        group_openid="group-1",
        member_openid="member-1",
        timestamp=1784276757,
        user_openid="user-1" if event_type == "group_member_remove" else "",
        union_group_openid="union-group-1",
        raw_data={"group_openid": "group-1"},
    )

    abm = QQOfficialPlatformAdapter._parse_group_member_event_from_qqofficial(event)

    assert isinstance(abm, AstrBotMessage)
    assert abm.type == MessageType.GROUP_MESSAGE
    assert abm.self_id == "qq_official"
    assert abm.session_id == "group-1"
    assert abm.group_id == "group-1"
    assert abm.sender.user_id == "member-1"
    assert abm.message_str == ""
    assert abm.message == []
    assert abm.message_id == "event-1"
    assert abm.timestamp == 1784276757
    assert abm.raw_message is event
    assert abm.raw_message.notice_type == (
        "group_increase" if event_type == "group_member_add" else "group_decrease"
    )
    assert abm.raw_message.group_id == "group-1"
    assert abm.raw_message.user_id == "member-1"
    assert abm.raw_message.event_id == "event-1"
    assert abm.raw_message.event_type == event_type
    assert abm.raw_message.union_group_openid == "union-group-1"
    assert abm.raw_message.user_openid == (
        "user-1" if event_type == "group_member_remove" else ""
    )
    assert isinstance(abm.raw_message, Mapping)
    assert abm.raw_message["post_type"] == "notice"
    assert abm.raw_message["notice_type"] == abm.raw_message.notice_type
    assert abm.raw_message["group_id"] == "group-1"
    assert abm.raw_message["user_id"] == "member-1"
    assert abm.raw_message["self_id"] == "qq_official"
    assert abm.raw_message["time"] == 1784276757
    assert abm.raw_message.get("sub_type") == ""
    assert abm.raw_message.get("missing", "fallback") == "fallback"
    assert dict(abm.raw_message)["event_type"] == event_type


@pytest.mark.parametrize(
    ("group_openid", "member_openid"),
    [("", "member-1"), ("group-1", "")],
)
def test_parse_group_member_event_ignores_missing_identifiers(
    group_openid, member_openid
):
    event = QQOfficialGroupMemberEvent(
        event_id="event-1",
        event_type="group_member_add",
        group_openid=group_openid,
        member_openid=member_openid,
        timestamp=1784276757,
    )

    assert (
        QQOfficialPlatformAdapter._parse_group_member_event_from_qqofficial(event)
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["group_member_add", "group_member_remove"])
async def test_ws_bot_client_commits_group_member_event(event_type):
    client = QQOfficialBotClient(intents=botpy.Intents.none(), bot_log=False)
    try:
        platform = SimpleNamespace(
            remember_session_scene=Mock(),
            remember_session_message_id=Mock(),
            create_event=Mock(side_effect=lambda message: message),
            commit_event=Mock(),
        )
        client.set_platform(platform)
        event = QQOfficialGroupMemberEvent(
            event_id="event-1",
            event_type=event_type,
            group_openid="group-1",
            member_openid="member-1",
            timestamp=1784276757,
        )

        if event_type == "group_member_add":
            await client.on_group_member_add(event)
        else:
            await client.on_group_member_remove(event)

        platform.remember_session_scene.assert_called_once_with("group-1", "group")
        platform.remember_session_message_id.assert_not_called()
        committed = platform.commit_event.call_args.args[0]
        assert isinstance(committed, AstrBotMessage)
        assert committed.raw_message.notice_type == (
            "group_increase" if event_type == "group_member_add" else "group_decrease"
        )
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ws_bot_client_discards_replayed_group_member_event():
    client = QQOfficialBotClient(intents=botpy.Intents.none(), bot_log=False)
    try:
        platform = SimpleNamespace(
            remember_session_scene=Mock(),
            create_event=Mock(side_effect=lambda message: message),
            commit_event=Mock(),
        )
        client.set_platform(platform)
        event = QQOfficialGroupMemberEvent(
            event_id="event-1",
            event_type="group_member_add",
            group_openid="group-1",
            member_openid="member-1",
            timestamp=1784276757,
        )

        await client.on_group_member_add(event)
        await client.on_group_member_add(event)

        assert platform.create_event.call_count == 1
        assert platform.commit_event.call_count == 1

        second_event = QQOfficialGroupMemberEvent(
            event_id="event-2",
            event_type="group_member_remove",
            group_openid="group-1",
            member_openid="member-1",
            timestamp=1784276758,
        )
        await client.on_group_member_remove(second_event)
        assert platform.commit_event.call_count == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_group_member_event_sends_proactive_group_message():
    raw_event = QQOfficialGroupMemberEvent(
        event_id="event-1",
        event_type="group_member_add",
        group_openid="group-1",
        member_openid="member-1",
        timestamp=1784276757,
    )
    abm = QQOfficialPlatformAdapter._parse_group_member_event_from_qqofficial(raw_event)
    api = SimpleNamespace(post_group_message=AsyncMock(return_value={"id": "sent-1"}))
    event = QQOfficialMessageEvent(
        message_str="",
        message_obj=abm,
        platform_meta=PlatformMetadata(
            name="qq_official",
            description="test",
            id="qq-official-test",
        ),
        session_id="group-1",
        bot=SimpleNamespace(api=api),
    )

    await event.send(MessageChain([Plain("Welcome")]).use_markdown(False))

    api.post_group_message.assert_awaited_once()
    kwargs = api.post_group_message.await_args.kwargs
    assert kwargs["group_openid"] == "group-1"
    assert kwargs["content"] == "Welcome"
    assert kwargs["msg_type"] == 0
    assert "msg_id" not in kwargs
    assert "msg_seq" in kwargs


@pytest.mark.asyncio
async def test_group_member_event_send_preserves_at_everyone():
    raw_event = QQOfficialGroupMemberEvent(
        event_id="event-1",
        event_type="group_member_add",
        group_openid="group-1",
        member_openid="member-1",
        timestamp=1784276757,
    )
    abm = QQOfficialPlatformAdapter._parse_group_member_event_from_qqofficial(raw_event)
    api = SimpleNamespace(post_group_message=AsyncMock(return_value={"id": "sent-1"}))
    event = QQOfficialMessageEvent(
        message_str="",
        message_obj=abm,
        platform_meta=PlatformMetadata(
            name="qq_official",
            description="test",
            id="qq-official-test",
        ),
        session_id="group-1",
        bot=SimpleNamespace(api=api),
    )

    await event.send(
        MessageChain([At(qq="all"), Plain(" Welcome")]).use_markdown(False)
    )

    kwargs = api.post_group_message.await_args.kwargs
    assert kwargs["content"] == "<qqbot-at-everyone /> Welcome"


@pytest.mark.parametrize(
    ("enabled", "expected"),
    [(True, True), (False, False), (None, False)],
)
@pytest.mark.asyncio
async def test_ws_adapter_intent_gate(enabled, expected):
    config = {
        "id": "qq-official-test",
        "appid": "123",
        "secret": "secret",
        "enable_group_c2c": True,
        "enable_guild_direct_message": False,
    }
    if enabled is not None:
        config["enable_group_member_event"] = enabled

    adapter = QQOfficialPlatformAdapter(config, {}, asyncio.Queue())

    try:
        assert adapter.group_member_event_enabled is expected
        assert bool(adapter.intents.value & _GROUP_MEMBER_EVENT_INTENT) is expected
    finally:
        await adapter.client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_ws_connect_installs_group_member_parsers_when_enabled(
    enabled, monkeypatch
):
    client = QQOfficialBotClient(intents=botpy.Intents.none(), bot_log=False)
    try:
        client.set_platform(SimpleNamespace(group_member_event_enabled=enabled))
        connection = _make_connection_session([])
        client._connection = connection

        class FakeWebSocket:
            def __init__(self, session, connection, client):
                self.session = session
                self.connection = connection
                self.client = client

            async def ws_connect(self):
                return None

        monkeypatch.setattr(
            "astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter."
            "ManagedBotWebSocket",
            FakeWebSocket,
        )

        await client.bot_connect({})

        parser = connection.parser
        assert ("group_member_add" in parser) is enabled
        assert ("group_member_remove" in parser) is enabled
    finally:
        await client.close()
