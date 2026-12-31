from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable
from typing import TYPE_CHECKING

from astrbot import logger

if TYPE_CHECKING:
    from astrbot.core.platform import AstrMessageEvent


class ActiveEventRegistry:
    """维护 unified_msg_origin 到活跃事件的映射。

    用于在 reset 等场景下终止该会话正在处理的事件。
    """

    def __init__(self) -> None:
        self._events: dict[str, set[AstrMessageEvent]] = defaultdict(set)
        self._agent_stop_callbacks: dict[AstrMessageEvent, set[Callable[[], None]]] = (
            defaultdict(set)
        )
        self._background_tasks: dict[
            str, dict[asyncio.Task[None], set[AstrMessageEvent]]
        ] = defaultdict(dict)
        self._background_cancel_requested: set[asyncio.Task[None]] = set()
        self._pending_temp_cleanup: set[AstrMessageEvent] = set()
        self._temp_file_holds: dict[AstrMessageEvent, int] = defaultdict(int)

    def register(self, event: AstrMessageEvent) -> None:
        self._pending_temp_cleanup.discard(event)
        self._events[event.unified_msg_origin].add(event)

    def unregister(self, event: AstrMessageEvent) -> None:
        umo = event.unified_msg_origin
        self._agent_stop_callbacks.pop(event, None)
        self._events[umo].discard(event)
        if not self._events[umo]:
            del self._events[umo]

    def register_agent_stop_callback(
        self,
        event: AstrMessageEvent,
        callback: Callable[[], None],
    ) -> None:
        """Register one execution's stop request with its owning event.

        Args:
            event: Event that owns the active Agent execution.
            callback: Callback that requests cancellation of the active execution.
        """
        self._agent_stop_callbacks[event].add(callback)
        if self.get_background_stop_signal(event).is_set():
            callback()

    def unregister_agent_stop_callback(
        self, event: AstrMessageEvent, callback: Callable[[], None]
    ) -> None:
        """Remove the Agent cancellation callback for an event.

        Args:
            event: Event whose active Agent execution has finished.
            callback: Stop request registered for that execution.
        """
        callbacks = self._agent_stop_callbacks.get(event)
        if callbacks is not None:
            callbacks.discard(callback)
            if not callbacks:
                del self._agent_stop_callbacks[event]

    def get_background_stop_signal(self, event: AstrMessageEvent) -> asyncio.Event:
        """Return the shared stop signal for an event's background execution.

        Repeated calls for the same event reuse its signal, including a signal
        propagated by reference into a background wakeup event. New user events
        have independent signals.

        Args:
            event: Event that owns the background execution.

        Returns:
            The in-memory stop signal shared by the event and its wakeup events.
        """
        signal = event.get_extra("_background_stop_signal")
        if signal is None:
            signal = asyncio.Event()
            event.set_extra("_background_stop_signal", signal)
        if event.get_extra("agent_stop_requested"):
            signal.set()
        return signal

    def register_background_task(
        self,
        event: AstrMessageEvent,
        task: asyncio.Task[None],
    ) -> None:
        """Track a background task independently of its foreground execution.

        The registry retains the task and every owner by unified message origin
        until completion. A task shared by several events, such as a subagent
        worker that accepted another turn while busy, keeps all of its owners'
        temporary files alive until each owner releases its share with
        ``release_background_task``. An already stopped owner causes immediate
        cancellation.

        Args:
            event: Event that owns the task and its shared stop signal.
            task: Background execution task to retain and remove on completion.

        Returns:
            None.
        """
        if task.done():
            return
        umo = event.unified_msg_origin
        first_registration = not any(
            task in bucket for bucket in self._background_tasks.values()
        )
        self._background_tasks[umo].setdefault(task, set()).add(event)

        def remove_task(done_task: asyncio.Task[None]) -> None:
            released: set[AstrMessageEvent] = set()
            for bucket_umo, bucket in list(self._background_tasks.items()):
                owners = bucket.pop(done_task, None)
                if owners:
                    released.update(owners)
                if not bucket:
                    self._background_tasks.pop(bucket_umo, None)
            self._background_cancel_requested.discard(done_task)
            for owner in released:
                self._run_deferred_temp_cleanup(owner)

        if first_registration:
            task.add_done_callback(remove_task)
        if self.get_background_stop_signal(event).is_set():
            self.cancel_background_task(task)

    def release_background_task(
        self,
        event: AstrMessageEvent,
        task: asyncio.Task[None],
    ) -> None:
        """Release one event's ownership of a still-running background task.

        The task keeps its entry so the done callback is installed once, but
        this event no longer keeps its temporary files alive through it. When
        the event owns no other background task or temporary-file hold, its
        deferred cleanup runs now instead of waiting for the shared task to
        finish.

        Args:
            event: Owner whose input the task has finished consuming.
            task: Background task the event registered for.

        Returns:
            None.
        """
        bucket = self._background_tasks.get(event.unified_msg_origin)
        owners = bucket.get(task) if bucket is not None else None
        if owners is None or event not in owners:
            return
        owners.discard(event)
        self._run_deferred_temp_cleanup(event)

    def has_background_tasks(self, event: AstrMessageEvent) -> bool:
        """Return whether the event still owns active background tasks."""
        tasks = self._background_tasks.get(event.unified_msg_origin)
        return bool(tasks) and any(event in owners for owners in tasks.values())

    def retain_temp_files(self, event: AstrMessageEvent) -> None:
        """Keep an event's temporary local files alive until released.

        Args:
            event: Event whose temporary local files are referenced by queued work.
        """
        self._temp_file_holds[event] += 1

    def release_temp_files(self, event: AstrMessageEvent) -> None:
        """Release one temporary-file hold and run deferred cleanup if idle.

        Args:
            event: Event previously retained with ``retain_temp_files``.
        """
        remaining = self._temp_file_holds.get(event, 0) - 1
        if remaining > 0:
            self._temp_file_holds[event] = remaining
            return
        self._temp_file_holds.pop(event, None)
        self._run_deferred_temp_cleanup(event)

    def _run_deferred_temp_cleanup(self, event: AstrMessageEvent) -> None:
        """Clean up an event's deferred temporary files once nothing holds them.

        Args:
            event: Event whose background tasks or temporary-file holds may
                have just been released.
        """
        if (
            event in self._pending_temp_cleanup
            and not self.has_background_tasks(event)
            and self._temp_file_holds.get(event, 0) == 0
        ):
            self._pending_temp_cleanup.discard(event)
            event.cleanup_temporary_local_files()

    def cleanup_or_defer_temp_files(self, event: AstrMessageEvent) -> None:
        """Clean up event temp files now, or defer until nothing holds them.

        Args:
            event: Event exiting its outermost ``event_context()``.
        """
        if self.has_background_tasks(event) or self._temp_file_holds.get(event, 0) > 0:
            self._pending_temp_cleanup.add(event)
            return
        self._pending_temp_cleanup.discard(event)
        event.cleanup_temporary_local_files()

    def cancel_background_task(self, task: asyncio.Task) -> None:
        """Cancel a task once, so repeated stops do not interrupt its cleanup.

        Args:
            task: Background task owned by an event in this registry.
        """
        if not task.done() and task not in self._background_cancel_requested:
            self._background_cancel_requested.add(task)
            task.cancel()

    def stop_all(
        self,
        umo: str,
        exclude: AstrMessageEvent | None = None,
    ) -> int:
        """终止指定 UMO 的所有活跃事件及其后台任务。

        Args:
            umo: 统一消息来源标识符。
            exclude: 需要排除的事件（通常是发起 reset 的事件本身）。

        Returns:
            被终止的事件数量。
        """
        return self._request_stop(umo, exclude, stop_event=True)

    async def stop_platform(self, platform_id: str) -> None:
        """Stop and drain background executions owned by an adapter.

        Args:
            platform_id: Exact adapter instance whose data is being removed.
        """
        tasks = []
        registered = {
            event.unified_msg_origin
            for event in self._agent_stop_callbacks
            if getattr(event, "targetless", False) is not True
        }
        for umo in set(self._events) | set(self._background_tasks) | registered:
            if umo.partition(":")[0] != platform_id:
                continue
            owned_events = [
                e
                for e in self._events.get(umo, ())
                if getattr(e, "targetless", False) is not True
            ]
            owned_bg = [
                t
                for t, owners in self._background_tasks.get(umo, {}).items()
                if any(getattr(e, "targetless", False) is not True for e in owners)
            ]
            if owned_events or owned_bg or umo in registered:
                tasks.extend(owned_bg)
                self.stop_all(umo)
        await asyncio.gather(*tasks, return_exceptions=True)

    def request_agent_stop_all(
        self,
        umo: str,
        exclude: AstrMessageEvent | None = None,
    ) -> int:
        """Request each execution's own stop behavior and cancel background work.

        Args:
            umo: Unified message origin of the work to stop.
            exclude: Event that requested the stop and should continue.

        Returns:
            Number of distinct events receiving the stop request.
        """
        return self._request_stop(umo, exclude, stop_event=False)

    def _request_stop(
        self, umo: str, exclude: AstrMessageEvent | None, *, stop_event: bool
    ) -> int:
        """Signal each matching event before requesting execution cleanup.

        Args:
            umo: Unified message origin to stop.
            exclude: Event that should continue.
            stop_event: Whether to also terminate event propagation.

        Returns:
            Number of distinct events receiving the stop request.
        """
        tasks = self._background_tasks.get(umo, {})
        events = set(self._events.get(umo, []))
        events.update(
            event
            for task, owners in tasks.items()
            if not task.done()
            for event in owners
        )
        events.update(
            event
            for event in self._agent_stop_callbacks
            if event.unified_msg_origin == umo
        )
        if exclude is not None:
            events.discard(exclude)
        for event in events:
            if stop_event:
                event.stop_event()
            event.set_extra("agent_stop_requested", True)
            self.get_background_stop_signal(event).set()
            for callback in tuple(self._agent_stop_callbacks.get(event, ())):
                try:
                    callback()
                except Exception:
                    logger.exception("Agent stop callback failed")
        for task, owners in list(tasks.items()):
            if any(owner is not exclude for owner in owners):
                self.cancel_background_task(task)
        return len(events)


active_event_registry = ActiveEventRegistry()
