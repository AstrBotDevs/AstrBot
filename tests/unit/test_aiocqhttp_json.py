import json
from unittest.mock import AsyncMock

import pytest

from astrbot.core.message.components import Json, Node, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)


@pytest.mark.asyncio
async def test_json_cards_reach_onebot_as_strings_without_changing_the_component():
    bot = AsyncMock()
    card = {"app": "test", "meta": {"title": '歌曲 "A"', "id": 42}}
    segment = Json(data=card)
    chain = MessageChain([segment, Json(data=json.dumps(card))])

    await AiocqhttpMessageEvent.send_message(
        bot, chain, is_group=True, session_id="123"
    )

    messages = bot.send_group_msg.await_args.kwargs["message"]
    assert all(isinstance(msg["data"]["data"], str) for msg in messages)
    assert [json.loads(msg["data"]["data"]) for msg in messages] == [card, card]
    assert segment.data == card


@pytest.mark.asyncio
async def test_json_card_in_a_forwarded_node_is_encoded_once():
    bot = AsyncMock()
    card = {"app": "test"}
    node = Node(content=[Plain("Listen"), Json(data=card)])

    await AiocqhttpMessageEvent.send_message(
        bot, MessageChain([node]), session_id="123"
    )

    forwarded = bot.call_action.await_args.kwargs["messages"]
    text, message = forwarded[0]["data"]["content"]
    assert text == {"type": "text", "data": {"text": "Listen"}}
    assert isinstance(message["data"]["data"], str)
    assert json.loads(message["data"]["data"]) == card
