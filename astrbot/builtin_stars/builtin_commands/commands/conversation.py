from sqlalchemy import func, select

from astrbot.api import sp, star
from astrbot.api.event import AstrMessageEvent, MessageEventResult
from astrbot.core import logger
from astrbot.core.agent.runners.deerflow.constants import (
    DEERFLOW_PROVIDER_TYPE,
    DEERFLOW_THREAD_ID_KEY,
)
from astrbot.core.agent.runners.deerflow.deerflow_api_client import DeerFlowAPIClient
from astrbot.core.db.chat_usage import chat_usage
from astrbot.core.db.conversation import ConversationConflictError
from astrbot.core.utils.active_event_registry import active_event_registry

from ..i18n import translate

THIRD_PARTY_AGENT_RUNNER_KEY = {
    "dify": "dify_conversation_id",
    "coze": "coze_conversation_id",
    "dashscope": "dashscope_conversation_id",
    DEERFLOW_PROVIDER_TYPE: DEERFLOW_THREAD_ID_KEY,
}
THIRD_PARTY_AGENT_RUNNER_STR = ", ".join(THIRD_PARTY_AGENT_RUNNER_KEY.keys())


async def _cleanup_deerflow_thread_if_present(
    context: star.Context,
    umo: str,
) -> None:
    try:
        thread_id = await sp.get_async(
            scope="umo",
            scope_id=umo,
            key=DEERFLOW_THREAD_ID_KEY,
            default="",
        )
        if not thread_id:
            return

        cfg = context.get_config(umo=umo)
        agent_runner = cfg.get("agent", {})
        if agent_runner.get("runtime") != DEERFLOW_PROVIDER_TYPE:
            return
        runner_config = agent_runner.get("config", {})
        if not isinstance(runner_config, dict):
            return

        client = DeerFlowAPIClient(
            api_base=runner_config.get(
                "deerflow_api_base",
                "http://127.0.0.1:2026",
            ),
            api_key=runner_config.get("deerflow_api_key", ""),
            auth_header=runner_config.get("deerflow_auth_header", ""),
            proxy=runner_config.get("proxy", ""),
        )
        try:
            await client.delete_thread(thread_id)
        finally:
            try:
                await client.close()
            except Exception as e:
                logger.warning(
                    "Failed to close DeerFlow API client after thread cleanup: %s",
                    e,
                )
    except Exception as e:
        logger.warning(
            "Failed to clean up DeerFlow thread for session %s: %s",
            umo,
            e,
        )


async def _clear_third_party_agent_runner_state(
    context: star.Context,
    umo: str,
    agent_runner_type: str,
) -> None:
    session_key = THIRD_PARTY_AGENT_RUNNER_KEY.get(agent_runner_type)
    if not session_key:
        return

    if agent_runner_type == DEERFLOW_PROVIDER_TYPE:
        await _cleanup_deerflow_thread_if_present(context, umo)

    await sp.remove_async(
        scope="umo",
        scope_id=umo,
        key=session_key,
    )


class ConversationCommands:
    def __init__(self, context: star.Context) -> None:
        self.context = context

    async def _get_current_persona_id(self, session_id):
        curr = await self.context.conversation_manager.get_curr_conversation_id(
            session_id,
        )
        if not curr:
            return None
        conv = await self.context.conversation_manager.get_conversation(
            session_id,
            curr,
        )
        if not conv:
            return None
        return conv.persona_id

    async def reset(self, message: AstrMessageEvent) -> None:
        """Clear the context of the current conversation.

        Args:
            message: Command event identifying the session and sender.
        """
        umo = message.unified_msg_origin
        cfg = self.context.get_config(umo=umo)
        agent_runner_type = cfg["agent"]["runtime"]

        active_event_registry.stop_all(umo, exclude=message)
        cid = await self.context.conversation_manager.get_curr_conversation_id(umo)
        if agent_runner_type in THIRD_PARTY_AGENT_RUNNER_KEY:
            await _clear_third_party_agent_runner_state(
                self.context,
                umo,
                agent_runner_type,
            )
        else:
            if cid:
                # A stopped turn may commit another context event between the
                # manager's leaf read and the clear. Retry once against the new leaf.
                for attempt in range(2):
                    try:
                        await self.context.conversation_manager.update_conversation(
                            umo,
                            cid,
                            history=[],
                        )
                        break
                    except ConversationConflictError:
                        if attempt == 1:
                            raise

        message.set_extra("_clean_group_context_session", True)
        message.set_result(
            MessageEventResult().message(
                translate("reset", await self.context.get_locale(umo))
            )
        )

    async def stop(self, message: AstrMessageEvent) -> None:
        """Request a stop for the current message origin's registered work.

        Args:
            message: Stop command event, excluded from the request.
        """
        locale = await self.context.get_locale(message.unified_msg_origin)
        stopped_count = active_event_registry.request_agent_stop_all(
            message.unified_msg_origin, exclude=message
        )

        if stopped_count > 0:
            message.set_result(
                MessageEventResult().message(
                    translate("stopping", locale, count=stopped_count)
                )
            )
            return

        message.set_result(MessageEventResult().message(translate("no_tasks", locale)))

    async def new_conv(self, message: AstrMessageEvent) -> None:
        """Start a new conversation without clearing the previous history.

        Args:
            message: Command event identifying the session and sender.
        """
        cfg = self.context.get_config(umo=message.unified_msg_origin)
        agent_runner_type = cfg["agent"]["runtime"]
        active_event_registry.stop_all(message.unified_msg_origin, exclude=message)
        if agent_runner_type in THIRD_PARTY_AGENT_RUNNER_KEY:
            await _clear_third_party_agent_runner_state(
                self.context,
                message.unified_msg_origin,
                agent_runner_type,
            )

        cpersona = await self._get_current_persona_id(message.unified_msg_origin)
        cid = await self.context.conversation_manager.new_conversation(
            message.unified_msg_origin,
            message.get_platform_id(),
            persona_id=cpersona,
        )

        message.set_extra("_clean_group_context_session", True)

        message.set_result(
            MessageEventResult().message(
                translate(
                    "new_conversation",
                    await self.context.get_locale(message.unified_msg_origin),
                    cid=cid[:4],
                )
            ),
        )

    async def stats(self, message: AstrMessageEvent) -> None:
        """Show token usage statistics for the current conversation."""
        umo = message.unified_msg_origin
        locale = await self.context.get_locale(umo)
        cid = await self.context.conversation_manager.get_curr_conversation_id(umo)

        if not cid:
            message.set_result(
                MessageEventResult().message(translate("no_conversation", locale)),
            )
            return

        db = self.context.get_db()
        async with db.get_db() as session:
            result = await session.execute(
                select(
                    func.count().label("record_count"),
                    func.coalesce(func.sum(chat_usage.c.token_input_other), 0).label(
                        "total_input_other",
                    ),
                    func.coalesce(func.sum(chat_usage.c.token_input_cached), 0).label(
                        "total_input_cached",
                    ),
                    func.coalesce(func.sum(chat_usage.c.token_output), 0).label(
                        "total_output",
                    ),
                ).where(chat_usage.c.conversation_id == cid)
            )
            stats = result.one()

        if stats.record_count == 0:
            message.set_result(
                MessageEventResult().message(translate("no_stats", locale)),
            )
            return

        total_input_other = stats.total_input_other
        total_input_cached = stats.total_input_cached
        total_output = stats.total_output
        total_tokens = total_input_other + total_input_cached + total_output

        ret = translate(
            "stats",
            locale,
            cid=cid[:8],
            total=total_tokens,
            cached=total_input_cached,
            other=total_input_other,
            output=total_output,
        )

        message.set_result(MessageEventResult().message(ret))
