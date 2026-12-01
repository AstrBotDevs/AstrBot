"""Bounded message ingress with cancellation-aware shutdown."""

from __future__ import annotations

from asyncio import CancelledError, Event, Queue, QueueFull
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .platform.astr_message_event import AstrMessageEvent


class EventQueueUnavailable(Exception):
    """Reject ingress when the bus cannot accept another event."""


class EventQueue(Queue["AstrMessageEvent"]):
    """Bound ingress and wake blocked producers when admission closes."""

    def __init__(self, maxsize: int) -> None:
        super().__init__(max(1, maxsize))
        self.stopped_platforms: set[str] = set()
        self._closed = False
        self._space_available = Event()
        self._waiting_producers = 0

    async def put(self, item: AstrMessageEvent) -> None:
        waiting = False
        try:
            while True:
                try:
                    self.put_nowait(item)
                    return
                except QueueFull:
                    if not waiting:
                        if self._waiting_producers >= self.maxsize:
                            raise EventQueueUnavailable("queue_waiter_limit") from None
                        self._waiting_producers += 1
                        waiting = True
                    self._space_available.clear()
                    await self._space_available.wait()
        except EventQueueUnavailable as exc:
            reason = str(exc)
            status = "discarded" if reason == "queue_waiter_limit" else "cancelled"
            item.discard_before_pipeline(reason, status=status)
            raise
        except CancelledError:
            item.discard_before_pipeline("submission_cancelled", status="cancelled")
            raise
        finally:
            if waiting:
                self._waiting_producers -= 1

    def put_nowait(
        self, item: AstrMessageEvent, *, preserve_timestamp: bool = False
    ) -> None:
        if self._closed:
            raise EventQueueUnavailable("bus_closed")
        if item.get_platform_id() in self.stopped_platforms:
            raise EventQueueUnavailable("platform_stopped")
        super().put_nowait(item)
        if not preserve_timestamp:
            item.queued_at = monotonic()

    def get_nowait(self) -> AstrMessageEvent:
        item = super().get_nowait()
        self._space_available.set()
        return item

    def wake_waiters(self) -> None:
        """Wake blocked producers to recheck platform admission."""
        self._space_available.set()

    def close(self) -> None:
        """Reject new ingress and release producers waiting for capacity."""
        self._closed = True
        self._space_available.set()
