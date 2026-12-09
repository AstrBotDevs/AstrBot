"""Regression: a failed member-info lookup must not drop an inbound At.

The At component is the wake signal for group messages. When the member-info
API fails, or its no-card stranger-info fallback fails, the adapter used to
log and drop the whole segment, so a bare "@bot" never reached the wake check.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiocqhttp import Event
from aiocqhttp.exceptions import ActionFailed

import astrbot.api  # noqa: F401  # Initialize API before platform adapters.
from astrbot.core.message.components import At
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
    AiocqhttpAdapter,
)

BOT_ID = 123
API_FAILED = ActionFailed({"retcode": 100, "msg": "api down"})


def _event() -> Event:
    return Event.from_payload(
        {
            "post_type": "message",
            "message_type": "group",
            "self_id": BOT_ID,
            "user_id": 456,
            "group_id": 789,
            "sender": {"user_id": 456, "nickname": "Tester"},
            "message_id": 1,
            "message": [{"type": "at", "data": {"qq": str(BOT_ID)}}],
        }
    )


def _adapter(call_action: AsyncMock) -> AiocqhttpAdapter:
    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(call_action=call_action)
    return adapter


def _at_components(result) -> list[tuple[str, str]]:
    ats = [part for part in result.message if isinstance(part, At)]
    return [(str(part.qq), part.name) for part in ats]


@pytest.mark.asyncio
async def test_member_info_action_failure_keeps_the_at_component():
    adapter = _adapter(AsyncMock(side_effect=API_FAILED))

    result = await adapter._convert_handle_message_event(_event())

    assert _at_components(result) == [(str(BOT_ID), "")]


@pytest.mark.asyncio
async def test_member_info_unexpected_failure_keeps_the_at_component():
    adapter = _adapter(AsyncMock(side_effect=RuntimeError("api down")))

    result = await adapter._convert_handle_message_event(_event())

    assert _at_components(result) == [(str(BOT_ID), "")]


@pytest.mark.asyncio
async def test_stranger_info_failure_keeps_the_at_component():
    adapter = _adapter(AsyncMock(side_effect=[{"card": ""}, API_FAILED]))

    result = await adapter._convert_handle_message_event(_event())

    assert _at_components(result) == [(str(BOT_ID), "")]
