"""会话控制"""

import abc
import asyncio
import copy
import functools
import time
from collections.abc import Awaitable, Callable
from typing import Any

import astrbot.core.message.components as Comp
from astrbot.core.platform import AstrMessageEvent

USER_SESSIONS: dict[str, "SessionWaiter"] = {}  # 存储 SessionWaiter 实例
FILTERS: list["SessionFilter"] = []  # 存储 SessionFilter 实例


class SessionController:
    """控制一个 Session 是否已经结束"""

    def __init__(self) -> None:
        self.future = asyncio.Future()
        self.current_event: asyncio.Event | None = None
        """当前正在等待的所用的异步事件"""
        self.ts: float | None = None
        """上次保持(keep)开始时的时间"""
        self.timeout: float | int | None = None
        """上次保持(keep)开始时的超时时间"""

        self.history_chains: list[list[Comp.BaseMessageComponent]] = []

    def stop(self, error: Exception | None = None) -> None:
        """立即结束这个会话"""
        if self.current_event and not self.current_event.is_set():
            self.current_event.set()
        if not self.future.done():
            if error:
                self.future.set_exception(error)
            else:
                self.future.set_result(None)

    def keep(self, timeout: float = 0, reset_timeout=False) -> None:
        """保持这个会话

        Args:
            timeout (float): 必填。会话超时时间。
            当 reset_timeout 设置为 True 时, 代表重置超时时间, timeout 必须 > 0, 如果 <= 0 则立即结束会话。
            当 reset_timeout 设置为 False 时, 代表继续维持原来的超时时间, 新 timeout = 原来剩余的timeout + timeout (可以 < 0)

        """
        if self.future.done():
            return

        new_ts = time.time()

        if reset_timeout:
            if timeout <= 0:
                self.stop()
                return
        else:
            assert self.timeout is not None
            assert self.ts is not None
            left_timeout = self.timeout - (new_ts - self.ts)
            timeout = left_timeout + timeout
            if timeout <= 0:
                self.stop()
                return

        if self.current_event and not self.current_event.is_set():
            self.current_event.set()  # 通知上一个 keep 结束

        new_event = asyncio.Event()
        self.ts = new_ts
        self.current_event = new_event
        self.timeout = timeout

        asyncio.create_task(self._holding(new_event, timeout))  # 开始新的 keep

    async def _holding(self, event: asyncio.Event, timeout: float) -> None:
        """等待事件结束或超时"""
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except TimeoutError:
            if not self.future.done():
                self.future.set_exception(TimeoutError("等待超时"))
        except asyncio.CancelledError:
            pass  # 避免报错
        # finally:

    def get_history_chains(self) -> list[list[Comp.BaseMessageComponent]]:
        """获取历史消息链"""
        return self.history_chains


class SessionFilter:
    """Define which events belong to a waiting session.

    Attributes:
        wake_as_command: Whether matching input inherits command wakeup before
            handler selection. Ordinary waiter callbacks keep this disabled.
    """

    wake_as_command: bool = False

    @abc.abstractmethod
    def filter(self, event: AstrMessageEvent) -> str:
        """根据事件返回一个会话标识符"""


class DefaultSessionFilter(SessionFilter):
    def filter(self, event: AstrMessageEvent) -> str:
        """默认实现，返回统一消息来源字符串作为会话标识符"""
        return event.unified_msg_origin


class SessionWaiter:
    def __init__(
        self,
        session_filter: SessionFilter,
        session_id: str,
        record_history_chains: bool,
    ) -> None:
        self.session_id = session_id
        self.session_filter = session_filter
        self.handler: (
            Callable[[SessionController, AstrMessageEvent], Awaitable[Any]] | None
        ) = None  # 处理函数

        self.session_controller = SessionController()
        self.record_history_chains = record_history_chains
        """是否记录历史消息链"""

        self._lock = asyncio.Lock()
        """需要保证一个 session 同时只有一个 trigger"""

    async def register_wait(
        self,
        handler: Callable[[SessionController, AstrMessageEvent], Awaitable[Any]],
        timeout: int = 30,
    ) -> Any:
        """等待外部输入并处理"""
        self.handler = handler
        USER_SESSIONS[self.session_id] = self

        # 开始一个会话保持事件
        self.session_controller.keep(timeout, reset_timeout=True)

        try:
            return await self.session_controller.future
        finally:
            # Clean up once on success, failure, or cancellation. A shared filter
            # can have another registration that must not be removed twice.
            self._cleanup()

    def _cleanup(self, error: Exception | None = None) -> None:
        """清理会话"""
        if USER_SESSIONS.get(self.session_id) is self:
            USER_SESSIONS.pop(self.session_id)
        # A replacement may reuse this filter while the old wait unwinds.
        if not any(
            waiter.session_filter is self.session_filter
            for waiter in USER_SESSIONS.values()
        ):
            FILTERS[:] = [item for item in FILTERS if item is not self.session_filter]
        self.session_controller.stop(error)

    @classmethod
    async def trigger(
        cls,
        session_id: str,
        event: AstrMessageEvent,
        *,
        dispatched: set["SessionWaiter"] | None = None,
    ) -> bool:
        """Dispatch input and report whether the waiter consumed it.

        Args:
            session_id: Registered session identifier selected by its filter.
            event: Original incoming event, including its media resources.
            dispatched: Optional per-event set of exact waiters whose callbacks
                ran. Populate it only after locked liveness checks, and skip
                callbacks already in the set even when they returned False.

        Returns:
            False if no live handler ran or the handler explicitly returned False
            to continue normal processing. Other returns, including None, preserve
            the established consumption behavior.
        """
        session = USER_SESSIONS.get(session_id)
        if not session or session.session_controller.future.done():
            return False

        async with session._lock:
            if (
                USER_SESSIONS.get(session_id) is not session
                or session.session_controller.future.done()
                or (dispatched is not None and session in dispatched)
            ):
                return False
            if session.record_history_chains:
                session.session_controller.history_chains.append(
                    [copy.deepcopy(comp) for comp in event.get_messages()],
                )
            try:
                # TODO: Track the handler task so a timeout can cancel it.
                assert session.handler is not None
                if dispatched is not None:
                    dispatched.add(session)
                return (
                    await session.handler(session.session_controller, event)
                    is not False
                )
            except Exception as e:
                session.session_controller.stop(e)
                return True


def session_waiter(timeout: int = 30, record_history_chains: bool = False):
    """Register a callback and wait for matching session input.

    Args:
        timeout: Maximum wait duration in seconds.
        record_history_chains: Whether to retain detached incoming message chains.

    Returns:
        A decorator whose callback consumes input by default, including when it
        returns None. Returning False explicitly lets the original event continue
        through the normal pipeline.
    """

    def decorator(
        func: Callable[[SessionController, AstrMessageEvent], Awaitable[Any]],
    ):
        @functools.wraps(func)
        async def wrapper(
            event: AstrMessageEvent,
            session_filter: SessionFilter | None = None,
            *args,
            **kwargs,
        ):
            if not session_filter:
                session_filter = DefaultSessionFilter()
            if not isinstance(session_filter, SessionFilter):
                raise ValueError("session_filter 必须是 SessionFilter")

            session_id = session_filter.filter(event)
            FILTERS.append(session_filter)

            waiter = SessionWaiter(session_filter, session_id, record_history_chains)
            return await waiter.register_wait(func, timeout)

        return wrapper

    return decorator
