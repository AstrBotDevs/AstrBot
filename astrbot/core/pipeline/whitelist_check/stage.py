from astrbot.core import logger
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType

from ..context import PipelineContext
from ..stage import Stage, register_stage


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

        umo = event.unified_msg_origin
        message_type = event.get_message_type()
        group_id = event.get_group_id()
        if isinstance(event, AgentWakeupEvent):
            group_id = event.access_group_id or group_id
            if (
                event.source == "cron"
                and event.get_platform_name() == "wecom_ai_bot"
                and message_type == MessageType.OTHER_MESSAGE
                and event.config_umo
            ):
                # The original conversation remains the authorization source.
                session = MessageSession.from_str(event.config_umo)
                umo = str(session)
                message_type = session.message_type

        # 检查是否在白名单
        if self.wl_ignore_admin_on_group:
            if event.role == "admin" and message_type == MessageType.GROUP_MESSAGE:
                return
        if self.wl_ignore_admin_on_friend:
            if event.role == "admin" and message_type == MessageType.FRIEND_MESSAGE:
                return
        if umo not in self.whitelist and str(group_id).strip() not in self.whitelist:
            if self.wl_log:
                logger.info(
                    f"Session ID {umo} is not in the session "
                    "allowlist, so event propagation was stopped. Add this session "
                    "ID in WebUI: Config -> Access Control -> Whitelist -> "
                    "Whitelist ID List, using the profile assigned to this bot.",
                )
            event.stop_event()
