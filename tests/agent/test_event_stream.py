import asyncio
from contextlib import aclosing

import pytest

from astrbot.core.agent.event_stream import AgentEventStream


@pytest.mark.asyncio
async def test_close_cancels_emitters_and_isolates_next_step():
    stream = AgentEventStream[str]()
    started = asyncio.Event()

    async def idle():
        started.set()
        await asyncio.Event().wait()
        yield "unreachable"

    async def fresh():
        yield "new"

    async with aclosing(stream.run(idle())) as events:
        first = asyncio.create_task(anext(events))
        await started.wait()
        delivered = asyncio.create_task(stream.emit("first"))
        assert await first == "first"
        queued = asyncio.create_task(stream.emit("queued"))
        blocked = asyncio.create_task(stream.emit("blocked"))
        # Let both emitters reach the full queue before closing.
        await asyncio.sleep(0)

    emitters = {delivered, queued, blocked}
    try:
        assert [item async for item in stream.run(fresh())] == ["new"]
        _, pending = await asyncio.wait(emitters, timeout=1)
        assert not pending
        assert all(task.cancelled() for task in emitters)
    finally:
        for task in emitters:
            task.cancel()
        await asyncio.gather(*emitters, return_exceptions=True)
