import asyncio

import pytest

from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.webchat import webchat_event
from astrbot.core.platform.sources.webchat.webchat_queue_mgr import WebChatQueueMgr


@pytest.mark.asyncio
async def test_removed_back_queue_unblocks_pending_writer():
    queue_manager = WebChatQueueMgr(back_queue_maxsize=1)
    request_id = "request-1"
    queue = queue_manager.get_or_create_back_queue(request_id, "conversation-1")
    await queue.put({"type": "plain", "data": "first"})

    blocked_writer = asyncio.create_task(
        queue_manager.put_back_queue(
            request_id,
            {"type": "plain", "data": "second"},
        )
    )
    await asyncio.sleep(0)
    assert not blocked_writer.done()

    queue_manager.remove_back_queue(request_id)

    assert await asyncio.wait_for(blocked_writer, timeout=1) is False
    assert not await queue_manager.put_back_queue(
        request_id,
        {"type": "plain", "data": "late"},
    )


@pytest.mark.asyncio
async def test_webchat_ingress_drop_completes_response(monkeypatch):
    manager = WebChatQueueMgr()
    monkeypatch.setattr(webchat_event, "webchat_queue_mgr", manager)
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.sender = MessageMember("sender", "Sender")
    message.message = []
    message.message_id = "request"
    queue = manager.get_or_create_back_queue(message.message_id, "conversation")
    event = webchat_event.WebChatMessageEvent(
        "", message, PlatformMetadata("webchat", "webchat", ""), "conversation"
    )

    event.discard_before_pipeline("queue_full")

    error = await asyncio.wait_for(queue.get(), 1)
    assert error["type"] == "error"
    assert error["data"]["code"] == "queue_full"
    assert (await asyncio.wait_for(queue.get(), 1))["type"] == "end"
