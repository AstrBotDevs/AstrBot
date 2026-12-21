import asyncio

import pytest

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
async def test_removed_back_queue_unblocks_pending_reader():
    queue_manager = WebChatQueueMgr()
    queue = queue_manager.get_or_create_back_queue("request-1", "conversation-1")
    reader = asyncio.create_task(queue_manager.get_back_queue(queue))
    await asyncio.sleep(0)
    assert not reader.done()

    queue_manager.remove_back_queue("request-1")

    assert await asyncio.wait_for(reader, timeout=1) == (False, None)


@pytest.mark.asyncio
async def test_listener_restarts_after_clear_listener():
    queue_manager = WebChatQueueMgr()
    received: list[tuple] = []
    ready = asyncio.Event()

    async def listener(data: tuple) -> None:
        received.append(data)
        ready.set()

    queue = queue_manager.get_or_create_queue("conversation-1")
    queue_manager.set_listener(listener)
    await queue_manager.clear_listener()

    await queue.put(("u1", "conversation-1", {"message_id": "m1"}))
    queue_manager.set_listener(listener)
    await asyncio.wait_for(ready.wait(), timeout=1)
    assert len(received) == 1
    await queue_manager.clear_listener()
