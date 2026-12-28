"""Drive the native loop without rendering or sending platform messages."""

from contextlib import aclosing
from typing import Any

from astrbot.core.agent.events import (
    ContextUsage,
    ExecutionMetrics,
    RequestFinished,
    RequestStarted,
    RuntimeErrorInfo,
    RuntimeTokenUsage,
    TurnUsage,
    UsageUpdated,
)
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.runtime import AgentTurn, TurnResult, TurnStatus
from astrbot.core.agent_output_content import content_from_chain


async def execute_native_loop(
    runner: ToolLoopAgentRunner[Any], turn: AgentTurn, max_steps: int
) -> TurnResult:
    """Publish native outputs while keeping loop completion inside the runtime.

    Args:
        runner: Prepared native loop, private to this runtime.
        turn: Execution handle receiving presentation events.
        max_steps: Model/tool step budget before forcing a final reply.

    Returns:
        Native outcome; the session commits history before publishing completion.
    """
    seen: set[str] = set()
    active_requests: set[str] = set()
    input_tokens = output_tokens = cached_tokens = 0
    has_input = has_output = has_cached = False
    complete = True
    usage = TurnUsage()
    try:
        async with aclosing(runner.step_until_done(max_steps)) as responses:
            async for payload in responses:
                await runner.agent_hooks.on_stream_event(payload)
                if isinstance(payload, RequestStarted):
                    active_requests.add(payload.request_id)
                    if usage.source == "unknown":
                        usage = TurnUsage(source="requests", complete=False)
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
                    turn.emit(
                        UsageUpdated(
                            usage=usage,
                            metrics=ExecutionMetrics(steps=runner._step_budget_used),
                        )
                    )
    finally:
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
