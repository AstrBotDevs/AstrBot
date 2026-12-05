"""Dispatch queued platform and programmatic events to message pipelines."""

import asyncio
from asyncio import Queue
from collections.abc import Callable
from time import monotonic

from astrbot.core import logger
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config import AstrBotConfig
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.platform.message_type import MessageType

from .event_queue import EventQueue
from .platform import AstrMessageEvent
from .utils.active_event_registry import active_event_registry

_MISSING_SCHEDULER_TRACE_ERROR = (
    "Message discarded: no pipeline scheduler for the selected profile."
)

UNIQUE_SESSION_ID_BUILDERS: dict[str, Callable[[AstrMessageEvent], str | None]] = {
    "aiocqhttp": lambda e: f"{e.get_sender_id()}_{e.get_group_id()}",
    "slack": lambda e: f"{e.get_sender_id()}_{e.get_group_id()}",
    "dingtalk": lambda e: e.get_sender_id(),
    "qq_official": lambda e: f"{e.get_sender_id()}_{e.get_group_id()}",
    "qq_official_webhook": lambda e: f"{e.get_sender_id()}_{e.get_group_id()}",
    "lark": lambda e: f"{e.get_sender_id()}%{e.get_group_id()}",
    "misskey": lambda e: f"{e.get_session_id()}_{e.get_sender_id()}",
    "matrix": lambda e: f"{e.get_sender_id()}_{e.get_group_id() or e.get_session_id()}",
}


class EventBus:
    """Dispatch events under global and per-platform pipeline concurrency limits."""

    def __init__(
        self,
        event_queue: Queue,
        pipeline_scheduler_mapping: dict[str, PipelineScheduler],
        astrbot_config_mgr: AstrBotConfigManager,
        *,
        max_in_flight: int = DEFAULT_CONFIG["message_ingress"]["max_in_flight"],
        max_in_flight_per_platform: int = DEFAULT_CONFIG["message_ingress"][
            "max_in_flight_per_platform"
        ],
        queue_ttl: int = DEFAULT_CONFIG["message_ingress"]["queue_ttl"],
    ) -> None:
        self.event_queue = event_queue
        self.pipeline_scheduler_mapping = pipeline_scheduler_mapping
        self.astrbot_config_mgr = astrbot_config_mgr
        self._pending_tasks: dict[asyncio.Task, AstrMessageEvent] = {}
        self._active_by_platform: dict[str, int] = {}
        self.stopped_platforms = (
            event_queue.stopped_platforms
            if isinstance(event_queue, EventQueue)
            else set()
        )
        self._max_in_flight = max(1, max_in_flight)
        self._max_in_flight_per_platform = max(1, max_in_flight_per_platform)
        self._queue_ttl = max(1, queue_ttl)
        self._capacity_available = asyncio.Event()
        self._dispatch_task: asyncio.Task | None = None
        self._closed = False

    async def dispatch(self) -> None:
        """Consume ingress only when a global and platform pipeline slot is available."""
        if self._dispatch_task is not None:
            raise RuntimeError("EventBus already has a dispatcher.")
        self._dispatch_task = asyncio.current_task()
        try:
            while not self._closed:
                while len(self._pending_tasks) >= self._max_in_flight:
                    self._capacity_available.clear()
                    await self._capacity_available.wait()
                event = await self._get_next_eligible_event()
                if event is None:
                    continue
                try:
                    self._dispatch_event(event)
                finally:
                    self.event_queue.task_done()
        except asyncio.CancelledError:
            if not self._closed:
                raise
        finally:
            self._dispatch_task = None

    def _platform_has_capacity(self, event: AstrMessageEvent) -> bool:
        return (
            self._active_by_platform.get(event.get_platform_id(), 0)
            < self._max_in_flight_per_platform
        )

    async def _get_next_eligible_event(self) -> AstrMessageEvent | None:
        """Select the oldest queued event whose platform has a free slot."""
        while not self._closed:
            if isinstance(self.event_queue, EventQueue):
                event = self.event_queue.get_nowait_matching(
                    self._platform_has_capacity
                )
                if event is not None:
                    return event
                await self.event_queue.wait_for_change()
            else:
                if self.event_queue.empty():
                    event = await self.event_queue.get()
                    if self._platform_has_capacity(event):
                        return event
                    self.event_queue.task_done()
                    self.event_queue.put_nowait(event)
                    self._capacity_available.clear()
                    await self._capacity_available.wait()
                    continue
                queued_events = [
                    self.event_queue.get_nowait()
                    for _ in range(self.event_queue.qsize())
                ]
                selected_index = next(
                    (
                        index
                        for index, event in enumerate(queued_events)
                        if self._platform_has_capacity(event)
                    ),
                    None,
                )
                for index, event in enumerate(queued_events):
                    if index == selected_index:
                        continue
                    self.event_queue.task_done()
                    self.event_queue.put_nowait(event)
                if selected_index is not None:
                    return queued_events[selected_index]
                self._capacity_available.clear()
                await self._capacity_available.wait()
        return None

    def _dispatch_event(self, event: AstrMessageEvent) -> None:
        if event.get_platform_id() in self.stopped_platforms:
            event.discard_before_pipeline("platform_stopped", status="cancelled")
            return
        if (
            event.event_kind == "message"
            and not event.requires_reliable_admission
            and monotonic() - event.queued_at >= self._queue_ttl
        ):
            event.discard_before_pipeline("queue_expired")
            return

        original_umo = event.unified_msg_origin
        conf_info = self.astrbot_config_mgr.get_conf_info(original_umo)
        conf_id = conf_info["id"]
        scheduler = self.pipeline_scheduler_mapping.get(conf_id)
        if scheduler:
            self._apply_session_isolation(event, scheduler.ctx.astrbot_config)
            if event.unified_msg_origin != original_umo:
                # Isolation changes the routing key used by downstream stages.
                conf_info = self.astrbot_config_mgr.get_conf_info(
                    event.unified_msg_origin
                )
                conf_id = conf_info["id"]
                scheduler = self.pipeline_scheduler_mapping.get(conf_id)
        conf_name = conf_info.get("name") or conf_id
        event.trace.record("config_routed", config_name=conf_name)
        if not scheduler:
            logger.error(
                f"PipelineScheduler not found for id: {conf_id}, event ignored."
            )
            event.discard_before_pipeline(
                "missing_scheduler",
                status="error",
                error=_MISSING_SCHEDULER_TRACE_ERROR,
            )
            return

        conf_name = conf_info.get("name") or conf_id
        with event.trace.context():
            self._print_event(event, conf_name)
        platform_id = event.get_platform_id()
        active_platform = self._active_by_platform.get(platform_id, 0) + 1
        self._active_by_platform[platform_id] = active_platform
        queued_at = getattr(event, "queued_at", None)
        queue_wait_ms = (
            round(max(0.0, (monotonic() - queued_at) * 1000), 2)
            if isinstance(queued_at, (int, float))
            else 0.0
        )
        event.trace.record(
            "pipeline_start",
            platform_id=platform_id,
            queue_wait_ms=queue_wait_ms,
            queue_depth=self.event_queue.qsize(),
            active_global=len(self._pending_tasks) + 1,
            active_platform=active_platform,
        )
        task = asyncio.create_task(scheduler.execute(event))
        self._pending_tasks[task] = event
        task.add_done_callback(self._on_task_done)

    async def close(self) -> None:
        """Stop dispatching and let active message pipelines finish cancellation."""
        self._closed = True
        if isinstance(self.event_queue, EventQueue):
            self.event_queue.close()
        dispatcher = self._dispatch_task
        if dispatcher is not None:
            dispatcher.cancel()
        while not self.event_queue.empty():
            event = self.event_queue.get_nowait()
            self.event_queue.task_done()
            event.discard_before_pipeline("bus_closed", status="cancelled")
        tasks = list(self._pending_tasks)
        for task in tasks:
            task.cancel()
        if dispatcher is not None:
            tasks.append(dispatcher)
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop_platform(self, platform_id: str) -> None:
        """Block queued messages and drain an adapter's active executions.

        Args:
            platform_id: Exact adapter instance being deleted.
        """
        self.stopped_platforms.add(platform_id)
        if isinstance(self.event_queue, EventQueue):
            self.event_queue.wake_waiters()
        retained = []
        while not self.event_queue.empty():
            event = self.event_queue.get_nowait()
            if event.get_platform_id() == platform_id:
                self.event_queue.task_done()
                event.discard_before_pipeline("platform_stopped", status="cancelled")
            else:
                retained.append(event)
        for event in retained:
            if isinstance(self.event_queue, EventQueue):
                self.event_queue.put_nowait(event, preserve_timestamp=True)
            else:
                self.event_queue.put_nowait(event)
            self.event_queue.task_done()
        tasks = [
            task
            for task, event in self._pending_tasks.items()
            if event.get_platform_id() == platform_id
        ]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await active_event_registry.stop_platform(platform_id)

    def _apply_session_isolation(
        self,
        event: AstrMessageEvent,
        config: AstrBotConfig,
    ) -> None:
        """Finalize the session before pipeline registration and stop lookup.

        Args:
            event: Incoming event whose original UMO was used to select a profile.
            config: Selected profile's configuration controlling session isolation.
        """
        if event.get_extra("_session_resolved") is True:
            return
        event.set_extra("_session_isolated", False)
        platform_settings = config.get("platform_settings", {})
        if platform_settings.get("unique_session", False) and (
            event.message_obj.type == MessageType.GROUP_MESSAGE
        ):
            builder = UNIQUE_SESSION_ID_BUILDERS.get(event.get_platform_name())
            sid = builder(event) if builder else None
            if sid:
                event.session_id = sid
                event.set_extra("_session_isolated", True)

    def _on_task_done(self, task: asyncio.Task) -> None:
        """Release global and per-platform capacity and report failed executions."""
        event = self._pending_tasks.pop(task)
        platform_id = event.get_platform_id()
        active_platform = self._active_by_platform[platform_id] - 1
        if active_platform:
            self._active_by_platform[platform_id] = active_platform
        else:
            del self._active_by_platform[platform_id]
        self._capacity_available.set()
        if isinstance(self.event_queue, EventQueue):
            self.event_queue.notify_change()
        if task.cancelled():
            event.discard_before_pipeline("pipeline_cancelled", status="cancelled")
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Pipeline task failed.", exc_info=exc)

    def _print_event(self, event: AstrMessageEvent, conf_name: str) -> None:
        """用于记录事件信息

        Args:
            event (AstrMessageEvent): 事件对象

        """
        log_extra = {
            "category": "user_chat"
            if event.event_kind == "message"
            else event.event_kind,
            "platform_id": event.get_platform_id(),
            "platform_type": event.get_platform_name(),
        }
        # 如果有发送者名称: [平台名] 发送者名称/发送者ID: 消息概要
        if event.get_sender_name():
            logger.info(
                f"[{conf_name}] [{event.get_platform_id()}({event.get_platform_name()})] {event.get_sender_name()}/{event.get_sender_id()}: {event.get_message_outline()}",
                extra=log_extra,
            )
        # 没有发送者名称: [平台名] 发送者ID: 消息概要
        else:
            logger.info(
                f"[{conf_name}] [{event.get_platform_id()}({event.get_platform_name()})] {event.get_sender_id()}: {event.get_message_outline()}",
                extra=log_extra,
            )
