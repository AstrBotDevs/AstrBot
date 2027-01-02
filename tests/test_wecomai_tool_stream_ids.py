"""Regression tests for WeCom AI bot intermediate tool message stream ids."""

from unittest.mock import AsyncMock

import pytest

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.platform import AstrBotMessage, MessageMember, MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_event import (
    WecomAIBotMessageEvent,
)
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_queue_mgr import (
    WecomAIQueueMgr,
)


def _message(stream_id: str) -> AstrBotMessage:
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot"
    message.session_id = "session"
    message.message_id = "event-1"
    message.message_str = ""
    message.sender = MessageMember(user_id="user-1", nickname="user-1")
    message.message = []
    message.raw_message = {"stream_id": stream_id}
    return message


@pytest.mark.asyncio
async def test_intermediate_tool_messages_use_distinct_stream_ids() -> None:
    """Intermediate tool messages must not finish the stream used by the answer."""
    queue_mgr = WecomAIQueueMgr()
    stream_id = "stream-main"
    queue_mgr.set_pending_response(
        stream_id,
        {"req_id": "request-1", "connection_mode": "long_connection"},
    )
    sender = AsyncMock(return_value=True)
    event = WecomAIBotMessageEvent(
        message_str="",
        message_obj=_message(stream_id),
        platform_meta=PlatformMetadata(
            name="wecom_ai_bot",
            description="WeCom AI Bot",
            id="wecom-ai-test",
        ),
        session_id="session",
        api_client=None,
        queue_mgr=queue_mgr,
        long_connection_sender=sender,
    )

    await event.send(MessageChain(type="tool_call").message("Calling tool A"))
    await event.send(MessageChain(type="tool_call").message("Calling tool B"))
    await event.send(
        MessageChain(type="tool_direct_result").message("Tool direct output")
    )
    await event.send(MessageChain([Plain("Final answer")]))

    bodies = [call.args[1] for call in sender.await_args_list]
    assert len(bodies) == 4
    assert all(body["stream"]["finish"] is True for body in bodies)

    intermediate_ids = [body["stream"]["id"] for body in bodies[:-1]]
    assert len(set(intermediate_ids)) == len(intermediate_ids)
    assert stream_id not in intermediate_ids
    assert all(sid.startswith(f"{stream_id}_aux") for sid in intermediate_ids)

    assert bodies[-1]["stream"]["id"] == stream_id
    assert bodies[-1]["stream"]["content"] == "Final answer"
