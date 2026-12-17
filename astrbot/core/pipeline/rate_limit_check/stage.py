import asyncio
import bisect
from collections import Counter, defaultdict, deque
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta
from time import monotonic

from astrbot.core import logger
from astrbot.core.config.astrbot_config import RateLimitStrategy
from astrbot.core.message.components import Poke
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType
from astrbot.core.star.filter.event_message_type import EventMessageTypeFilter
from astrbot.core.star.filter.permission import PermissionTypeFilter
from astrbot.core.star.filter.platform_adapter_type import PlatformAdapterTypeFilter
from astrbot.core.utils import session_waiter

from ..context import PipelineContext
from ..stage import Stage, register_stage

_PASSIVE_HANDLER_FILTERS = (
    EventMessageTypeFilter,
    PlatformAdapterTypeFilter,
    PermissionTypeFilter,
)
_STALL_MARGIN_SECONDS = 0.3


@register_stage
class RateLimitStage(Stage):
    """Per-session sliding-window rate limiter with lock-free stall waits.

    Passive, unaddressed group messages (messages that did not wake the bot or
    trigger any targeted command/regex/custom/interaction handler) bypass rate
    limiting so busy group chatter does not starve bot-directed requests.
    """

    def __init__(self) -> None:
        # Per-session sorted monotonic timestamps of active and reserved execution slots.
        self.event_timestamps: defaultdict[str, deque[float]] = defaultdict(deque)
        # Per-session lock held only for in-memory slot reservation (never across sleeps).
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._in_flight: Counter[str] = Counter()
        self._next_cleanup: float | None = None
        # Rate-limit parameters.
        self.rate_limit_count: int = 0
        self.rate_limit_time: timedelta = timedelta(0)
        self.rl_strategy: str = RateLimitStrategy.STALL.value

    async def initialize(self, ctx: PipelineContext) -> None:
        """Initialize rate-limit parameters from platform settings."""
        self.rate_limit_count = ctx.astrbot_config["platform_settings"]["rate_limit"][
            "count"
        ]
        self.rate_limit_time = timedelta(
            seconds=ctx.astrbot_config["platform_settings"]["rate_limit"]["time"],
        )
        self.rl_strategy = ctx.astrbot_config["platform_settings"]["rate_limit"][
            "strategy"
        ]  # stall or discard

    def _cleanup_idle_sessions(self, now: float) -> None:
        """Retire idle session windows that have no in-flight requests."""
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

    @asynccontextmanager
    async def _session_window(self, umo: str) -> AsyncIterator[deque[float]]:
        """Retire idle windows and keep one lock per session through handoffs."""
        self._cleanup_idle_sessions(monotonic())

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
        """Enforce rate limiting on actionable events without sleeping under lock.

        Args:
            event: Incoming message event after waking and access-control checks.
        """
        if self.rate_limit_count <= 0 or self.rate_limit_time <= timedelta(0):
            return

        if self._is_passive_group_observation(event):
            return

        umo = event.unified_msg_origin
        wait_duration = 0.0
        reserved_slot: float | None = None

        # Keep the session marked in-flight across the lock-free stall sleep so
        # idle-session cleanup never retires its window or lock mid-wait.
        self._in_flight[umo] += 1
        try:
            async with self.locks[umo]:
                now = monotonic()
                self._cleanup_idle_sessions(now)
                timestamps = self.event_timestamps[umo]
                self._remove_expired_timestamps(timestamps, now)

                if self.rate_limit_count <= 0 or self.rate_limit_time <= timedelta(0):
                    return

                if len(timestamps) < self.rate_limit_count:
                    self._insert_sorted_timestamp(timestamps, now)
                    return

                anchor = timestamps[-self.rate_limit_count]
                next_window_time = anchor + self.rate_limit_time.total_seconds()
                stall_duration = (
                    max(0.0, next_window_time - now) + _STALL_MARGIN_SECONDS
                )

                match self.rl_strategy:
                    case RateLimitStrategy.STALL.value:
                        reserved_slot = now + stall_duration
                        self._insert_sorted_timestamp(timestamps, reserved_slot)
                        wait_duration = stall_duration
                        logger.info(
                            f"Session {umo} was rate-limited. Processing will "
                            f"pause for {stall_duration:.2f} seconds according to the "
                            "rate-limit policy.",
                        )
                    case RateLimitStrategy.DISCARD.value:
                        logger.info(
                            f"Session {umo} was rate-limited. This request was "
                            "discarded according to the rate-limit policy; the limit "
                            f"resets in {stall_duration:.2f} seconds.",
                        )
                        event.stop_event()
                        return
                    case _:
                        logger.warning(
                            f"Unknown rate-limit strategy {self.rl_strategy!r} for "
                            f"session {umo}; allowing request through.",
                        )
                        return

            if wait_duration > 0.0 and reserved_slot is not None:
                try:
                    await asyncio.sleep(wait_duration)
                except asyncio.CancelledError:
                    self._cancel_reservation(umo, reserved_slot)
                    raise
        finally:
            self._in_flight[umo] -= 1
            if not self._in_flight[umo]:
                del self._in_flight[umo]

    @staticmethod
    def _is_group_message(event: AstrMessageEvent) -> bool:
        """Return whether the event belongs to a group chat."""
        get_message_type = getattr(event, "get_message_type", None)
        if callable(get_message_type):
            return get_message_type() == MessageType.GROUP_MESSAGE
        message_obj = getattr(event, "message_obj", None)
        return getattr(message_obj, "type", None) == MessageType.GROUP_MESSAGE

    @staticmethod
    def _is_bot_targeted_poke(event: AstrMessageEvent) -> bool:
        """Return whether a group event is a poke directed at the bot itself."""
        get_self_id = getattr(event, "get_self_id", None)
        self_id = str(get_self_id()).strip() if callable(get_self_id) else ""

        get_messages = getattr(event, "get_messages", None)
        messages = get_messages() if callable(get_messages) else None
        if messages:
            for component in messages:
                if isinstance(component, Poke):
                    target = component.target_id()
                    if not self_id or target is None or target == self_id:
                        return True

        message_obj = getattr(event, "message_obj", None)
        raw_message = getattr(message_obj, "raw_message", None)
        if (
            isinstance(raw_message, Mapping)
            and raw_message.get("post_type") == "notice"
            and raw_message.get("sub_type") == "poke"
        ):
            raw_target = raw_message.get("target_id")
            target = str(raw_target).strip() if raw_target is not None else ""
            if not self_id or not target or target == self_id:
                return True
        return False

    @staticmethod
    def _has_targeted_handler(event: AstrMessageEvent) -> bool:
        """Return whether WakingCheckStage activated any targeted (non-observer) handler."""
        get_extra = getattr(event, "get_extra", None)
        if not callable(get_extra):
            return False
        if get_extra("handlers_parsed_params"):
            return True
        activated_handlers = get_extra("activated_handlers")
        if not activated_handlers:
            return False
        for handler in activated_handlers:
            event_filters = getattr(handler, "event_filters", None) or ()
            if any(
                not isinstance(event_filter, _PASSIVE_HANDLER_FILTERS)
                for event_filter in event_filters
            ):
                return True
        return False

    @staticmethod
    def _has_active_session_waiter(event: AstrMessageEvent) -> bool:
        """Return whether an active SessionWaiter is awaiting this event."""
        if not session_waiter.USER_SESSIONS:
            return False
        for session_filter in tuple(session_waiter.FILTERS):
            session = session_waiter.USER_SESSIONS.get(session_filter.filter(event))
            if session and not session.session_controller.future.done():
                return True
        return False

    def _is_passive_group_observation(self, event: AstrMessageEvent) -> bool:
        """Return whether a group event is passive chatter rather than a bot trigger."""
        if not self._is_group_message(event):
            return False

        # Minimal test stubs that omit waking state remain rate-limited by default.
        if getattr(event, "is_at_or_wake_command", None) is not False:
            return False

        get_extra = getattr(event, "get_extra", None)
        if callable(get_extra) and get_extra("_consumed_wake_prefix"):
            return False

        if (
            callable(getattr(event, "is_button_interaction", None))
            and event.is_button_interaction()
        ):
            return False

        if (
            callable(getattr(event, "get_ui_interaction", None))
            and event.get_ui_interaction() is not None
        ):
            return False

        if self._is_bot_targeted_poke(event):
            return False

        if self._has_targeted_handler(event):
            return False

        if self._has_active_session_waiter(event):
            return False

        return True

    @staticmethod
    def _insert_sorted_timestamp(
        timestamps: deque[float],
        ts: float,
    ) -> None:
        """Insert a timestamp while keeping the deque sorted in ascending order."""
        if not timestamps or ts >= timestamps[-1]:
            timestamps.append(ts)
            return
        idx = bisect.bisect_right(timestamps, ts)
        timestamps.insert(idx, ts)

    def _cancel_reservation(self, umo: str, reserved_slot: float) -> None:
        """Release a future reserved slot when a stalled coroutine is cancelled."""
        timestamps = self.event_timestamps.get(umo)
        if not timestamps:
            return
        for idx in range(len(timestamps) - 1, -1, -1):
            if timestamps[idx] == reserved_slot:
                del timestamps[idx]
                break

    def _remove_expired_timestamps(
        self,
        timestamps: deque[float],
        now: float,
    ) -> None:
        """Remove timestamps outside the active sliding window.

        Args:
            timestamps: Sorted monotonic timestamp queue for the current session.
            now: Reference monotonic timestamp in seconds.
        """
        expiry_threshold = now - self.rate_limit_time.total_seconds()
        while timestamps and timestamps[0] < expiry_threshold:
            timestamps.popleft()
