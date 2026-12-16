"""Tests for the WeCom AI Bot long-connection client."""

import asyncio
import json
import logging
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from astrbot.api.event import MessageChain
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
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
async def test_proactive_send_waits_for_subscription_and_does_not_retry(monkeypatch):
    client = WecomAIBotLongConnectionClient(
        bot_id="bot-id",
        secret="secret",
        ws_url="wss://example.com",
        heartbeat_interval=30,
        message_handler=AsyncMock(),
    )
    socket = AsyncMock(closed=False)
    session = MagicMock()
    session.__aenter__.return_value = session
    session.ws_connect.return_value.__aenter__.return_value = socket
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_: session)
    monkeypatch.setattr(
        "astrbot.core.platform.sources.wecom_ai_bot.wecomai_long_connection.COMMAND_ACK_TIMEOUT",
        0,
    )

    async def receive(timeout=None):
        if timeout is None:
            assert not await client.send_command("aibot_send_msg", "test-request", {})
            await client.shutdown()
            return SimpleNamespace(type=aiohttp.WSMsgType.CLOSED)
        with pytest.raises(RuntimeError):
            await client.send_command("aibot_send_msg", "too-early", {})
        headers = socket.send_json.await_args.args[0]["headers"]
        return SimpleNamespace(
            type=aiohttp.WSMsgType.TEXT,
            data=json.dumps({"headers": headers, "errcode": 0}),
        )

    socket.receive.side_effect = receive
    await asyncio.wait_for(client.start(), timeout=1)
    proactive_requests = [
        call.args[0]["headers"]["req_id"]
        for call in socket.send_json.await_args_list
        if call.args[0]["cmd"] == "aibot_send_msg"
    ]
    assert proactive_requests == ["test-request"]


@pytest.mark.asyncio
async def test_cron_delivery_respects_selected_conversation(monkeypatch, caplog):
    monkeypatch.setattr("astrbot.core.platform.platform.Metric.upload", AsyncMock())
    monkeypatch.setattr("astrbot.api.logger.propagate", True)
    bot = WecomAIBotAdapter(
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
    send_webhook = bot.webhook_client.send_payload = AsyncMock()
    send_command = bot.long_connection_client.send_command = AsyncMock(
        return_value=True
    )
    cron_event = partial(
        AgentWakeupEvent,
        context=SimpleNamespace(),
        platform_meta=bot.meta(),
        prompt="Send the scheduled report",
        source="cron",
    )
    group = MessageSession(
        "bot", MessageType.GROUP_MESSAGE, "wecom_ai_bot_wecomai_room_2"
    )
    message = MessageChain().message("report")
    with event_context(cron_event(session=group)):
        await bot.send_by_session(group, message)
    send_command.assert_awaited_once()
    body = send_command.await_args.args[2]
    assert (body["chat_type"], body["chatid"]) == (2, "room_2")

    bot.connection_mode = "webhook"
    target = MessageSession(
        "bot", MessageType.FRIEND_MESSAGE, "wecom_ai_bot_wecomai_user"
    )
    with event_context(cron_event(session=target)), pytest.raises(RuntimeError):
        await bot.send_by_session(target, message)
    assert any(
        level == logging.WARNING and "Skipping delivery" in message
        for _, level, message in caplog.record_tuples
    )
    send_webhook.assert_not_awaited()

    delivery = MessageSession("bot", MessageType.OTHER_MESSAGE, "job")
    with event_context(cron_event(session=delivery, source_id="job")):
        with pytest.raises(ValueError):
            await bot.send_by_session(
                MessageSession("bot", MessageType.OTHER_MESSAGE, "another-job"), message
            )
        await bot.send_by_session(delivery, message)

    await bot.send_by_session(target, MessageChain().message("Ordinary report"))
    assert [
        call.args[0]["markdown_v2"]["content"] for call in send_webhook.await_args_list
    ] == ["report", "Ordinary report"]
