"""Circuit breaker for bots that keep replying to each other in a group."""

from collections import deque
from collections.abc import Mapping
from time import monotonic

from astrbot.core import logger
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType

_RESERVED = "_bot_loop_guard_reserved"
_COUNTED = "_bot_loop_guard_counted"


class BotLoopGuard:
    """Pause one group sender after too many replies to that sender.

    Many platforms do not tell whether a sender is a bot, so the guard counts the
    replies that AstrBot sent to each sender instead of checking an identity flag.
    One process-wide instance keeps the state, so pipeline reloads and agent output
    pipelines share the same counts and cooldowns.
    """

    def __init__(self) -> None:
        # All maps are keyed by (unified_msg_origin, sender ID).
        self._replies: dict[tuple[str, str], deque[float]] = {}
        self._in_flight: dict[tuple[str, str], int] = {}
        self._paused_until: dict[tuple[str, str], float] = {}
        self._invalid_settings: object = None

    def _active_settings(
        self, config: Mapping, event: AstrMessageEvent
    ) -> tuple[int, int, int] | None:
        """Return (count, time, cooldown), or None if the guard ignores this event."""
        settings = config.get("platform_settings", {}).get("bot_loop_guard", {})
        if (
            not isinstance(settings, Mapping)
            or not settings.get("enable", False)
            or event.get_message_type() != MessageType.GROUP_MESSAGE
            # Internal wakeups and button clicks never come from another bot.
            or isinstance(event, AgentWakeupEvent)
            or event.is_button_interaction()
            # Senders without an ID cannot be told apart, so they must not share a key.
            or not event.get_sender_id()
        ):
            return None
        try:
            values = tuple(
                int(settings[name]) for name in ("count", "time", "cooldown")
            )
        except (KeyError, TypeError, ValueError):
            values = None
        if values is None or min(values) <= 0:
            if self._invalid_settings != settings:
                self._invalid_settings = dict(settings)
                logger.warning(
                    "The bot loop guard is disabled because count, time, and "
                    f"cooldown must be positive integers: {settings}",
                )
            return None
        return values

    def admit(self, config: Mapping, event: AstrMessageEvent) -> bool:
        """Reserve a reply for a woken event, unless its sender is paused.

        The reservation makes concurrent events from one sender count against the
        limit before their replies are sent. ``record`` releases it.

        Args:
            config: Configuration of the pipeline that handles the event.
            event: Woken event whose sender role is already resolved.

        Returns:
            False if the pipeline must not process the event.
        """
        if event.is_admin() or event.get_extra(_RESERVED):
            return True
        settings = self._active_settings(config, event)
        if settings is None:
            return True
        count, window, _ = settings
        now = monotonic()
        key = (event.unified_msg_origin, event.get_sender_id())
        if now < self._paused_until.get(key, 0.0):
            return False
        replies = self._replies.get(key, ())
        recent = sum(1 for sent_at in replies if sent_at > now - window)
        if recent + self._in_flight.get(key, 0) >= count:
            return False
        self._in_flight[key] = self._in_flight.get(key, 0) + 1
        event.set_extra(_RESERVED, key)
        return True

    def record(self, config: Mapping, event: AstrMessageEvent) -> None:
        """Release the reservation, count the reply, and pause the sender at the limit.

        Each event counts at most once, also when an agent runtime delivers its
        output in several later pipeline runs.

        Args:
            config: Configuration of the pipeline that handles the event.
            event: Event that a pipeline finished processing.
        """
        reserved = event.get_extra(_RESERVED)
        if reserved:
            event.set_extra(_RESERVED, None)
            left = self._in_flight.get(reserved, 0) - 1
            if left > 0:
                self._in_flight[reserved] = left
            else:
                self._in_flight.pop(reserved, None)

        if not event._has_send_oper or event.is_admin() or event.get_extra(_COUNTED):
            return
        settings = self._active_settings(config, event)
        if settings is None:
            return
        event.set_extra(_COUNTED, True)
        count, window, cooldown = settings

        now = monotonic()
        # Remove idle senders here so that the maps do not grow without limit.
        cutoff = now - window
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
        if len(replies) < count:
            return

        del self._replies[key]
        self._paused_until[key] = now + cooldown
        logger.warning(
            f"Possible bot reply loop in {key[0]}: replied to sender {key[1]} "
            f"{count} times within {window} seconds. Messages from this sender are "
            f"ignored for {cooldown} seconds.",
        )


loop_guard = BotLoopGuard()
