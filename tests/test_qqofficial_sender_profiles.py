import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from botpy import ConnectionSession
from botpy.errors import ForbiddenError
from botpy.gateway import BotWebSocket
from botpy.http import BotHttp

from astrbot.api.platform import AstrBotMessage, MessageType, PlatformMetadata
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import (
    QQOfficialMessageEvent,
    _UserInfoRoute,
)
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
    ManagedBotWebSocket,
    QQOfficialPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_adapter import (
    QQOfficialWebhookPlatformAdapter,
)
from astrbot.core.platform.sources.qqofficial_webhook.qo_webhook_server import (
    _SIGNATURE_HEADER,
    _SIGNATURE_TIMESTAMP_HEADER,
    QQOfficialWebhook,
    _sign_qq_webhook_payload,
)

AVATAR_URL = "https://thirdqq.qlogo.cn/bqqthird?key=avatar-key&s=640"


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["websocket", "webhook"])
@pytest.mark.parametrize(
    ("event_name", "author_fields", "nickname", "group_nickname", "avatar"),
    [
        (
            "C2C_MESSAGE_CREATE",
            {"username": "Personal Name", "avatar": AVATAR_URL},
            "Personal Name",
            None,
            AVATAR_URL,
        ),
        ("C2C_MESSAGE_CREATE", {}, "", None, None),
        (
            "GROUP_MESSAGE_CREATE",
            {
                "username": "Personal Name",
                "member_nickname": "Group Name",
                "avatar": AVATAR_URL,
            },
            "Group Name",
            "Group Name",
            AVATAR_URL,
        ),
        (
            "GROUP_AT_MESSAGE_CREATE",
            {"member_nickname": "Group Name", "avatar": AVATAR_URL},
            "Group Name",
            "Group Name",
            AVATAR_URL,
        ),
        (
            "GROUP_MESSAGE_CREATE",
            {"username": "Legacy Name"},
            "Legacy Name",
            None,
            None,
        ),
        ("GROUP_AT_MESSAGE_CREATE", {}, "", None, None),
        (
            "GROUP_MESSAGE_CREATE",
            {"username": None, "member_nickname": "", "avatar": None},
            "",
            None,
            None,
        ),
    ],
)
async def test_qq_sender_profiles_on_inbound_events(
    transport, event_name, author_fields, nickname, group_nickname, avatar, monkeypatch
):
    is_group = event_name != "C2C_MESSAGE_CREATE"
    sender_id = "member-1" if is_group else "user-1"
    group_id = "group-1" if is_group else ""
    author_id_field = "member_openid" if is_group else "user_openid"
    payload = {
        "op": 0,
        "s": 1,
        "t": event_name,
        "id": "event-1",
        "d": {
            "id": "message-1",
            "content": "hello",
            "author": {author_id_field: sender_id, **author_fields},
        },
    }
    if is_group:
        payload["d"]["group_openid"] = group_id
    body = json.dumps(payload)

    config = {
        "id": "qq-test",
        "appid": "123",
        "secret": "secret",
        "enable_group_c2c": True,
        "enable_guild_direct_message": False,
    }
    queue = asyncio.Queue()
    request = AsyncMock(return_value={"group_name": "QQ Group"})
    if transport == "webhook":
        adapter = QQOfficialWebhookPlatformAdapter(config, {}, queue)
        webhook = QQOfficialWebhook(config, queue, adapter.client)
        adapter.webhook_helper = webhook
        monkeypatch.setattr(webhook.http, "request", request)
        timestamp = "1710000000"
        body_bytes = body.encode()
        callback = SimpleNamespace(
            headers={
                _SIGNATURE_TIMESTAMP_HEADER: timestamp,
                _SIGNATURE_HEADER: _sign_qq_webhook_payload(
                    config["secret"], timestamp, body_bytes
                ),
            },
            get_data=AsyncMock(return_value=body_bytes),
        )
        assert await adapter.webhook_callback(callback) == {"opcode": 12}
    else:
        adapter = QQOfficialPlatformAdapter(config, {}, queue)
        monkeypatch.setattr(adapter.client.http, "request", request)
        connection = ConnectionSession(
            max_async=1,
            connect=adapter.client.bot_connect,
            dispatch=adapter.client.ws_dispatch,
            loop=asyncio.get_running_loop(),
            api=adapter.client.api,
        )
        websocket = ManagedBotWebSocket({}, connection, adapter.client)
        await websocket.on_message(None, body)

    event = await asyncio.wait_for(queue.get(), timeout=2)
    assert event.get_sender_name() == nickname
    assert event.get_sender_group_nickname() == group_nickname
    assert event.get_extra("sender_avatar") == avatar
    assert event.get_sender_id() == sender_id
    assert event.get_group_id() == group_id
    assert event.get_session_id() == (group_id or sender_id)
    if is_group:
        assert event.message_obj.group.group_avatar is None
        request.assert_awaited_once()
        assert request.await_args.args[0].path == "/v2/groups/{group_openid}/info"
    else:
        request.assert_not_awaited()

    request.reset_mock()
    profile = {
        "username": "Profile Name",
        "avatar": AVATAR_URL,
        "allow_proactive_msg": False,
        "union_openid": "union-user-1",
    }
    request.return_value = profile
    assert await event.get_user_info("user-1") == profile
    request.assert_awaited_once()
    route = request.await_args.args[0]
    assert route.method == "GET"
    assert route.url == "https://api.bot.qq.com/v2/users/user-1/info"


@pytest.mark.asyncio
async def test_user_info_lookup_decodes_json_with_charset_through_botpy(monkeypatch):
    profile = {"username": "Profile Name", "allow_proactive_msg": False}

    async def get_profile(_request):
        return web.Response(
            body=json.dumps(profile).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )

    app = web.Application()
    app.router.add_get("/v2/users/user-1/info", get_profile)
    async with TestServer(app) as server, ClientSession() as session:
        monkeypatch.setattr(_UserInfoRoute, "SCHEME", "http")
        monkeypatch.setattr(_UserInfoRoute, "DOMAIN", f"{server.host}:{server.port}")
        http = BotHttp(timeout=3)
        http._session = session
        http._token = SimpleNamespace(
            app_id="123",
            check_token=AsyncMock(),
            get_string=lambda: "QQBot local-test",
        )
        message = AstrBotMessage()
        message.type = MessageType.FRIEND_MESSAGE
        message.raw_message = None
        event = QQOfficialMessageEvent(
            "",
            message,
            PlatformMetadata(name="qq_official", description="test", id="qq-test"),
            "user-1",
            SimpleNamespace(api=SimpleNamespace(_http=http)),
        )

        assert await event.get_user_info("user-1") == profile


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_openid", "response"),
    [
        ("", None),
        ("user-1", ForbiddenError("No friend relationship")),
        ("user-1", asyncio.TimeoutError()),
        ("user-1", "invalid response"),
        ("user-1", "[]"),
        ("user-1", '{"message": "invalid response"}'),
        ("user-1", {}),
        ("user-1", {"message": "invalid response"}),
        ("user-1", None),
    ],
)
async def test_user_info_lookup_returns_none_when_unavailable(user_openid, response):
    request = AsyncMock()
    if isinstance(response, Exception):
        request.side_effect = response
    else:
        request.return_value = response
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.raw_message = None
    event = QQOfficialMessageEvent(
        "",
        message,
        PlatformMetadata(name="qq_official", description="test", id="qq-test"),
        "user-1",
        SimpleNamespace(api=SimpleNamespace(_http=SimpleNamespace(request=request))),
    )

    assert await event.get_user_info(user_openid) is None
    assert request.await_count == int(bool(user_openid))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opcode", "data", "expected_opcode"),
    [(9, False, 2), (9, True, 6), (7, None, 6)],
)
async def test_gateway_control_recovers_through_the_sdk_receive_loop(
    opcode, data, expected_opcode
):
    token = SimpleNamespace(check_token=AsyncMock(), get_string=lambda: "test-token")
    session = {
        "session_id": "expired-session",
        "last_seq": 42,
        "intent": 1,
        "token": token,
        "shards": {"shard_id": 0, "shard_count": 1},
    }
    connection = ConnectionSession(
        max_async=1,
        connect=AsyncMock(),
        dispatch=lambda *args: None,
        loop=asyncio.get_running_loop(),
    )
    client = SimpleNamespace(is_shutting_down=False)
    payloads = []
    delivered = asyncio.Event()
    connection.parser["test_event"] = lambda msg: delivered.set()

    async def gateway(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"op": 10, "d": {"heartbeat_interval": 30000}})
        payloads.append(await ws.receive_json())
        if len(payloads) == 1:
            await ws.send_json({"op": opcode, "d": data})
        else:
            await ws.send_json({"op": 0, "t": "TEST_EVENT", "s": 43, "d": {}})
        # Keep the server open: the adapter must initiate recovery itself.
        async for _ in ws:
            pass
        return ws

    app = web.Application()
    app.router.add_get("/gateway", gateway)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    session["url"] = f"http://127.0.0.1:{runner.addresses[0][1]}/gateway"
    first = ManagedBotWebSocket(session, connection, client)
    second = None
    receive_task = None
    try:
        await asyncio.wait_for(first.ws_connect(), timeout=5)
        assert payloads[0]["op"] == 6
        assert len(connection._session_list) == 1
        recovered = connection._session_list.pop()
        assert recovered is session
        assert session["session_id"] == (
            "" if expected_opcode == 2 else "expired-session"
        )
        assert session["last_seq"] == (0 if expected_opcode == 2 else 42)

        second = ManagedBotWebSocket(recovered, connection, client)
        receive_task = asyncio.create_task(second.ws_connect())
        await asyncio.wait_for(delivered.wait(), timeout=5)
        assert payloads[1]["op"] == expected_opcode
        if expected_opcode == 6:
            assert payloads[1]["d"]["session_id"] == "expired-session"
            assert payloads[1]["d"]["seq"] == 42
        assert session["last_seq"] == 43

        # A late close/error must not enqueue the old socket a second time.
        await first.on_closed(1000, "late close")
        await first.on_error(ConnectionError("late error"))
        assert connection._session_list == []
    finally:
        client.is_shutting_down = True
        await first.close()
        if second is not None:
            await second.close()
        if receive_task is not None:
            receive_task.cancel()
            await asyncio.gather(receive_task, return_exceptions=True)
        await runner.cleanup()
    assert connection._session_list == []


@pytest.mark.asyncio
@pytest.mark.parametrize("close_code", [4006, 4007, 4009, 9001, 9005])
async def test_expired_gateway_close_requeues_a_fresh_session(close_code):
    session = {"session_id": "expired-session", "last_seq": 42}
    connection = SimpleNamespace(parser={}, add=lambda item: queued.append(item))
    queued = []
    socket = ManagedBotWebSocket(
        session, connection, SimpleNamespace(is_shutting_down=False)
    )

    await socket.on_closed(close_code, "session rejected")
    await socket.on_closed(close_code, "duplicate close")
    await socket.on_error(ConnectionError("late error"))

    assert queued == [session]
    assert session["session_id"] == ""
    assert session["last_seq"] == 0


@pytest.mark.asyncio
async def test_shutdown_does_not_queue_gateway_recovery():
    connection = SimpleNamespace(parser={}, add=lambda item: queued.append(item))
    queued = []
    socket = ManagedBotWebSocket(
        {"session_id": "old", "last_seq": 42},
        connection,
        SimpleNamespace(is_shutting_down=True),
    )
    ws = SimpleNamespace(close=AsyncMock(), close_code=1000)

    await socket.on_message(ws, json.dumps({"op": 9, "d": False}))
    await socket.on_closed(1000, "shutdown")
    await socket.on_error(ConnectionError("shutdown"))

    assert queued == []


@pytest.mark.asyncio
@pytest.mark.parametrize("close_code", [1000, 4004])
async def test_normal_close_preserves_resume_and_auth_failure_resets_token(close_code):
    token = SimpleNamespace(access_token="old-token")
    session = {"session_id": "live-session", "last_seq": 42, "token": token}
    queued = []
    connection = SimpleNamespace(parser={}, add=lambda item: queued.append(item))
    socket = ManagedBotWebSocket(
        session, connection, SimpleNamespace(is_shutting_down=False)
    )

    await socket.on_closed(close_code, "remote close")
    await socket.on_error(ConnectionError("late error"))

    assert queued == [session]
    assert session["session_id"] == "live-session"
    assert session["last_seq"] == 42
    assert token.access_token == (None if close_code == 4004 else "old-token")


@pytest.mark.asyncio
@pytest.mark.parametrize("callback", ["on_error", "on_closed"])
async def test_failed_queue_attempt_allows_next_recovery(callback):
    add = Mock(side_effect=[RuntimeError("queue failed"), None])
    connection = SimpleNamespace(parser={}, add=add)
    session = {"session_id": "live", "last_seq": 42}
    socket = ManagedBotWebSocket(
        session, connection, SimpleNamespace(is_shutting_down=False)
    )
    with pytest.raises(RuntimeError, match="queue failed"):
        if callback == "on_error":
            await socket.on_error(ConnectionError("disconnected"))
        else:
            await socket.on_closed(1000, "disconnected")
    assert socket._reconnect_queued is False
    await socket.on_closed(1000, "retry")
    assert add.call_count == 2
    assert socket._reconnect_queued is True


@pytest.mark.asyncio
@pytest.mark.parametrize("callback", ["on_error", "on_closed"])
async def test_cancelled_callback_releases_guard(callback, monkeypatch):
    connection = SimpleNamespace(parser={}, add=Mock())
    socket = ManagedBotWebSocket(
        {}, connection, SimpleNamespace(is_shutting_down=False)
    )
    monkeypatch.setattr(
        BotWebSocket, callback, AsyncMock(side_effect=asyncio.CancelledError())
    )
    with pytest.raises(asyncio.CancelledError):
        if callback == "on_error":
            await socket.on_error(ConnectionError("disconnected"))
        else:
            await socket.on_closed(1000, "disconnected")
    assert socket._reconnect_queued is False


@pytest.mark.asyncio
async def test_transport_error_is_logged_with_original_exception(caplog, monkeypatch):
    astrbot_logger = logging.getLogger("astrbot")
    # AstrBot forwards to loguru with propagation disabled; capture directly.
    monkeypatch.setattr(
        astrbot_logger, "handlers", [*astrbot_logger.handlers, caplog.handler]
    )
    monkeypatch.setattr(astrbot_logger, "propagate", False)
    connection = SimpleNamespace(parser={}, add=Mock())
    socket = ManagedBotWebSocket(
        {}, connection, SimpleNamespace(is_shutting_down=False)
    )
    error = ConnectionError("connection interrupted")
    with caplog.at_level(logging.ERROR, logger="astrbot"):
        await socket.on_error(error)
    records = [record for record in caplog.records if record.name == "astrbot"]
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert records[0].exc_info[1] is error
    assert connection.add.call_count == 1


def test_sdk_close_code_lists_are_per_instance():
    connection = SimpleNamespace(parser={}, add=Mock())
    one = ManagedBotWebSocket({}, connection, SimpleNamespace(is_shutting_down=False))
    two = ManagedBotWebSocket({}, connection, SimpleNamespace(is_shutting_down=False))
    assert one._INVALID_RECONNECT_CODE is not two._INVALID_RECONNECT_CODE
    assert (
        one._INVALID_RECONNECT_CODE
        == two._INVALID_RECONNECT_CODE
        == [9001, 9005, 4006, 4007, 4009]
    )
