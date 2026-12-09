"""Keep the originating group when replying to OneBot temporary private chats."""

from unittest.mock import AsyncMock

import pytest
from aiocqhttp import Event

from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.respond.stage import RespondStage  # noqa: F401
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)


@pytest.mark.asyncio
async def test_temporary_private_reply_preserves_source_group_and_bot_id():
    bot = AsyncMock()
    event = Event(
        {
            "self_id": 90001,
            "message_type": "private",
            "sub_type": "group",
            "sender": {"user_id": 10001, "group_id": 20001},
        }
    )

    await AiocqhttpMessageEvent.send_message(
        bot,
        MessageChain([Plain("Reply")]),
        event=event,
        session_id="10001",
    )

    bot.send_private_msg.assert_awaited_once_with(
        user_id=10001,
        group_id=20001,
        self_id=90001,
        message=[{"type": "text", "data": {"text": "Reply"}}],
    )
    bot.send_group_msg.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "is_group"),
    [
        (None, False),
        (
            Event(
                {
                    "self_id": 90001,
                    "message_type": "private",
                    "sub_type": "friend",
                    "sender": {"group_id": 20001},
                }
            ),
            False,
        ),
        (
            Event(
                {
                    "self_id": 90001,
                    "message_type": "private",
                    "sub_type": "group",
                    "sender": {"group_id": True},
                }
            ),
            False,
        ),
        (
            {
                "self_id": 90001,
                "message_type": "private",
                "sub_type": "group",
                "sender": {"group_id": 20001},
            },
            False,
        ),
        (
            Event(
                {
                    "self_id": 90001,
                    "message_type": "group",
                    "sub_type": "normal",
                    "sender": {"group_id": 20001},
                }
            ),
            True,
        ),
    ],
    ids=["proactive", "friend", "invalid-group", "plain-dict", "group-chat"],
)
async def test_source_group_is_used_only_for_incoming_temporary_private_events(
    event, is_group
):
    bot = AsyncMock()

    await AiocqhttpMessageEvent.send_message(
        bot,
        MessageChain([Plain("Reply")]),
        event=event,
        is_group=is_group,
        session_id="10001",
    )

    expected = {"message": [{"type": "text", "data": {"text": "Reply"}}]}
    if isinstance(event, Event):
        expected["self_id"] = 90001
    if is_group:
        bot.send_group_msg.assert_awaited_once_with(group_id=10001, **expected)
        bot.send_private_msg.assert_not_awaited()
    else:
        bot.send_private_msg.assert_awaited_once_with(user_id=10001, **expected)
        bot.send_group_msg.assert_not_awaited()
