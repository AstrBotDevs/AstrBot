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
async def test_listener_processes_messages_and_cancels_cleanly_on_remove():
    queue_manager = WebChatQueueMgr()
    received: list[tuple] = []

    async def on_item(item: tuple) -> None:
        received.append(item)

    queue_manager.set_listener(on_item)
    queue = queue_manager.get_or_create_queue("conv-1")
    listener_task = queue_manager._listener_tasks["conv-1"]

    await queue.put(("alice", "conv-1", {"message_id": "m1"}))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert received == [("alice", "conv-1", {"message_id": "m1"})]

    queue_manager.remove_queues("conv-1")
    await asyncio.gather(listener_task, return_exceptions=True)
    assert listener_task.done()
    assert not queue_manager.has_queue("conv-1")
    assert "conv-1" not in queue_manager._listener_tasks


@pytest.mark.asyncio
async def test_log_stream_emits_heartbeat_and_unregisters_on_broken_consumer(
    monkeypatch,
):
    from astrbot.core.log import LogBroker
    from astrbot.dashboard.services import log_service as log_service_mod
    from astrbot.dashboard.services.log_service import LogService

    monkeypatch.setattr(log_service_mod, "LOG_SSE_HEARTBEAT_INTERVAL", 0.01)
    broker = LogBroker()
    service = LogService(broker, {})  # type: ignore[arg-type]

    stream = service.stream_log_events(None)
    assert await anext(stream) == ": connected\n\n"
    assert len(broker.subscribers) == 1

    # Idle stream emits an SSE comment heartbeat so half-open sockets fail on write.
    assert await asyncio.wait_for(anext(stream), timeout=1) == ": heartbeat\n\n"
    await stream.aclose()
    assert broker.subscribers == []
