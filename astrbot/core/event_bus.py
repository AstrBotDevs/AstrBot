"""事件总线, 用于处理事件的分发和处理
事件总线是一个异步队列, 用于接收各种消息事件, 并将其发送到Scheduler调度器进行处理
其中包含了一个无限循环的调度函数, 用于从事件队列中获取新的事件, 并创建一个新的异步任务来执行管道调度器的处理逻辑

class:
    EventBus: 事件总线, 用于处理事件的分发和处理

工作流程:
1. 维护一个异步队列, 来接受各种消息事件
2. 无限循环的调度函数, 从事件队列中获取新的事件, 打印日志并创建一个新的异步任务来执行管道调度器的处理逻辑
"""

import asyncio
from asyncio import Queue
from collections.abc import Callable

from astrbot.core import logger
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config import AstrBotConfig
from astrbot.core.pipeline.scheduler import PipelineScheduler, send_closing_frame
from astrbot.core.platform.message_type import MessageType

from .platform import AstrMessageEvent
from .platform.agent_wakeup_event import AgentWakeupEvent
from .utils.active_event_registry import active_event_registry
from .utils.session_lock import SessionLockManager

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


def _discard_continuation(event: AstrMessageEvent | None) -> None:
    """Release a queued registration even when the pipeline never started.

    Args:
        event: Discarded event or the event associated with a completed task.
    """
    if isinstance(event, AgentWakeupEvent) and event._continuation_owner is not None:
        active_event_registry.unregister(event)


class EventBus:
    """用于处理事件的分发和处理"""

    def __init__(
        self,
        event_queue: Queue,
        pipeline_scheduler_mapping: dict[str, PipelineScheduler],
        astrbot_config_mgr: AstrBotConfigManager,
    ) -> None:
        self.event_queue = event_queue  # 事件队列
        # abconf uuid -> scheduler
        self.pipeline_scheduler_mapping = pipeline_scheduler_mapping
        self.astrbot_config_mgr = astrbot_config_mgr
        # 持有正在执行的 pipeline 任务的强引用, 防止 task 在 pending 状态被 GC 回收
        self._pending_tasks: dict[asyncio.Task, AstrMessageEvent] = {}
        self.stopped_platforms: set[str] = set()
        self._continuation_lanes = SessionLockManager()
        self._closed = False

    async def dispatch(self) -> None:
        while not self._closed:
            event: AstrMessageEvent = await self.event_queue.get()
            if self._closed or (
                getattr(event, "targetless", False) is not True
                and event.get_platform_id() in self.stopped_platforms
            ):
                _discard_continuation(event)
                event.trace.record("pipeline_end", status="cancelled")
                await send_closing_frame(event, unwinding=True)
                continue
            original_umo = event.unified_msg_origin
            conf_info = self.astrbot_config_mgr.get_conf_info(original_umo)
            conf_id = conf_info["id"]
            scheduler = self.pipeline_scheduler_mapping.get(conf_id)
            if scheduler:
                self._apply_session_isolation(event, scheduler.ctx.astrbot_config)
            if event.unified_msg_origin != original_umo:
                # Isolation changes the routing key. Match the scheduler to the
                # same final UMO used by providers and other configuration readers.
                conf_info = self.astrbot_config_mgr.get_conf_info(
                    event.unified_msg_origin
                )
                conf_id = conf_info["id"]
                scheduler = self.pipeline_scheduler_mapping.get(conf_id)
            conf_name = conf_info.get("name") or conf_id
            event.trace.record("config_routed", config_name=conf_name)
            if not scheduler:
                _discard_continuation(event)
                logger.error(
                    f"PipelineScheduler not found for id: {conf_id}, event ignored."
                )
                event.trace.record(
                    "pipeline_end", status="error", error=_MISSING_SCHEDULER_TRACE_ERROR
                )
                await send_closing_frame(event, unwinding=True)
                continue
            with event.trace.context():
                self._print_event(event, conf_name)
            task = asyncio.create_task(self._execute(scheduler, event))
            self._pending_tasks[task] = event
            task.add_done_callback(self._on_task_done)

    async def _execute(
        self, scheduler: PipelineScheduler, event: AstrMessageEvent
    ) -> None:
        """Run a queued event, preserving managed FIFO before pipeline hooks.

        Args:
            scheduler: Pipeline selected for the event.
            event: Message or programmatic wakeup dequeued by the bus.
        """
        if not isinstance(event, AgentWakeupEvent) or event._continuation_owner is None:
            await scheduler.execute(event)
            return
        owner = event._continuation_owner
        target = event.agent_session
        if target is None:
            raise ValueError("Managed continuation has no conversation target")
        async with self._continuation_lanes.acquire_lock(
            f"{target.runtime}:{target.session_id}"
        ):
            if (
                active_event_registry.get_background_stop_signal(event).is_set()
                or not owner.active
            ):
                event.trace.record("pipeline_end", status="cancelled")
                return
            await scheduler.execute(event)

    async def close(self) -> None:
        """Stop dispatching and let active message pipelines finish cancellation."""
        self._closed = True
        dropped: list[AstrMessageEvent] = []
        while not self.event_queue.empty():
            event = self.event_queue.get_nowait()
            _discard_continuation(event)
            event.trace.record("pipeline_end", status="cancelled")
            dropped.append(event)
        pending = list(self._pending_tasks.items())
        for task, _ in pending:
            task.cancel()
        try:
            await asyncio.gather(*(task for task, _ in pending), return_exceptions=True)
        finally:
            to_close = [*(event for _, event in pending), *dropped]
            if to_close:
                await asyncio.gather(
                    *(send_closing_frame(event, unwinding=True) for event in to_close),
                    return_exceptions=True,
                )

    async def stop_platform(self, platform_id: str) -> None:
        """Block queued messages and drain an adapter's active executions.

        Args:
            platform_id: Exact adapter instance being deleted.
        """
        self.stopped_platforms.add(platform_id)
        retained = []
        dropped: list[AstrMessageEvent] = []
        while not self.event_queue.empty():
            event = self.event_queue.get_nowait()
            if (
                getattr(event, "targetless", False) is not True
                and event.get_platform_id() == platform_id
            ):
                _discard_continuation(event)
                event.trace.record("pipeline_end", status="cancelled")
                dropped.append(event)
            else:
                retained.append(event)
        for event in retained:
            self.event_queue.put_nowait(event)
        pending = [
            (task, event)
            for task, event in self._pending_tasks.items()
            if getattr(event, "targetless", False) is not True
            and event.get_platform_id() == platform_id
        ]
        for task, _ in pending:
            if not task.done():
                task.cancel()
        try:
            await asyncio.gather(*(task for task, _ in pending), return_exceptions=True)
        finally:
            to_close = [*(event for _, event in pending), *dropped]
            if to_close:
                await asyncio.gather(
                    *(send_closing_frame(event, unwinding=True) for event in to_close),
                    return_exceptions=True,
                )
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
        """pipeline 任务结束回调: 移除强引用并暴露未捕获的异常"""
        event = self._pending_tasks.pop(task, None)
        _discard_continuation(event)
        if task.cancelled():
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
