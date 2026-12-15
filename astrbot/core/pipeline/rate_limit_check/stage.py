import asyncio
from collections import defaultdict, deque
from time import monotonic

from astrbot.core import logger
from astrbot.core.config.astrbot_config import RateLimitStrategy
from astrbot.core.event_scheduler import EventScheduler
from astrbot.core.platform.astr_message_event import AstrMessageEvent

from ..context import PipelineContext
from ..stage import Stage, register_stage


@register_stage
class RateLimitStage(Stage):
    """Apply a sliding window without occupying execution slots while stalled."""

    def __init__(self) -> None:
        self.event_timestamps: defaultdict[str, deque[float]] = defaultdict(deque)
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.rate_limit_count: int = 0
        self.rate_limit_time: float = 0.0
        self.scheduler: EventScheduler | None = None

    async def initialize(self, ctx: PipelineContext) -> None:
        """Load rate-limit settings for this pipeline profile."""
        limit = ctx.astrbot_config["platform_settings"]["rate_limit"]
        self.rate_limit_count = limit["count"]
        self.rate_limit_time = limit["time"]
        self.rl_strategy = limit["strategy"]
        self.scheduler = ctx.event_scheduler

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> None:
        """Apply the profile's rate-limit policy to an incoming event.

        Args:
            event: Incoming message with a platform-scoped session identity.
        """
        if self.rate_limit_count <= 0:
            return

        stall = self.rl_strategy == RateLimitStrategy.STALL.value
        if stall and getattr(event, "requires_reliable_admission", False) is True:
            return

        umo = event.unified_msg_origin
        timestamps = self.event_timestamps[umo]
        lock = self.locks[umo]
        scheduler = self.scheduler
        parked = False
        if stall and scheduler is not None:
            self._remove_expired_timestamps(timestamps, monotonic())
            # A resumed task leaves the wait list before releasing the lock.
            # During lock handoff, queued tasks can also outlive the locked state.
            if (
                len(timestamps) >= self.rate_limit_count
                or lock.locked()
                or scheduler.has_waiters(umo)
            ):
                if not scheduler.park(event):
                    logger.info("Rate-limit backlog full for session %s.", umo)
                    return event.stop_event()
                parked = True

        async with lock:
            while True:
                now = monotonic()
                self._remove_expired_timestamps(timestamps, now)
                if len(timestamps) < self.rate_limit_count:
                    if parked and scheduler is not None:
                        await scheduler.resume(event)
                        now = monotonic()
                    timestamps.append(now)
                    return
                if not stall:
                    logger.info("Discarding rate-limited message for session %s.", umo)
                    return event.stop_event()

                stall_duration = timestamps[0] + self.rate_limit_time - now
                logger.info(
                    "Pausing rate-limited session %s for %.2f seconds.",
                    umo,
                    stall_duration,
                )
                await asyncio.sleep(stall_duration)

    def _remove_expired_timestamps(
        self,
        timestamps: deque[float],
        now: float,
    ) -> None:
        """Release quota as soon as each admission reaches its deadline.

        Args:
            timestamps: Session admission times in monotonic seconds.
            now: Current monotonic time in seconds.
        """
        while timestamps and timestamps[0] + self.rate_limit_time <= now:
            timestamps.popleft()
