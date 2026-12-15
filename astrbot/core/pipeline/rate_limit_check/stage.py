import asyncio
from collections import Counter, defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

from astrbot.core import logger
from astrbot.core.config.astrbot_config import RateLimitStrategy
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from ..context import PipelineContext
from ..stage import Stage, register_stage


@register_stage
class RateLimitStage(Stage):
    """检查是否需要限制消息发送的限流器。

    使用 Fixed Window 算法。
    如果触发限流，将 stall 流水线，直到下一个时间窗口来临时自动唤醒。
    """

    def __init__(self) -> None:
        # 存储每个会话的请求时间队列
        self.event_timestamps: defaultdict[str, deque[datetime]] = defaultdict(deque)
        # 为每个会话设置一个锁，避免并发冲突
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._in_flight: Counter[str] = Counter()
        self._next_cleanup: datetime | None = None
        # 限流参数
        self.rate_limit_count: int = 0
        self.rate_limit_time: timedelta = timedelta(0)

    async def initialize(self, ctx: PipelineContext) -> None:
        """初始化限流器，根据配置设置限流参数。"""
        self.rate_limit_count = ctx.astrbot_config["platform_settings"]["rate_limit"][
            "count"
        ]
        self.rate_limit_time = timedelta(
            seconds=ctx.astrbot_config["platform_settings"]["rate_limit"]["time"],
        )
        self.rl_strategy = ctx.astrbot_config["platform_settings"]["rate_limit"][
            "strategy"
        ]  # stall or discard

    @asynccontextmanager
    async def _session_window(self, umo: str) -> AsyncIterator[deque[datetime]]:
        """Retire idle windows and keep one lock per session through handoffs."""
        now = datetime.now()
        if self._next_cleanup is None or now >= self._next_cleanup:
            self._next_cleanup = now + self.rate_limit_time
            cutoff = now - self.rate_limit_time
            expired = [
                key
                for key, timestamps in self.event_timestamps.items()
                if key not in self._in_flight
                and (not timestamps or timestamps[-1] < cutoff)
            ]
            for key in expired:
                del self.event_timestamps[key]
                del self.locks[key]

        # A released lock can still have a waiter that has not resumed yet.
        self._in_flight[umo] += 1
        try:
            async with self.locks[umo]:
                yield self.event_timestamps[umo]
        finally:
            self._in_flight[umo] -= 1
            if not self._in_flight[umo]:
                del self._in_flight[umo]

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> None:
        """检查并处理限流逻辑。如果触发限流，流水线会 stall 并在窗口期后自动恢复。

        Args:
            event (AstrMessageEvent): 当前消息事件。
            ctx (PipelineContext): 流水线上下文。

        Returns:
            MessageEventResult: 继续或停止事件处理的结果。

        """
        if self.rate_limit_count <= 0:
            return

        umo = event.unified_msg_origin

        async with self._session_window(umo) as timestamps:
            now = datetime.now()
            # 检查并处理限流，可能需要多次检查直到满足条件
            while True:
                self._remove_expired_timestamps(timestamps, now)

                if self.rate_limit_count <= 0:
                    break
                if len(timestamps) < self.rate_limit_count:
                    timestamps.append(now)
                    break
                next_window_time = timestamps[0] + self.rate_limit_time
                stall_duration = (next_window_time - now).total_seconds() + 0.3

                match self.rl_strategy:
                    case RateLimitStrategy.STALL.value:
                        logger.info(
                            f"Session {umo} was rate-limited. Processing will "
                            f"pause for {stall_duration:.2f} seconds according to the "
                            "rate-limit policy.",
                        )
                        await asyncio.sleep(stall_duration)
                        now = datetime.now()
                    case RateLimitStrategy.DISCARD.value:
                        logger.info(
                            f"Session {umo} was rate-limited. This request was "
                            "discarded according to the rate-limit policy; the limit "
                            f"resets in {stall_duration:.2f} seconds.",
                        )
                        return event.stop_event()

    def _remove_expired_timestamps(
        self,
        timestamps: deque[datetime],
        now: datetime,
    ) -> None:
        """移除时间窗口外的时间戳。

        Args:
            timestamps (Deque[datetime]): 当前会话的时间戳队列。
            now (datetime): 当前时间，用于计算过期时间。

        """
        expiry_threshold: datetime = now - self.rate_limit_time
        while timestamps and timestamps[0] < expiry_threshold:
            timestamps.popleft()
