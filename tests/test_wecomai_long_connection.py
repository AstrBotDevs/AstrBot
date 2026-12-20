"""Tests for the WeCom AI Bot long-connection client."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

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
async def test_subscribe_rejects_mismatched_request_id() -> None:
    client = WecomAIBotLongConnectionClient(
        bot_id="bot-id",
        secret="secret",
        ws_url="wss://example.com",
        heartbeat_interval=30,
        message_handler=AsyncMock(),
    )
    ws = SimpleNamespace(
        send_json=AsyncMock(),
        receive=AsyncMock(
            return_value=SimpleNamespace(
                type=aiohttp.WSMsgType.TEXT,
                data=json.dumps({"headers": {"req_id": "other-request"}, "errcode": 0}),
            )
        ),
    )

    with pytest.raises(RuntimeError, match="request ID"):
        await client._subscribe(ws)

    ws.send_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_proactive_send_does_not_retry_timed_out_command() -> None:
    client = WecomAIBotLongConnectionClient(
        bot_id="bot-id",
        secret="secret",
        ws_url="wss://example.com",
        heartbeat_interval=30,
        message_handler=AsyncMock(),
    )
    client._send_and_wait_response = AsyncMock(return_value=None)

    assert await client.send_command("aibot_send_msg", "request-1", {}) is False
    client._send_and_wait_response.assert_awaited_once()


@pytest.mark.asyncio
async def test_command_timeout_covers_a_stalled_websocket_write() -> None:
    client = WecomAIBotLongConnectionClient(
        bot_id="bot-id",
        secret="secret",
        ws_url="wss://example.com",
        heartbeat_interval=30,
        message_handler=AsyncMock(),
    )

    async def stalled_send_json(_: dict) -> None:
        await asyncio.Event().wait()

    client._ws = SimpleNamespace(closed=False, send_json=stalled_send_json)

    response = await asyncio.wait_for(
        client._send_and_wait_response(
            "request-1", {"cmd": "aibot_send_msg"}, timeout=0.05
        ),
        timeout=0.5,
    )

    assert response is None
