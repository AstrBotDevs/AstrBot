"""Tests for the WeCom AI Bot long-connection client."""

import asyncio
import json
from unittest.mock import ANY, AsyncMock

import pytest

from astrbot.api.event import MessageChain
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_adapter import WecomAIBotAdapter
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_long_connection import (
    WecomAIBotLongConnectionClient,
)


@pytest.mark.asyncio
async def test_callback_handler_can_receive_command_ack() -> None:
    """A callback response must not block the socket's ACK receive path."""
    handler_started = asyncio.Event()
    handler_finished = asyncio.Event()

    async def message_handler(_: dict) -> None:
        handler_started.set()
        sent = await client.send_command(
            "aibot_respond_msg",
            "response-request",
            {"msgtype": "stream"},
        )
        assert sent is True
        handler_finished.set()

    client = WecomAIBotLongConnectionClient(
        bot_id="bot-id",
        secret="secret",
        ws_url="wss://example.com",
        heartbeat_interval=30,
        message_handler=message_handler,
    )
    client._ws = AsyncMock(closed=False)

    callback = json.dumps(
        {
            "cmd": "aibot_msg_callback",
            "headers": {"req_id": "callback-request"},
            "body": {},
        }
    )
    await asyncio.wait_for(client._handle_text_message(callback), timeout=0.1)
    await asyncio.wait_for(handler_started.wait(), timeout=0.1)

    acknowledgement = json.dumps(
        {"headers": {"req_id": "response-request"}, "errcode": 0}
    )
    await client._handle_text_message(acknowledgement)

    await asyncio.wait_for(handler_finished.wait(), timeout=0.1)
    await asyncio.sleep(0)
    assert not client._message_handler_tasks


@pytest.mark.asyncio
async def test_proactive_send_does_not_repeat_after_ack_timeout(monkeypatch):
    client = WecomAIBotLongConnectionClient(
        bot_id="bot-id",
        secret="secret",
        ws_url="wss://example.com",
        heartbeat_interval=30,
        message_handler=AsyncMock(),
    )
    socket = AsyncMock(closed=False)
    client._ws = socket
    wait_for_response = client._send_and_wait_response

    async def expire_ack(req_id, payload):
        return await wait_for_response(req_id, payload, timeout=0)

    monkeypatch.setattr(client, "_send_and_wait_response", expire_ack)
    assert await client.send_command("aibot_send_msg", "test-request", {}) is False
    socket.send_json.assert_awaited_once()


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setattr("astrbot.core.platform.platform.Metric.upload", AsyncMock())
    adapter = WecomAIBotAdapter(
        {
            "id": "bot",
            "port": 6198,
            "wecom_ai_bot_connection_mode": "long_connection",
            "wecomaibot_ws_bot_id": "bot",
            "wecomaibot_ws_secret": "test",
            "msg_push_webhook_url": "https://example.invalid/send?key=test",
        },
        {},
        asyncio.Queue(),
    )
    adapter.webhook_client.send_payload = AsyncMock()
    adapter.long_connection_client.send_command = AsyncMock(
        spec=adapter.long_connection_client.send_command, return_value=True
    )
    return adapter


@pytest.mark.asyncio
async def test_proactive_send_targets_selected_group(bot):
    session = MessageSession.from_str("bot:GroupMessage:wecom_ai_bot_wecomai_room_2")
    await bot.send_by_session(session, MessageChain().message("hello"))
    bot.long_connection_client.send_command.assert_awaited_once_with(
        "aibot_send_msg",
        ANY,
        {
            "chatid": "room_2",
            "chat_type": 2,
            "msgtype": "markdown",
            "markdown": {"content": "hello"},
        },
    )
    bot.webhook_client.send_payload.assert_not_awaited()


@pytest.mark.asyncio
async def test_proactive_webhook_cannot_redirect_private_message_to_group(bot):
    bot.connection_mode = "webhook"
    session = MessageSession.from_str("bot:FriendMessage:wecom_ai_bot_wecomai_user_1")
    with pytest.raises(RuntimeError, match="requires long connection"):
        await bot.send_by_session(session, MessageChain().message("private"))
    bot.webhook_client.send_payload.assert_not_awaited()
