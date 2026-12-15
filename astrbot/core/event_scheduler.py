"""Share execution slots between incoming messages and suspended pipelines."""

from __future__ import annotations

import asyncio
from collections import Counter
from math import inf
from typing import TYPE_CHECKING

from .event_queue import EventQueue

if TYPE_CHECKING:
    from .platform import AstrMessageEvent


class EventScheduler:
    """Arbitrate global and per-platform slots on the event bus loop."""

    def __init__(
        self,
        queue: asyncio.Queue,
        max_in_flight: int | None,
        max_in_flight_per_platform: int | None,
    ) -> None:
        """Configure execution limits independently of session rate limits.

        Args:
            queue: Shared ingress queue for new and paused messages.
            max_in_flight: Global execution limit, or None for no limit.
            max_in_flight_per_platform: Per-instance limit, or None for no limit.
        """
        self.queue = queue
        self.limit = max(1, max_in_flight) if max_in_flight is not None else inf
        self.platform_limit = (
            max(1, max_in_flight_per_platform)
            if max_in_flight_per_platform is not None
            else inf
        )
        self.active_count = 0
        self.active_by_platform: Counter[str] = Counter()
        self.capacity_available = asyncio.Event()
        self._parked: dict[asyncio.Task, str] = {}
        self._by_session: Counter[str] = Counter()
        self._ready: dict[asyncio.Task, tuple[str, asyncio.Future[None]]] = {}

    def has_capacity(self, event: AstrMessageEvent) -> bool:
        """Check both limits before dispatching an event.

        Args:
            event: Candidate event from the ingress queue.

        Returns:
            Whether the pipeline can start immediately.
        """
        return (
            self.active_count < self.limit
            and self.active_by_platform[event.get_platform_id()] < self.platform_limit
        )

    def acquire(self, platform_id: str) -> None:
        """Charge both counters immediately after checking capacity.

        Args:
            platform_id: Instance that owns the pipeline.
        """
        self.active_count += 1
        self.active_by_platform[platform_id] += 1

    def has_waiters(self, umo: str) -> bool:
        """Check for earlier arrivals, including during session lock handoff.

        Args:
            umo: Resolved session identity.

        Returns:
            Whether this session has paused work.
        """
        return self._by_session[umo] > 0

    def park(self, event: AstrMessageEvent) -> bool:
        """Exchange an execution slot for a bounded backlog reservation.

        Args:
            event: Rate-limited event owned by the current pipeline task.

        Returns:
            False if the pipeline must stop without releasing its slot early.
        """
        task = asyncio.current_task()
        assert task is not None
        umo = event.unified_msg_origin
        # Leave room for other sessions even if one sender keeps flooding us.
        if self.queue.maxsize > 0 and self._by_session[umo] >= max(
            1, self.queue.maxsize // 2
        ):
            return False
        if isinstance(self.queue, EventQueue):
            try:
                self.queue.reserve_waiter()
            except asyncio.QueueFull:
                return False
        self._parked[task] = umo
        self._by_session[umo] += 1
        self._release(event.get_platform_id())
        return True

    async def resume(self, event: AstrMessageEvent) -> None:
        """Reacquire both slots while the caller still owns its session lock.

        Args:
            event: Paused event whose rate window has opened.
        """
        task = asyncio.current_task()
        assert task is not None
        platform_id = event.get_platform_id()
        if self.has_capacity(event):
            self._unpark(task)
            self.acquire(platform_id)
            return
        ready = asyncio.get_running_loop().create_future()
        self._ready[task] = platform_id, ready
        await ready

    def finish(self, task: asyncio.Task, event: AstrMessageEvent) -> None:
        """Release exactly one reservation, including on task cancellation.

        Args:
            task: Completed pipeline.
            event: Message handled by the task.
        """
        if task in self._parked:
            self._unpark(task)
        else:
            self._release(event.get_platform_id())

    def _unpark(self, task: asyncio.Task) -> None:
        """Drop a backlog reservation before transferring or cancelling a slot.

        Args:
            task: Pipeline leaving the paused state.
        """
        self._ready.pop(task, None)
        umo = self._parked.pop(task)
        self._by_session[umo] -= 1
        if not self._by_session[umo]:
            del self._by_session[umo]
        if isinstance(self.queue, EventQueue):
            self.queue.release_waiter()

    def _release(self, platform_id: str) -> None:
        """Give the oldest eligible resumption first use of a released slot.

        Args:
            platform_id: Instance releasing an active pipeline.
        """
        self.active_count -= 1
        self.active_by_platform[platform_id] -= 1
        if not self.active_by_platform[platform_id]:
            del self.active_by_platform[platform_id]
        for task, (owner, ready) in self._ready.items():
            if ready.done() or self.active_by_platform[owner] >= self.platform_limit:
                continue
            # Transfer before waking the coroutine so cancellation cannot leak a slot.
            self._unpark(task)
            self.acquire(owner)
            ready.set_result(None)
            break
        self.capacity_available.set()
        if isinstance(self.queue, EventQueue):
            self.queue.notify_change()
