"""Bounded message ingress with cancellation-aware shutdown."""

from __future__ import annotations

from asyncio import CancelledError, Event, Future, Queue, QueueFull
from collections.abc import Callable
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .platform.astr_message_event import AstrMessageEvent


class EventQueueUnavailable(Exception):
    """Reject ingress when the bus cannot accept another event."""


class EventQueue(Queue["AstrMessageEvent"]):
    """Bound ingress and wake blocked producers when admission closes."""

    def __init__(self, maxsize: int | None) -> None:
        """Create the ingress queue.

        Args:
            maxsize: Shared waiting capacity, or None for an unbounded queue.
        """
        super().__init__(max(1, maxsize) if maxsize is not None else 0)
        self.stopped_platforms: set[str] = set()
        self._closed = False
        self._changed = Event()
        self._space_available = Event()
        self._waiting_producers = 0
        self._reserved = 0
        self._follow_ups: dict[Future, tuple[str, Callable[[], None]]] = {}

    def full(self) -> bool:
        """Return whether queued events and paused pipelines fill the backlog."""
        return self.maxsize > 0 and self.qsize() + self._reserved >= self.maxsize

    def reserve_waiter(self) -> None:
        """Reserve space without blocking a pipeline that still holds a slot.

        Raises:
            QueueFull: Both kinds of waiting work have exhausted the backlog.
        """
        if self.full():
            raise QueueFull
        self._reserved += 1

    def release_waiter(self) -> None:
        """Return a paused pipeline's reservation on resumption or cancellation."""
        self._reserved -= 1
        self._space_available.set()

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
        self.notify_change()

    def _get(self) -> AstrMessageEvent:
        item = super()._get()
        self._space_available.set()
        return item

    def notify_change(self) -> None:
        """Wake dispatch when an event arrives or a platform releases a slot."""
        self._changed.set()

    async def wait_for_change(self) -> None:
        """Wait after a synchronous scan found no eligible event."""
        self._changed.clear()
        await self._changed.wait()

    def get_nowait_matching(
        self, predicate: Callable[[AstrMessageEvent], bool]
    ) -> AstrMessageEvent | None:
        """Remove the oldest item matching a predicate without disturbing others."""
        index = next(
            (index for index, item in enumerate(self._queue) if predicate(item)),
            None,
        )
        if index is None:
            return None
        self._queue.rotate(-index)
        item = self._get()
        self._queue.rotate(index)
        return item

    def park_follow_up(
        self, platform_id: str, completion: Future, close: Callable[[], None]
    ) -> None:
        """Keep a registered follow-up alive without occupying a pipeline slot."""
        if self._closed:
            raise EventQueueUnavailable("bus_closed")
        if platform_id in self.stopped_platforms:
            raise EventQueueUnavailable("platform_stopped")
        if self.maxsize > 0 and len(self._follow_ups) >= self.maxsize:
            raise EventQueueUnavailable("follow_up_waiter_limit")
        self._follow_ups[completion] = platform_id, close
        completion.add_done_callback(self._finish_follow_up)

    def _finish_follow_up(self, completion: Future) -> None:
        registration = self._follow_ups.pop(completion, None)
        if registration is not None:
            registration[1]()

    def stop_platform(self, platform_id: str) -> None:
        """Close parked follow-ups and wake producers for the stopped platform."""
        self.stopped_platforms.add(platform_id)
        for completion, (owner, _) in tuple(self._follow_ups.items()):
            if owner == platform_id:
                self._finish_follow_up(completion)
        self._space_available.set()

    def close(self) -> None:
        """Reject new ingress and release producers and dispatcher waiters."""
        self._closed = True
        for completion in tuple(self._follow_ups):
            self._finish_follow_up(completion)
        self._space_available.set()
        self.notify_change()
