from astrbot.core import logger
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType

from ..context import PipelineContext
from ..stage import Stage, register_stage


@register_stage
class SessionStatusCheckStage(Stage):
    """检查会话是否整体启用"""

    async def initialize(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.conv_mgr = ctx.plugin_manager.context.conversation_manager

    async def process(
        self,
        event: AstrMessageEvent,
    ) -> None:
        # 检查会话是否整体启用
        umo = event.unified_msg_origin
        source_umo = None
        group_id = event.get_group_id()
        if isinstance(event, AgentWakeupEvent):
            group_id = event.access_group_id or group_id
            if (
                event.source == "cron"
                and event.get_platform_name() == "wecom_ai_bot"
                and event.get_message_type() == MessageType.OTHER_MESSAGE
            ):
                source_umo = event.config_umo
        # The pipeline binds the source configuration snapshot to the execution UMO.
        config = self.ctx.plugin_manager.context.get_config(umo=umo)
        raw_blacklist = config.get("platform_settings", {}).get("id_blacklist")
        if not raw_blacklist:
            return
        blacklist = {str(item).strip() for item in raw_blacklist}
        blacklist.discard("")
        if (
            umo in blacklist
            or source_umo in blacklist
            or str(group_id).strip() in blacklist
        ):
            logger.debug(f"Session {umo} is disabled; event propagation was stopped.")

            # workaround for #2309
            conv_id = await self.conv_mgr.get_curr_conversation_id(
                umo,
            )
            if not conv_id:
                await self.conv_mgr.new_conversation(
                    umo,
                    platform_id=event.get_platform_id(),
                )

            event.stop_event()
