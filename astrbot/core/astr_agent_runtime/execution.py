"""Drive the native loop without rendering or sending platform messages."""

import asyncio
from contextlib import aclosing
from typing import TYPE_CHECKING

from astrbot.core.agent.events import (
    ContextUsage,
    ExecutionMetrics,
    ReasoningDelta,
    RequestFinished,
    RequestStarted,
    RuntimeErrorInfo,
    RuntimeTokenUsage,
    TextDelta,
    TurnUsage,
    UsageUpdated,
)
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import AgentTurn, TurnResult, TurnStatus
from astrbot.core.agent_output_content import content_from_chain
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.llm_stream import LLMStreamObservers
from astrbot.core.astr_agent_runtime.runner import AgentRunner, _watch_agent_stop_signal
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.provider.provider import Provider

if TYPE_CHECKING:
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.star.context import Context


async def create_native_runner(
    context: "Context",
    provider: "Provider",
    request: "ProviderRequest",
    config: "MainAgentBuildConfig",
    agent_context: "AstrAgentContext",
    *,
    fallback_providers: list["Provider"] | None = None,
    history_prefix_length: int | None = None,
    writer: "ConversationEventWriter | None" = None,
) -> AgentRunner:
    """Initialize the native loop identically for main and delegated requests.

    Args:
        context: Host provider and tool services.
        provider: Selected model for this request.
        request: Prepared prompt, history and authorized tools.
        config: Effective execution settings for this session.
        agent_context: Current permissions, event and session identity.
        fallback_providers: Already-selected image-compatible fallbacks, if any.
        history_prefix_length: History count before request hooks appended messages.
        writer: Host-owned writer for this conversation, when bound.

    Returns:
        A runner ready for the shared native execution lifecycle.

    Raises:
        ValueError: If the configured compression model is unavailable.
    """
    from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
    from astrbot.core.astr_agent_runtime.main_agent import providers
    from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
    from astrbot.core.utils.astrbot_path import get_astrbot_system_tmp_path
    from astrbot.core.utils.llm_metadata import LLM_METADATAS

    def _resolve_max_context_tokens(candidate: "Provider") -> int:
        override = request.model if candidate is provider else None
        model_info = LLM_METADATAS.get(override or candidate.get_model())
        limit = model_info.get("limit") if isinstance(model_info, dict) else None
        for value in (
            candidate.provider_config.get("max_context_tokens"),
            limit.get("context") if isinstance(limit, dict) else None,
            config.fallback_max_context_tokens,
        ):
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return 0

    max_context_tokens = _resolve_max_context_tokens(provider)
    resolved_fallbacks = (
        fallback_providers
        if fallback_providers is not None
        else providers.resolve_fallback_providers(
            provider, context, config.fallback_provider_ids
        )
    )
    fallback_context_limits: dict[str, int] = {}
    for fb in resolved_fallbacks:
        fb_id = str(fb.provider_config.get("id", ""))
        if fb_id:
            fallback_context_limits.setdefault(fb_id, _resolve_max_context_tokens(fb))
    runner = AgentRunner()
    read_tool = (
        request.func_tool.get_tool("astrbot_file_read_tool")
        if request.func_tool
        else None
    )
    compression_provider = provider
    if config.llm_compress_provider_id:
        compression_provider = context.get_provider_by_id(
            config.llm_compress_provider_id
        )
        if not isinstance(compression_provider, Provider):
            raise ValueError(
                f"Context compression model '{config.llm_compress_provider_id}' is unavailable."
            )
    context_observer = ConversationHistoryObserver(writer, request) if writer else None
    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(
            context=agent_context, tool_call_timeout=config.tool_call_timeout
        ),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=MainAgentHooks(request, context_observer=context_observer),
        conversation_event_sink=writer.consume if writer else None,
        streaming=config.streaming_response,
        max_context_tokens=max_context_tokens,
        llm_compress_instruction=config.llm_compress_instruction,
        llm_compress_keep_recent_ratio=config.llm_compress_keep_recent_ratio,
        llm_compress_provider=compression_provider,
        tool_schema_mode=config.tool_schema_mode,
        fallback_providers=resolved_fallbacks,
        fallback_context_limits=fallback_context_limits,
        history_prefix_length=history_prefix_length,
        request_max_retries=config.request_max_retries,
        tool_result_overflow_dir=get_astrbot_system_tmp_path() if read_tool else None,
        read_tool=read_tool,
    )
    if context_observer is not None:
        context_observer.runtime_context = runner.run_context
    return runner


async def execute_native_loop(
    runner: AgentRunner, turn: AgentTurn, max_steps: int
) -> TurnResult:
    """Publish native outputs while keeping loop completion inside the runtime.

    Args:
        runner: Prepared native loop, private to this runtime.
        turn: Execution handle receiving presentation events.
        max_steps: Model/tool step budget before forcing a final reply.

    Returns:
        Native outcome; the session commits history before publishing completion.
    """
    event = turn.input.event
    watcher = asyncio.create_task(_watch_agent_stop_signal(runner, event))
    seen: set[str] = set()
    active_requests: set[str] = set()
    input_tokens = output_tokens = cached_tokens = 0
    has_input = has_output = has_cached = False
    complete = True
    usage = TurnUsage()
    observers = None
    context = runner.run_context.context
    try:
        async with aclosing(runner.step_until_done(max_steps)) as responses:
            async for payload in responses:
                if isinstance(payload, RequestStarted):
                    active_requests.add(payload.request_id)
                    if payload.streaming and not (
                        isinstance(context, SubAgentContext) and context.is_subagent
                    ):
                        observers = LLMStreamObservers(event)
                    if usage.source == "unknown":
                        usage = TurnUsage(source="requests", complete=False)
                if observers is not None and observers.active:
                    if isinstance(payload, TextDelta | ReasoningDelta):
                        await observers.publish(
                            payload.text,
                            reasoning=isinstance(payload, ReasoningDelta),
                            position=(payload.message_id, payload.part_index),
                        )
                    elif not isinstance(payload, RequestFinished):
                        observers.flush()
                if (
                    isinstance(payload, RequestFinished)
                    and payload.request_id not in seen
                ):
                    seen.add(payload.request_id)
                    active_requests.discard(payload.request_id)
                    report = payload.usage
                    complete = (
                        complete
                        and report is not None
                        and report.input_tokens is not None
                        and report.output_tokens is not None
                    )
                    if report is not None:
                        if report.input_tokens is not None:
                            input_tokens += report.input_tokens
                            has_input = True
                        if report.output_tokens is not None:
                            output_tokens += report.output_tokens
                            has_output = True
                        if report.cached_input_tokens is not None:
                            cached_tokens += report.cached_input_tokens
                            has_cached = True
                    usage = TurnUsage(
                        source="requests",
                        complete=complete,
                        tokens=RuntimeTokenUsage(
                            input_tokens=input_tokens if has_input else None,
                            output_tokens=output_tokens if has_output else None,
                            cached_input_tokens=cached_tokens if has_cached else None,
                        ),
                        context=ContextUsage(
                            tokens=report.input_tokens if report is not None else None,
                            limit=runner.request_context_manager_config.max_context_tokens
                            if runner.request_context_manager_config.max_context_tokens
                            > 0
                            else None,
                        ),
                    )
                turn.emit(payload)
                if isinstance(payload, RequestFinished):
                    if observers is not None:
                        await observers.finish(
                            cancel=payload.status == TurnStatus.CANCELLED
                        )
                        observers = None
                    turn.emit(UsageUpdated(usage=usage, metrics=ExecutionMetrics()))
    finally:
        watcher.cancel()
        if observers is not None:
            await observers.finish(cancel=True)
        await asyncio.gather(watcher, return_exceptions=True)
        if active_requests:
            usage = usage.model_copy(update={"complete": False})
        metrics = ExecutionMetrics(
            duration_ms=max(0, runner.stats.end_time - runner.stats.start_time) * 1000,
            first_token_ms=runner.stats.time_to_first_token * 1000
            if runner.stats.time_to_first_token
            else None,
            steps=runner._step_budget_used,
        )
        turn.emit(UsageUpdated(usage=usage, metrics=metrics))

    response = runner.get_final_llm_resp()
    cancelled = runner.was_aborted()
    error = response is not None and response.role == "err"
    content = content_from_chain(response.result_chain) if response else ()
    if not content and response is not None and response.completion_text:
        content = (PlainOutput(text=response.completion_text),)
    return TurnResult(
        status=TurnStatus.CANCELLED
        if cancelled
        else TurnStatus.FAILED
        if error
        else TurnStatus.COMPLETED,
        content=content if not error else (),
        error=RuntimeErrorInfo(code="provider_error", message=response.completion_text)
        if error and response is not None
        else None,
        reason=runner.run_context.run_end_reason or "completed",
        usage=usage,
        metrics=metrics,
    )
