"""History, stop signals and telemetry for Core-managed native requests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import copy_context
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.events import (
    RuntimeExecutionError,
    TurnPrepared,
    TurnResult,
    TurnStatus,
)
from astrbot.core.agent.prompt import render_sections
from astrbot.core.agent_chat import bind_chat_event
from astrbot.core.astr_agent_runtime.history import save_agent_history
from astrbot.core.astr_agent_runtime.runner import _watch_agent_stop_signal
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.provider.sources.chat_request import ChatOrigin, current_chat_origin
from astrbot.core.utils.metrics import Metric

if TYPE_CHECKING:
    from astrbot.core.agent_chat import ActiveChat
    from astrbot.core.astr_agent_runtime.session import NativeAgentSession

    from .builder import MainAgentBuildResult


async def run_prepared_turn(
    session: NativeAgentSession,
    chat: ActiveChat,
    result: MainAgentBuildResult,
    max_steps: int,
    commit: Callable[[list[dict], int | None], Awaitable[None]],
    *,
    trigger: dict | None = None,
    event_id: str | None = None,
) -> TurnResult:
    """Execute an admitted request and settle it before its queue advances.

    Args:
        session: Session occupying the current execution slot.
        chat: Core event and presentation scope for this invocation.
        result: Prepared request, model and runner.
        max_steps: Model step budget for this invocation.
        commit: History persistence policy of the selected conversation.
        trigger: Journal origin for a main conversation.
        event_id: Optional existing WebChat turn identifier.

    Returns:
        The runtime result after settling history and pending steering.
    """
    event = chat.event
    turn = chat.turn
    runner, req, provider = (
        result.agent_runner,
        result.provider_request,
        result.provider,
    )
    model = req.model or provider.get_model()
    metadata = {
        "user_prompt": req.prompt,
        "persona_id": event.get_extra("_trace_persona_id"),
        "system_prompt": render_sections(req.system_sections),
        "tools": req.func_tool.names() if req.func_tool else [],
        "stream": runner.streaming,
        "chat_provider": {
            "id": provider.provider_config.get("id", ""),
            "model": model,
        },
    }
    event.trace.record("astr_agent_prepare", **metadata)
    turn.emit(
        TurnPrepared(
            user_prompt=req.prompt or "",
            model=model,
            provider_id=provider.provider_config.get("id"),
            persona_id=event.get_extra("_trace_persona_id"),
            tool_names=tuple(req.func_tool.names()) if req.func_tool else (),
            streaming=runner.streaming,
        )
    )
    writer = result.conversation_events
    proactive = trigger is not None and isinstance(event, AgentWakeupEvent)
    if proactive and writer is not None and runner.run_context.context is not None:
        runner.run_context.context.conversation_events = writer
    status = None
    try:
        if writer is not None:
            assert trigger is not None
            await writer.start_turn(trigger, event_id=event_id)
        watcher = asyncio.create_task(_watch_agent_stop_signal(runner, event))
        try:
            # Preserve tracing and provider attribution without inheriting the event.
            with bind_chat_event(None):
                scope = copy_context()
            scope.run(
                current_chat_origin.set,
                ChatOrigin(event.unified_msg_origin, session.id),
            )
            session.prepare(runner, max_steps)
            with turn.hooks._bind(runner.agent_hooks, runner.run_context):
                outcome = await chat.execute(context=scope)
            status = outcome.status
            return outcome
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
    except asyncio.CancelledError:
        status = TurnStatus.CANCELLED
        raise
    finally:
        saved = False
        try:
            response = runner.get_final_llm_resp()
            if (
                not event.is_stopped()
                and not turn.cancellation_requested
                and (
                    writer is None
                    or (
                        writer.turn_id is not None
                        and status is not None
                        and (status != TurnStatus.CANCELLED or runner.was_aborted())
                    )
                )
            ):
                try:
                    saved = await save_agent_history(
                        req=req,
                        llm_response=response,
                        all_messages=runner.run_context.messages,
                        runner_stats=runner.stats,
                        user_aborted=runner.was_aborted(),
                        writer=writer,
                        delivered_texts=event.get_extra(
                            "_send_message_to_user_current_session_plain_texts", []
                        )
                        if proactive
                        else None,
                        commit=commit,
                    )
                except Exception as exc:
                    status = TurnStatus.FAILED
                    raise RuntimeExecutionError(
                        "history_save_failed", str(exc)
                    ) from exc
            event.trace.record(
                "astr_agent_complete",
                stats=runner.stats.to_dict(),
                resp=response.completion_text if response else None,
            )
            asyncio.create_task(
                Metric.upload(
                    llm_tick=1,
                    model_name=provider.get_model(),
                    provider_type=provider.meta().type,
                )
            )
        finally:
            runner._resolve_unconsumed_follow_ups()
            # A journal writer commits each steering message before it is consumed.
            session.settle_steering(committed=saved or writer is not None)
            if writer is not None:
                journal_status = status or TurnStatus.FAILED
                if event.is_stopped() or turn.cancellation_requested:
                    journal_status = TurnStatus.CANCELLED
                try:
                    await writer.finish_turn(journal_status.value)
                except Exception as exc:
                    if journal_status == TurnStatus.COMPLETED:
                        raise RuntimeExecutionError(
                            "history_save_failed", str(exc)
                        ) from exc
                    logger.warning("Could not settle conversation turn", exc_info=True)
