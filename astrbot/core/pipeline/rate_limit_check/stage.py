import asyncio
from collections import Counter, defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from time import monotonic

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
        self.event_timestamps: defaultdict[str, deque[float]] = defaultdict(deque)
        # 为每个会话设置一个锁，避免并发冲突
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._in_flight: Counter[str] = Counter()
        self._next_cleanup: float | None = None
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
    async def _session_window(self, umo: str) -> AsyncIterator[deque[float]]:
        """Retire idle windows and keep one lock per session through handoffs."""
        now = monotonic()
        if self._next_cleanup is None or now >= self._next_cleanup:
            window = self.rate_limit_time.total_seconds()
            self._next_cleanup = now + window
            cutoff = now - window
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
            # 检查并处理限流，可能需要多次检查直到满足条件
            while True:
                now = monotonic()
                self._remove_expired_timestamps(timestamps, now)

                if self.rate_limit_count <= 0:
                    break
                if len(timestamps) < self.rate_limit_count:
                    timestamps.append(now)
                    break
                next_window_time = timestamps[0] + self.rate_limit_time.total_seconds()
                stall_duration = next_window_time - now + 0.3

                match self.rl_strategy:
                    case RateLimitStrategy.STALL.value:
                        logger.info(
                            f"Session {umo} was rate-limited. Processing will "
                            f"pause for {stall_duration:.2f} seconds according to the "
                            "rate-limit policy.",
                        )
                        await asyncio.sleep(stall_duration)
                    case RateLimitStrategy.DISCARD.value:
                        logger.info(
                            f"Session {umo} was rate-limited. This request was "
                            "discarded according to the rate-limit policy; the limit "
                            f"resets in {stall_duration:.2f} seconds.",
                        )
                        return event.stop_event()

    def _remove_expired_timestamps(
        self,
        timestamps: deque[float],
        now: float,
    ) -> None:
        """Drop requests older than one window in monotonic seconds."""
        expiry_threshold = now - self.rate_limit_time.total_seconds()
        while timestamps and timestamps[0] < expiry_threshold:
            timestamps.popleft()
