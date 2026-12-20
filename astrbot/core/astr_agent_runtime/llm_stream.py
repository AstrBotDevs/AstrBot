"""Fan out live model increments without replaying the enclosing turn."""

import asyncio
from collections.abc import AsyncIterator

from astrbot.core.agent.delta_buffer import DeltaBuffer
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.provider.entities import LLMChunk
from astrbot.core.star.star_handler import (
    EventType,
    StarHandlerMetadata,
    star_handlers_registry,
)


class LLMStreamObservers:
    """Give each subscribed plugin one bounded reader per model response."""

    def __init__(self, event: AstrMessageEvent) -> None:
        self._event = event
        self._space = asyncio.Event()
        self._deltas = DeltaBuffer()
        self._handlers = star_handlers_registry.get_handlers_by_event_type(
            EventType.OnLLMChunkEvent, plugins_name=event.plugins_name
        )
        self._readers: dict[asyncio.Task[None], asyncio.Queue[LLMChunk | None]] = {}

    @property
    def active(self) -> bool:
        """Whether this stream has observers."""
        return bool(self._handlers)

    async def _consume(
        self, handler: StarHandlerMetadata, queue: asyncio.Queue[LLMChunk | None]
    ) -> None:
        """Run one hook in its normal plugin scope and release a blocked writer.

        Args:
            handler: Registration selected for this event.
            queue: Ordered increments terminated by None.
        """

        async def chunks() -> AsyncIterator[LLMChunk]:
            while (chunk := await queue.get()) is not None:
                self._space.set()
                yield chunk

        try:
            await call_event_hook(
                self._event, EventType.OnLLMChunkEvent, chunks(), _handlers=(handler,)
            )
        finally:
            # A failed observer may have a full queue blocking the producer.
            self._space.set()

    async def wait_for_capacity(self) -> None:
        """Reserve room for a pending tail and a new first chunk on a part change."""
        while any(
            queue.qsize() > queue.maxsize - 2
            for task, queue in self._readers.items()
            if not task.done()
        ):
            self._space.clear()
            await self._space.wait()

    async def publish(self, text: str, *, reasoning: bool = False) -> None:
        """Coalesce output from third-party runners that bypass AgentTurn.

        Args:
            text: New text from the runner.
            reasoning: Whether the text is reasoning.
        """
        if self.active and text:
            await self.wait_for_capacity()
            self._deltas.push(text, self.notify, reasoning=reasoning)

    def notify(self, text: str, reasoning: bool) -> None:
        """Fan out one already coalesced increment without waiting on plugins.

        Args:
            text: Text just published by the agent.
            reasoning: Whether the text is reasoning.
        """
        if not text or not self.active:
            return
        if not self._readers:
            for handler in self._handlers:
                queue: asyncio.Queue[LLMChunk | None] = asyncio.Queue(maxsize=64)
                task = asyncio.create_task(self._consume(handler, queue))
                self._readers[task] = queue
        chunk = LLMChunk("", text) if reasoning else LLMChunk(text)
        for task, queue in self._readers.items():
            if not task.done():
                queue.put_nowait(chunk)

    async def finish(self, *, cancel: bool = False) -> None:
        """Drain readers before the final response or cancel them on interruption.

        Args:
            cancel: Discard pending increments when the producer stops early.
        """
        self._deltas.finish(cancel=cancel)
        self._handlers.clear()
        if not self._readers:
            return
        try:
            if not cancel:
                await self.wait_for_capacity()
                for task, queue in self._readers.items():
                    if not task.done():
                        queue.put_nowait(None)
                await asyncio.gather(*self._readers, return_exceptions=True)
        finally:
            pending = [task for task in self._readers if not task.done()]
            if pending:
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            self._readers.clear()
