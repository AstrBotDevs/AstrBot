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
from collections import deque
from collections.abc import Callable

from astrbot.core import logger
from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config import AstrBotConfig
from astrbot.core.pipeline.scheduler import PipelineScheduler
from astrbot.core.platform.message_type import MessageType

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


DEFAULT_EVENT_QUEUE_CAPACITY = 256
DEFAULT_PIPELINE_CONCURRENCY = 8
CONTROL_QUEUE_RESERVE = 16


class EventQueueClosed(asyncio.QueueEmpty):
    """Raised when a closed event queue has no remaining items."""


class EventQueuePutClosed(asyncio.QueueFull):
    """Raised when admission is attempted after the event queue closes."""


class EventQueue(Queue):
    """Bounded asyncio queue that reserves and prioritizes control events.

    Ordinary events use all but a small reserved portion of the capacity. The
    queue still exposes the usual asyncio.Queue methods so existing adapters
    and plugins can keep using put(), put_nowait(), get(), and get_nowait().
    """

    def __init__(self, maxsize: int = DEFAULT_EVENT_QUEUE_CAPACITY) -> None:
        if maxsize <= 0:
            raise ValueError("EventQueue maxsize must be positive")
        super().__init__(maxsize=maxsize)
        self.control_reserve = min(
            CONTROL_QUEUE_RESERVE, max(1, maxsize // 8), maxsize - 1
        )
        self._ordinary_capacity = maxsize - self.control_reserve
        self._ordinary_count = 0
        self._control_count = 0
        self._ordinary_putters: deque[asyncio.Future[None]] = deque()
        self._control_putters: deque[asyncio.Future[None]] = deque()
        self._ordinary_getters: deque[asyncio.Future[None]] = deque()
        self._control_getters: deque[asyncio.Future[None]] = deque()
        self.closed = False
        self.enqueued_count = 0
        self.rejected_count = 0

    def _is_control_event(self, item: object) -> bool:
        if self.control_reserve == 0:
            return False
        if getattr(item, "event_kind", None) == "agent_wakeup":
            return True
        get_extra = getattr(item, "get_extra", None)
        if callable(get_extra) and get_extra("_event_bus_control") is True:
            return True

        # A session-waiter reply must be admitted even when ordinary messages
        # have consumed their share of the queue.
        try:
            from astrbot.core.utils.session_waiter import USER_SESSIONS
        except ImportError:
            return False
        for waiter in USER_SESSIONS.values():
            if waiter.session_controller.future.done():
                continue
            try:
                matches = waiter.session_filter.filter(item) == waiter.session_id
            except Exception:
                continue
            if matches:
                set_extra = getattr(item, "set_extra", None)
                if callable(set_extra):
                    set_extra("_event_bus_control", True)
                return True
        return False

    def _can_put(self, is_control: bool) -> bool:
        if self.qsize() >= self.maxsize:
            return False
        if is_control:
            return self._control_count < self.control_reserve
        return self._ordinary_count < self._ordinary_capacity

    def full(self) -> bool:
        """Whether the queue has reached its physical capacity."""
        return self.qsize() >= self.maxsize

    def ordinary_full(self) -> bool:
        """Whether ordinary-event admission has reached its capacity."""
        return self.full() or self._ordinary_count >= self._ordinary_capacity

    def put_nowait(self, item) -> None:
        self._put_nowait(item, self._is_control_event(item))

    async def put(self, item) -> None:
        is_control = self._is_control_event(item)
        putters = self._control_putters if is_control else self._ordinary_putters
        while not self._can_put(is_control):
            if self.closed:
                self.rejected_count += 1
                raise EventQueuePutClosed
            putter = self._get_loop().create_future()
            putters.append(putter)
            try:
                await putter
            except BaseException:
                putter.cancel()
                try:
                    putters.remove(putter)
                except ValueError:
                    pass
                if self._can_put(is_control):
                    self._wakeup_putters()
                raise
        self._put_nowait(item, is_control)

    def _put_nowait(self, item: object, is_control: bool) -> None:
        if self.closed:
            self.rejected_count += 1
            raise EventQueuePutClosed
        if not self._can_put(is_control):
            self.rejected_count += 1
            raise asyncio.QueueFull
        self._put(item, is_control)
        self._unfinished_tasks += 1
        self._finished.clear()
        self.enqueued_count += 1
        self._wakeup_getters()
        self._wakeup_putters()

    async def get(self):
        return await self._get_lane(None)

    async def get_control(self):
        """Get the next control event without consuming ordinary capacity."""
        return await self._get_lane(True)

    async def get_ordinary(self):
        """Get the next ordinary event without consuming control capacity."""
        return await self._get_lane(False)

    async def _get_lane(self, is_control: bool | None):
        getters = (
            self._getters
            if is_control is None
            else self._control_getters
            if is_control
            else self._ordinary_getters
        )
        while not self._has_item(is_control):
            if self.closed:
                raise EventQueueClosed
            getter = self._get_loop().create_future()
            getters.append(getter)
            try:
                await getter
            except BaseException:
                getter.cancel()
                try:
                    getters.remove(getter)
                except ValueError:
                    pass
                if self._has_item(is_control):
                    self._wakeup_getters()
                raise
        return self._pop_item(is_control)

    def get_nowait(self):
        return self._pop_item(None)

    def get_control_nowait(self):
        return self._pop_item(True)

    def get_ordinary_nowait(self):
        return self._pop_item(False)

    def _has_item(self, is_control: bool | None) -> bool:
        if is_control is True:
            return self._control_count > 0
        if is_control is False:
            return self._ordinary_count > 0
        return not self.empty()

    def _pop_item(self, is_control: bool | None):
        if not self._has_item(is_control):
            raise asyncio.QueueEmpty
        if is_control is None:
            is_control = self._control_count > 0
        index = 0 if is_control else self._control_count
        stored_control, item = self._queue[index]
        del self._queue[index]
        if stored_control:
            self._control_count -= 1
        else:
            self._ordinary_count -= 1
        self._wakeup_putters()
        self._wakeup_getters()
        return item

    def close(self) -> None:
        """Reject new writes and wake blocked readers and writers."""
        if self.closed:
            return
        self.closed = True
        for waiters in (
            self._getters,
            self._ordinary_getters,
            self._control_getters,
            self._ordinary_putters,
            self._control_putters,
        ):
            while self._wake_one(waiters):
                pass

    def _put(self, item, is_control: bool) -> None:
        if is_control:
            self._queue.insert(self._control_count, (True, item))
            self._control_count += 1
        else:
            self._queue.append((False, item))
            self._ordinary_count += 1

    def _get(self):
        return self._pop_item(None)

    @staticmethod
    def _wake_one(waiters: deque[asyncio.Future[None]]) -> bool:
        while waiters:
            waiter = waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return True
        return False

    def _wakeup_getters(self) -> None:
        if self._control_count:
            self._wake_one(self._control_getters)
        if self._ordinary_count:
            self._wake_one(self._ordinary_getters)
        if not self.empty():
            self._wakeup_next(self._getters)

    def _wakeup_putters(self) -> None:
        if self.qsize() >= self.maxsize:
            return
        control_available = self._control_count < self.control_reserve
        ordinary_available = self._ordinary_count < self._ordinary_capacity
        if control_available and self._wake_one(self._control_putters):
            return
        if ordinary_available:
            self._wake_one(self._ordinary_putters)


class EventBus:
    """用于处理事件的分发和处理"""

    def __init__(
        self,
        event_queue: Queue,
        pipeline_scheduler_mapping: dict[str, PipelineScheduler],
        astrbot_config_mgr: AstrBotConfigManager,
        max_concurrency: int = DEFAULT_PIPELINE_CONCURRENCY,
    ) -> None:
        if max_concurrency < 2:
            raise ValueError("max_concurrency must leave a control pipeline slot")
        self.event_queue = event_queue  # 事件队列
        # abconf uuid -> scheduler
        self.pipeline_scheduler_mapping = pipeline_scheduler_mapping
        self.astrbot_config_mgr = astrbot_config_mgr
        # 持有正在执行的 pipeline 任务的强引用, 防止 task 在 pending 状态被 GC 回收
        self._pending_tasks: dict[asyncio.Task, AstrMessageEvent] = {}
        self.stopped_platforms: set[str] = set()
        self._closed = False
        self._pipeline_semaphore = asyncio.Semaphore(max_concurrency)
        self._normal_pipeline_semaphore = asyncio.Semaphore(max_concurrency - 1)
        self._control_pipeline_semaphore = asyncio.Semaphore(1)
        self._pipeline_tasks: set[asyncio.Task] = set()
        self._pipeline_slots: dict[asyncio.Task, asyncio.Semaphore] = {}
        self._dispatcher_task: asyncio.Task | None = None
        self._dispatch_tasks: set[asyncio.Task] = set()

    async def dispatch(self) -> None:
        self._dispatcher_task = asyncio.current_task()
        if isinstance(self.event_queue, EventQueue):
            lane_tasks = {
                asyncio.create_task(
                    self._dispatch_lane(
                        self.event_queue.get_ordinary, self._normal_pipeline_semaphore
                    ),
                    name="event_bus_ordinary_dispatch",
                ),
                asyncio.create_task(
                    self._dispatch_lane(
                        self.event_queue.get_control, self._control_pipeline_semaphore
                    ),
                    name="event_bus_control_dispatch",
                ),
            }
            self._dispatch_tasks = lane_tasks
            try:
                await asyncio.gather(*lane_tasks)
            finally:
                self._dispatch_tasks.difference_update(lane_tasks)
                self._dispatcher_task = None
            return

        try:
            await self._dispatch_lane(self.event_queue.get, self._pipeline_semaphore)
        finally:
            self._dispatcher_task = None

    async def _dispatch_lane(self, get_event, semaphore: asyncio.Semaphore) -> None:
        while not self._closed:
            await semaphore.acquire()
            if self._closed:
                semaphore.release()
                break
            transfer_slot = False
            try:
                try:
                    event: AstrMessageEvent = await get_event()
                except EventQueueClosed:
                    break
                if self._closed or event.get_platform_id() in self.stopped_platforms:
                    event.trace.record("pipeline_end", status="cancelled")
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
                    logger.error(
                        f"PipelineScheduler not found for id: {conf_id}, event ignored."
                    )
                    event.trace.record(
                        "pipeline_end",
                        status="error",
                        error=_MISSING_SCHEDULER_TRACE_ERROR,
                    )
                    continue
                with event.trace.context():
                    self._print_event(event, conf_name)
                task = asyncio.create_task(scheduler.execute(event))
                self._pending_tasks[task] = event
                self._pipeline_tasks.add(task)
                self._pipeline_slots[task] = semaphore
                task.add_done_callback(self._on_task_done)
                transfer_slot = True
            finally:
                if not transfer_slot:
                    semaphore.release()

    async def close(self) -> None:
        """Stop dispatching and let active pipelines finish cancellation."""
        self._closed = True
        queue_close = getattr(self.event_queue, "close", None)
        if callable(queue_close):
            queue_close()
        dispatcher = self._dispatcher_task
        if (
            not callable(queue_close)
            and dispatcher is not None
            and dispatcher is not asyncio.current_task()
            and not dispatcher.done()
        ):
            dispatcher.cancel()
        while not self.event_queue.empty():
            event = self.event_queue.get_nowait()
            event.trace.record("pipeline_end", status="cancelled")
        tasks = list(self._pending_tasks)
        for task in tasks:
            task.cancel()
        wait_for = [*self._dispatch_tasks, *tasks]
        if (
            dispatcher is not None
            and dispatcher is not asyncio.current_task()
            and not dispatcher.done()
        ):
            wait_for.append(dispatcher)
        if wait_for:
            await asyncio.gather(*wait_for, return_exceptions=True)

    async def stop_platform(self, platform_id: str) -> None:
        """Block queued messages and drain an adapter's active executions.

        Args:
            platform_id: Exact adapter instance being deleted.
        """
        self.stopped_platforms.add(platform_id)
        retained = []
        while not self.event_queue.empty():
            event = self.event_queue.get_nowait()
            if event.get_platform_id() == platform_id:
                event.trace.record("pipeline_end", status="cancelled")
            else:
                retained.append(event)
        for event in retained:
            self.event_queue.put_nowait(event)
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
        """pipeline 任务结束回调: 移除强引用并暴露未捕获的异常"""
        self._pending_tasks.pop(task, None)
        self._pipeline_tasks.discard(task)
        if semaphore := self._pipeline_slots.pop(task, None):
            semaphore.release()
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
