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
            str, dict[asyncio.Task[None], AstrMessageEvent]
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

        The registry retains the task and its owner by unified message origin
        until completion. An already stopped owner causes immediate cancellation.

        Args:
            event: Event that owns the task and its shared stop signal.
            task: Background execution task to retain and remove on completion.

        Returns:
            None.
        """
        if task.done():
            return
        umo = event.unified_msg_origin
        self._background_tasks[umo][task] = event

        def remove_task(done_task: asyncio.Task[None]) -> None:
            tasks = self._background_tasks.get(umo)
            if tasks is not None:
                tasks.pop(done_task, None)
                if not tasks:
                    del self._background_tasks[umo]
            self._background_cancel_requested.discard(done_task)
            if (
                event in self._pending_temp_cleanup
                and not self.has_background_tasks(event)
                and self._temp_file_holds.get(event, 0) == 0
            ):
                self._pending_temp_cleanup.discard(event)
                event.cleanup_temporary_local_files()

        task.add_done_callback(remove_task)
        if self.get_background_stop_signal(event).is_set():
            self.cancel_background_task(task)

    def has_background_tasks(self, event: AstrMessageEvent) -> bool:
        """Return whether the event still owns active background tasks."""
        tasks = self._background_tasks.get(event.unified_msg_origin)
        return bool(tasks) and any(owner is event for owner in tasks.values())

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
        if event in self._pending_temp_cleanup and not self.has_background_tasks(event):
            self._pending_temp_cleanup.discard(event)
            event.cleanup_temporary_local_files()

    def cleanup_or_defer_temp_files(self, event: AstrMessageEvent) -> None:
        """Clean up event temp files now, or defer until its background tasks finish.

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
                for t, e in self._background_tasks.get(umo, {}).items()
                if getattr(e, "targetless", False) is not True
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
            Number of events newly marked for stop; already stopping events are excluded.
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
            Number of events newly marked for stop; already stopping events are excluded.
        """
        tasks = self._background_tasks.get(umo, {})
        events = set(self._events.get(umo, []))
        events.update(event for task, event in tasks.items() if not task.done())
        events.update(
            event
            for event in self._agent_stop_callbacks
            if event.unified_msg_origin == umo
        )
        if exclude is not None:
            events.discard(exclude)
        count = 0
        for event in events:
            if not event.get_extra("agent_stop_requested") and not event.get_extra(
                "agent_user_aborted"
            ):
                count += 1
            if stop_event:
                event.stop_event()
            event.set_extra("agent_stop_requested", True)
            self.get_background_stop_signal(event).set()
            for callback in tuple(self._agent_stop_callbacks.get(event, ())):
                try:
                    callback()
                except Exception:
                    logger.exception("Agent stop callback failed")
        for task, event in list(tasks.items()):
            if event is not exclude:
                self.cancel_background_task(task)
        return count


active_event_registry = ActiveEventRegistry()
