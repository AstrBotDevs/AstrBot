import asyncio
from collections import defaultdict, deque
from collections.abc import Mapping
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

        # Exempt non-interactive blank OneBot v11 notice events (e.g.
        # input_status, emoji reaction notices, recall notices) from consuming
        # chat rate-limit quota while keeping pokes, media, text, and commands
        # rate-limited normally.
        message_obj = getattr(event, "message_obj", None)
        raw_message = getattr(message_obj, "raw_message", None)
        if (
            isinstance(raw_message, Mapping)
            and raw_message.get("post_type") == "notice"
            and raw_message.get("sub_type") != "poke"
            and not (getattr(event, "message_str", "") or "").strip()
            and not getattr(message_obj, "message", None)
            and not (
                callable(getattr(event, "get_extra", None))
                and event.get_extra("_consumed_wake_prefix")
            )
            and not (
                callable(getattr(event, "is_button_interaction", None))
                and event.is_button_interaction()
            )
            and not (
                callable(getattr(event, "get_ui_interaction", None))
                and event.get_ui_interaction() is not None
            )
        ):
            return

        umo = event.unified_msg_origin

        async with self.locks[umo]:  # 确保同一会话不会并发修改队列
            now = datetime.now()
            # 检查并处理限流，可能需要多次检查直到满足条件
            while True:
                timestamps = self.event_timestamps[umo]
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
