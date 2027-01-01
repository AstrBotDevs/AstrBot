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


@pytest.mark.asyncio
async def test_run_rejects_overlap_until_source_cleanup_finishes():
    stream = AgentEventStream[str]()
    cleaning = asyncio.Event()
    release = asyncio.Event()

    async def source():
        try:
            yield "first"
        finally:
            cleaning.set()
            await release.wait()
            await stream.emit("stale")

    async def fresh():
        yield "new"

    events = stream.run(source())
    assert await anext(events) == "first"
    closing = asyncio.create_task(events.aclose())
    try:
        await asyncio.wait_for(cleaning.wait(), timeout=2)
        async with aclosing(stream.run(fresh())) as overlap:
            with pytest.raises(RuntimeError, match="already being consumed"):
                await anext(overlap)
    finally:
        release.set()
        await asyncio.wait_for(closing, timeout=2)

    assert [item async for item in stream.run(fresh())] == ["new"]
