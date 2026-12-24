"""Circuit breaker for bots that keep replying to each other in a group."""

from collections import deque
from time import monotonic

from astrbot.core import logger
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType

from .context import PipelineContext


class BotLoopGuard:
    """Pause one group sender after too many replies to that sender.

    Many platforms do not tell whether a sender is a bot, so the guard counts the
    replies that AstrBot sent to each sender instead of checking an identity flag.
    """

    def __init__(self, ctx: PipelineContext) -> None:
        self._ctx = ctx
        # Both maps are keyed by (unified_msg_origin, sender ID).
        self._replies: dict[tuple[str, str], deque[float]] = {}
        self._paused_until: dict[tuple[str, str], float] = {}

    def _active_settings(self, event: AstrMessageEvent) -> dict | None:
        """Return the guard settings, or None if the guard ignores this event."""
        settings = self._ctx.astrbot_config.get("platform_settings", {}).get(
            "bot_loop_guard", {}
        )
        if (
            not settings.get("enable", False)
            or settings["count"] <= 0
            or settings["time"] <= 0
            or event.get_message_type() != MessageType.GROUP_MESSAGE
            # Internal wakeups and button clicks never come from another bot.
            or isinstance(event, AgentWakeupEvent)
            or event.is_button_interaction()
        ):
            return None
        return settings

    def is_paused(self, event: AstrMessageEvent) -> bool:
        """Check whether the sender of this event is in the cooldown period.

        Args:
            event: Incoming message event.

        Returns:
            True if the pipeline must not process the event.
        """
        if self._active_settings(event) is None:
            return False
        key = (event.unified_msg_origin, event.get_sender_id())
        return monotonic() < self._paused_until.get(key, 0.0)

    def record(self, event: AstrMessageEvent) -> None:
        """Count a processed event if AstrBot replied, and pause its sender at the limit.

        Args:
            event: Event that the pipeline finished processing.
        """
        if not event._has_send_oper or event.is_admin():
            return
        settings = self._active_settings(event)
        if settings is None:
            return

        now = monotonic()
        # Remove idle senders here so that the maps do not grow without limit.
        cutoff = now - settings["time"]
        self._replies = {
            key: replies
            for key, replies in self._replies.items()
            if replies[-1] > cutoff
        }
        self._paused_until = {
            key: until for key, until in self._paused_until.items() if until > now
        }

        key = (event.unified_msg_origin, event.get_sender_id())
        replies = self._replies.setdefault(key, deque())
        replies.append(now)
        while replies[0] <= cutoff:
            replies.popleft()
        if len(replies) < settings["count"]:
            return

        del self._replies[key]
        self._paused_until[key] = now + settings["cooldown"]
        logger.warning(
            f"Possible bot reply loop in {key[0]}: replied to sender {key[1]} "
            f"{settings['count']} times within {settings['time']} seconds. Messages "
            f"from this sender are ignored for {settings['cooldown']} seconds.",
        )
