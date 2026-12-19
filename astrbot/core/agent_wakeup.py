"""Submit a programmatic main-agent input through the normal event queue."""

import asyncio
from typing import TYPE_CHECKING

from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent, WakeupSource
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.star.context import Context

if TYPE_CHECKING:
    from mcp.types import CallToolResult

    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.platform.astr_message_event import AstrMessageEvent


async def wake_main_agent(
    ctx: Context,
    *,
    umo: str,
    user_prompt: str,
    source: WakeupSource,
    source_id: str | None = None,
    role: str = "member",
    stop_signal: asyncio.Event | None = None,
    agent_session: "AgentSessionRef | None" = None,
    tool_result: "tuple[str, CallToolResult] | None" = None,
    source_event: "AstrMessageEvent | None" = None,
    permission_mode: str | None = None,
    targetless: bool = False,
) -> None:
    """Queue a triggered user turn without waiting for agent execution.

    Args:
        ctx: Session configuration and agent services.
        umo: UMO whose current conversation supplies the existing context.
        user_prompt: Trigger instructions and data, exclusively for this user turn.
        source: Trigger mechanism, independent of the target session's platform.
        source_id: Cron job ID, background task ID, or invoking plugin ID.
        role: Initiating caller's resolved permission role.
        stop_signal: Optional cancellation signal shared with a background task.
        agent_session: Original runtime conversation when selection must not drift.
        tool_result: Tool name and typed output, kept separate from trigger instructions.
        source_event: Original caller identity and restrictions for background work.
        permission_mode: ChatUI permission mode the run keeps from the
            conversation that scheduled it ("workspace" narrows Local access).
        targetless: Whether this cron wakeup runs in an internal session without a delivery target.

    Raises:
        ValueError: If the source or target session is invalid,
            or the target platform adapter is unavailable.
    """
    if stop_signal is not None and stop_signal.is_set():
        return
    session = MessageSession.from_str(umo)
    if targetless:
        if (
            source != "cron"
            or session.platform_id != "cron"
            or session.message_type != MessageType.OTHER_MESSAGE
        ):
            raise ValueError(
                "Targetless wakeups require source='cron' and an internal cron:OtherMessage session."
            )
        # Internal targetless cron session: never bind to or collide with a real adapter.
        platform_meta = PlatformMetadata(
            name="cron", description="CronJob", id=session.platform_id
        )
    else:
        platform = ctx.get_platform_inst(session.platform_id)
        if platform is None:
            raise ValueError(
                f"Platform adapter {session.platform_id!r} not found for wakeup UMO {umo!r}."
            )
        platform_meta = platform.meta()
    event = AgentWakeupEvent(
        context=ctx,
        session=session,
        platform_meta=platform_meta,
        prompt=user_prompt,
        source=source,
        source_id=source_id,
        role=role,
        agent_session=agent_session,
        tool_result=tool_result,
        source_event=source_event,
        targetless=targetless,
    )
    if stop_signal is not None:
        event.set_extra("_background_stop_signal", stop_signal)
    if permission_mode:
        event.set_extra("permission_mode", permission_mode)
    await ctx.get_event_queue().put(event)
