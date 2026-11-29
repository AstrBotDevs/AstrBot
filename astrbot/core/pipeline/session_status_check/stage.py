from collections.abc import AsyncGenerator

from astrbot.core import logger
from astrbot.core.platform.astr_message_event import AstrMessageEvent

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
    ) -> None | AsyncGenerator[None, None]:
        # 检查会话是否整体启用
        config = self.ctx.plugin_manager.context.get_config(
            umo=event.unified_msg_origin
        )
        raw_blacklist = config.get("platform_settings", {}).get("id_blacklist")
        if not raw_blacklist:
            return
        blacklist = {
            stripped for item in raw_blacklist if (stripped := str(item).strip())
        }
        if (
            event.unified_msg_origin in blacklist
            or str(event.get_group_id()).strip() in blacklist
        ):
            logger.debug(
                f"Session {event.unified_msg_origin} is disabled; event propagation "
                "was stopped."
            )

            # workaround for #2309
            conv_id = await self.conv_mgr.get_curr_conversation_id(
                event.unified_msg_origin,
            )
            if not conv_id:
                await self.conv_mgr.new_conversation(
                    event.unified_msg_origin,
                    platform_id=event.get_platform_id(),
                )

            event.stop_event()
