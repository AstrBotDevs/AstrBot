import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta

from astrbot.core import logger
from astrbot.core.config.astrbot_config import RateLimitStrategy
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from ..context import PipelineContext
from ..stage import Stage, register_stage


@register_stage
class RateLimitStage(Stage):
    """Apply a sliding-window limit with bounded stall capacity per session."""

    def __init__(self) -> None:
        # 存储每个会话的请求时间队列
        self.event_timestamps: defaultdict[str, deque[datetime]] = defaultdict(deque)
        # 为每个会话设置一个锁，避免并发冲突
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # 限流参数
        self.rate_limit_count: int = 0
        self.rate_limit_time: timedelta = timedelta(0)
        self.stall_pending_limit = DEFAULT_CONFIG["platform_settings"]["rate_limit"][
            "stall_pending_limit"
        ]
        self._stall_pending: dict[str, int] = {}

    async def initialize(self, ctx: PipelineContext) -> None:
        """Load rate-limit settings for this pipeline profile."""
        limit = ctx.astrbot_config["platform_settings"]["rate_limit"]
        self.rate_limit_count = limit["count"]
        self.rate_limit_time = timedelta(seconds=limit["time"])
        self.rl_strategy = limit["strategy"]
        self.stall_pending_limit = max(
            1, limit.get("stall_pending_limit", self.stall_pending_limit)
        )

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> None | AsyncGenerator[None, None]:
        """Apply the profile's rate-limit policy to an incoming event.

        Args:
            event: Incoming message with a platform-scoped session identity.
        """
        if self.rate_limit_count <= 0:
            return

        umo = event.unified_msg_origin

        stall = self.rl_strategy == RateLimitStrategy.STALL.value
        if stall:
            if getattr(event, "requires_reliable_admission", False) is True:
                return
            pending = self._stall_pending.get(umo, 0)
            if pending >= self.stall_pending_limit:
                logger.info(
                    "Discarding rate-limited session %s: stall capacity reached.", umo
                )
                return event.stop_event()
            # Reserve before the lock so queued callers count toward the same limit.
            self._stall_pending[umo] = pending + 1

        try:
            async with self.locks[umo]:
                timestamps = self.event_timestamps[umo]
                while True:
                    now = datetime.now()
                    self._remove_expired_timestamps(timestamps, now)

                    if len(timestamps) < self.rate_limit_count:
                        timestamps.append(now)
                        return
                    next_window_time = timestamps[0] + self.rate_limit_time
                    stall_duration = (next_window_time - now).total_seconds() + 0.3

                    if not stall:
                        logger.info(
                            "Discarding rate-limited session %s; limit resets in %.2f seconds.",
                            umo,
                            stall_duration,
                        )
                        return event.stop_event()

                    logger.info(
                        "Pausing rate-limited session %s for %.2f seconds.",
                        umo,
                        stall_duration,
                    )
                    await asyncio.sleep(stall_duration)
        finally:
            if stall:
                remaining = self._stall_pending[umo] - 1
                if remaining:
                    self._stall_pending[umo] = remaining
                else:
                    del self._stall_pending[umo]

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
