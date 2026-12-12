import time

from astrbot.core import logger
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType

from ..context import PipelineContext
from ..stage import Stage, register_stage

WHITELIST_LOG_INTERVAL_SECONDS = 3600.0
WHITELIST_LOG_MAX_SESSIONS = 2048


@register_stage
class WhitelistCheckStage(Stage):
    """检查是否在群聊/私聊白名单"""

    async def initialize(self, ctx: PipelineContext) -> None:
        self.enable_whitelist_check = ctx.astrbot_config["platform_settings"][
            "enable_id_white_list"
        ]
        self.whitelist = {
            stripped
            for item in ctx.astrbot_config["platform_settings"]["id_whitelist"]
            if (stripped := str(item).strip())
        }
        self.wl_ignore_admin_on_group = ctx.astrbot_config["platform_settings"][
            "wl_ignore_admin_on_group"
        ]
        self.wl_ignore_admin_on_friend = ctx.astrbot_config["platform_settings"][
            "wl_ignore_admin_on_friend"
        ]
        self.wl_log = ctx.astrbot_config["platform_settings"]["id_whitelist_log"]
        self._wl_log_state: dict[str, tuple[float, int]] = {}
        self._wl_overflow_last_logged: float | None = None
        self._wl_overflow_suppressed: int = 0

    def _log_non_whitelisted_session(self, umo: str) -> None:
        """Emit per-session rate-limited INFO logs with DEBUG repeats.

        Tracks up to ``WHITELIST_LOG_MAX_SESSIONS`` sessions in LRU order. When
        the map is saturated with active sessions, falls back to a global
        rate limit so evicted or high-cardinality sessions cannot resume INFO
        spam.

        Args:
            umo: Unified message origin identifying the rejected session.
        """
        state_map = getattr(self, "_wl_log_state", None)
        if state_map is None:
            state_map = {}
            self._wl_log_state = state_map

        now = time.monotonic()
        entry = state_map.get(umo)
        if entry is None:
            saturated = False
            if len(state_map) >= WHITELIST_LOG_MAX_SESSIONS:
                oldest_key = next(iter(state_map))
                oldest_last_logged, _ = state_map.pop(oldest_key)
                saturated = (now - oldest_last_logged) < WHITELIST_LOG_INTERVAL_SECONDS
            state_map[umo] = (now, 0)
            if saturated:
                overflow_last = getattr(self, "_wl_overflow_last_logged", None)
                if (
                    overflow_last is not None
                    and now - overflow_last < WHITELIST_LOG_INTERVAL_SECONDS
                ):
                    self._wl_overflow_suppressed = (
                        getattr(self, "_wl_overflow_suppressed", 0) + 1
                    )
                    logger.debug(
                        f"Session ID {umo} is not in the session allowlist; "
                        "event propagation stopped (session log cache saturated, "
                        f"global_suppressed={self._wl_overflow_suppressed}).",
                    )
                    return
                suppressed_global = getattr(self, "_wl_overflow_suppressed", 0)
                self._wl_overflow_last_logged = now
                self._wl_overflow_suppressed = 0
                extra = (
                    f" (suppressed {suppressed_global} saturated-cache notices)"
                    if suppressed_global > 0
                    else ""
                )
                logger.info(
                    f"Session ID {umo} is not in the session allowlist, so event "
                    "propagation was stopped. Add this session ID in WebUI: "
                    "Config -> Access Control -> Whitelist -> Whitelist ID List, "
                    "using the profile assigned to this bot. "
                    f"(High-cardinality allowlist logs are globally rate-limited{extra}.)",
                )
                return
            logger.info(
                f"Session ID {umo} is not in the session allowlist, so event "
                "propagation was stopped. Add this session ID in WebUI: "
                "Config -> Access Control -> Whitelist -> Whitelist ID List, "
                "using the profile assigned to this bot. "
                "(Further notices for this session are rate-limited.)",
            )
            return

        last_logged, suppressed = entry
        if now - last_logged < WHITELIST_LOG_INTERVAL_SECONDS:
            suppressed += 1
            # Refresh LRU recency so active sessions are not evicted first.
            del state_map[umo]
            state_map[umo] = (last_logged, suppressed)
            logger.debug(
                f"Session ID {umo} is not in the session allowlist; "
                f"event propagation stopped (suppressed_in_window={suppressed}).",
            )
            return

        # Window elapsed: refresh recency and emit a single INFO summary.
        del state_map[umo]
        state_map[umo] = (now, 0)
        suffix = (
            f" (suppressed {suppressed} repeated messages in the previous window)"
            if suppressed > 0
            else ""
        )
        logger.info(
            f"Session ID {umo} is not in the session allowlist, so event "
            "propagation was stopped. Add this session ID in WebUI: "
            "Config -> Access Control -> Whitelist -> Whitelist ID List, "
            f"using the profile assigned to this bot.{suffix}",
        )

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> None:
        if not self.enable_whitelist_check:
            # 白名单检查未启用
            return

        if len(self.whitelist) == 0:
            # 白名单为空，不检查
            return

        if event.get_platform_name() == "webchat":
            # WebChat 豁免
            return

        # 检查是否在白名单
        if self.wl_ignore_admin_on_group:
            if (
                event.role == "admin"
                and event.get_message_type() == MessageType.GROUP_MESSAGE
            ):
                return
        if self.wl_ignore_admin_on_friend:
            if (
                event.role == "admin"
                and event.get_message_type() == MessageType.FRIEND_MESSAGE
            ):
                return
        if (
            event.unified_msg_origin not in self.whitelist
            and str(event.get_group_id()).strip() not in self.whitelist
        ):
            if self.wl_log:
                self._log_non_whitelisted_session(event.unified_msg_origin)
            event.stop_event()
