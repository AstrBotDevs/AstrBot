"""Core-owned presentation of runtime output for messaging platforms."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.events import (
    ContextCompacting,
    MessageCompleted,
    ReasoningDelta,
    TextDelta,
    ToolFinished,
    ToolRejected,
    ToolStarted,
    TurnFinished,
    TurnPrepared,
    UsageUpdated,
)
from astrbot.core.agent.output import PlainOutput, ReasoningOutput
from astrbot.core.agent.runtime import AgentTurn, TurnStatus
from astrbot.core.agent_output_content import chain_from_content
from astrbot.core.i18n import translate
from astrbot.core.llm_error_messages import LLM_ERROR_CODE_EXTRA_KEY
from astrbot.core.message.components import Json
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.persona_error_reply import (
    extract_persona_custom_error_message_from_event,
)
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.provider import Provider

if TYPE_CHECKING:
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context


def _truncate_tool_result(text: str, limit: int = 70) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return f"{text[: limit - 3]}..."


def _extract_chain_json_data(msg_chain: MessageChain) -> dict | None:
    if not msg_chain.chain:
        return None
    first_comp = msg_chain.chain[0]
    if isinstance(first_comp, Json) and isinstance(first_comp.data, dict):
        return first_comp.data
    return None


def _record_tool_call_name(
    tool_info: dict | None, tool_name_by_call_id: dict[str, str]
) -> None:
    if not isinstance(tool_info, dict):
        return
    tool_call_id = tool_info.get("id")
    tool_name = tool_info.get("name")
    if tool_call_id is None or tool_name is None:
        return
    tool_name_by_call_id[str(tool_call_id)] = str(tool_name)


def _build_tool_call_status_message(
    tool_info: dict | None, locale: str = "zh-CN"
) -> str:
    if tool_info:
        return translate("tool_call", locale, name=tool_info.get("name", "unknown"))
    return translate("tool_call_pending", locale)


def _build_tool_result_status_message(
    msg_chain: MessageChain, tool_name_by_call_id: dict[str, str], locale: str = "zh-CN"
) -> str:
    tool_name = "unknown"
    tool_result = ""

    result_data = _extract_chain_json_data(msg_chain)
    if result_data:
        tool_call_id = result_data.get("id")
        if tool_call_id is not None:
            tool_name = tool_name_by_call_id.pop(str(tool_call_id), "unknown")
        tool_result = str(result_data.get("result", ""))

    if not tool_result:
        tool_result = msg_chain.get_plain_text(with_other_comps_mark=True)
    tool_result = _truncate_tool_result(tool_result, 70)

    status_msg = translate("tool_call", locale, name=tool_name)
    if tool_result:
        status_msg += "\n" + translate("tool_result", locale, result=tool_result)
    return status_msg


async def send_compression_status(event: AstrMessageEvent, locale: str) -> None:
    """Send a best-effort notice outside the conversation history.

    Args:
        event: Interactive chat receiving the notice.
        locale: User's language for the status text.
    """
    try:
        async with asyncio.timeout(3):
            await event.send(
                MessageChain().message(translate("context_compacting", locale))
            )
    except Exception:
        logger.warning("Could not deliver context compression status", exc_info=True)


async def present_turn(
    turn: AgentTurn,
    *,
    event: AstrMessageEvent,
    streaming: bool,
    emit_output: bool = True,
    stream_to_general: bool = False,
    show_tool_use: bool = True,
    show_compression_status: bool = False,
    show_tool_call_result: bool = False,
    show_reasoning: bool = False,
    buffer_intermediate_messages: bool = False,
    context: Context | None = None,
) -> AsyncGenerator[MessageChain, None]:
    """Apply Core's output preferences without accessing a runner or its history.

    Args:
        turn: A runtime execution that proceeds independently of this consumer.
        event: Chat event receiving platform-specific output and traces.
        streaming: Whether this platform receives incremental output.
        emit_output: Whether to present automatic replies and status messages.
            False still consumes events and records traces; explicit tool sends
            and runtime history persistence are unaffected.
        stream_to_general: Whether only complete messages should be displayed.
        show_tool_use: Whether non-WebChat platforms show tool activity.
        show_compression_status: Send at most one slow compaction notice per turn.
        show_tool_call_result: Whether activity includes a short result excerpt.
        show_reasoning: Whether streaming reasoning is displayed.
        buffer_intermediate_messages: Whether non-streaming model replies are combined.
        context: Optional Core provider service for WebChat title generation.

    Yields:
        Platform-neutral message chains ready for the normal delivery pipeline.
    """
    locale = (
        await context.get_locale(event.unified_msg_origin)
        if context is not None
        else "zh-CN"
    )
    names: dict[str, tuple[str, str]] = {}
    buffered = MessageChain()
    buffer = buffer_intermediate_messages and not streaming and not stream_to_general
    emitted: set[str] = set()
    emitted_reasoning: set[str] = set()
    completed: set[str] = set()
    # Text of the previous model message, and whether a tool call came after it.
    last_text_id: str | None = None
    tool_since_text = False
    async for output in turn.events():
        payload = output.payload
        if isinstance(payload, ContextCompacting):
            if (
                emit_output
                and show_compression_status
                and not turn.done
                and not event.get_extra("agent_stop_requested")
            ):
                show_compression_status = False
                await send_compression_status(event, locale)
        elif isinstance(payload, TurnFinished):
            if emit_output and buffered.chain:
                yield buffered
            result = payload.result
            if (
                emit_output
                and result.status == TurnStatus.COMPLETED
                and result.content
                and not completed
                and not emitted
            ):
                chain = chain_from_content(
                    tuple(
                        part
                        for part in result.content
                        if not isinstance(part, ReasoningOutput)
                    )
                )
                if chain.chain:
                    yield chain
            if (
                result.status == TurnStatus.CANCELLED
                and result.error is None
                and not turn.cancellation_requested
            ):
                event.set_extra("agent_user_aborted", True)
            if result.status == TurnStatus.FAILED:
                text = extract_persona_custom_error_message_from_event(event) or (
                    translate(
                        "llm_response_error",
                        locale,
                        detail=result.error.message
                        or translate("unknown_error", locale),
                    )
                    if result.error and result.error.code == "provider_error"
                    else f"Error occurred during AI execution.\n{result.error.message if result.error else 'Unknown error'}"
                )
                if event.get_platform_name() == "webchat":
                    yield MessageChain(
                        type="chatui_error",
                        chain=[
                            Json(
                                {
                                    "code": event.get_extra(LLM_ERROR_CODE_EXTRA_KEY)
                                    or (
                                        result.error.code
                                        if result.error
                                        else "agent_error"
                                    ),
                                    "message": text,
                                }
                            )
                        ],
                    )
                else:
                    yield MessageChain().message(text)
            return
        if isinstance(payload, TurnPrepared):
            event.set_extra("_agent_chat_model", payload.model)
            if (
                emit_output
                and context is not None
                and event.get_platform_name() == "webchat"
                and not isinstance(event, AgentWakeupEvent)
                and payload.provider_id
            ):
                from astrbot.core.pipeline.process_stage.method.agent_sub_stages.webchat import (
                    generate_conversation_title,
                )

                provider = context.get_provider_by_id(payload.provider_id)
                if isinstance(provider, Provider):
                    asyncio.create_task(
                        generate_conversation_title(
                            event, payload.user_prompt, provider
                        )
                    )
        elif isinstance(payload, (TextDelta, ReasoningDelta)):
            if (
                emit_output
                and streaming
                and not stream_to_general
                and (not isinstance(payload, ReasoningDelta) or show_reasoning)
            ):
                (
                    emitted_reasoning
                    if isinstance(payload, ReasoningDelta)
                    else emitted
                ).add(payload.message_id)
                if not isinstance(payload, ReasoningDelta):
                    # A new model message with no tool call in between (e.g. after
                    # injected sub-agent results) would run on from the last one.
                    if (
                        event.get_platform_name() == "webchat"
                        and last_text_id not in (None, payload.message_id)
                        and not tool_since_text
                    ):
                        yield MessageChain().message("\n\n")
                    last_text_id = payload.message_id
                    tool_since_text = False
                yield MessageChain(
                    type="reasoning" if isinstance(payload, ReasoningDelta) else None
                ).message(payload.text)
        elif isinstance(payload, MessageCompleted):
            if not emit_output:
                continue
            if payload.message_id in completed:
                continue
            completed.add(payload.message_id)
            if (
                streaming
                and not stream_to_general
                and show_reasoning
                and payload.message_id not in emitted_reasoning
            ):
                reasoning = "".join(
                    part.text or ""
                    for part in payload.content
                    if isinstance(part, ReasoningOutput)
                )
                if reasoning:
                    yield MessageChain(type="reasoning").message(reasoning)
            content = tuple(
                part
                for part in payload.content
                if not isinstance(part, ReasoningOutput)
            )
            if streaming and not stream_to_general and payload.message_id in emitted:
                # Text deltas are already visible; complete snapshots must not repeat them.
                content = tuple(
                    part for part in content if not isinstance(part, PlainOutput)
                )
            chain = chain_from_content(content)
            if chain.chain:
                if buffer:
                    buffered.chain.extend(chain.chain)
                else:
                    yield chain
        elif isinstance(payload, ToolStarted):
            names[payload.execution_id] = (payload.name, payload.call_id)
            tool_since_text = True
            info = {
                "id": payload.call_id,
                "name": payload.name,
                "args": payload.arguments,
                "ts": output.created_at.timestamp(),
            }
            event.trace.record("agent_tool_call", tool_name=info)
            if not emit_output:
                continue
            if streaming and (
                show_tool_use or event.requires_stream_break_on_tool_start
            ):
                yield MessageChain(chain=[], type="break")
            if event.get_platform_name() == "webchat":
                await event.send(
                    MessageChain(type="tool_call", chain=[Json(data=info)])
                )
            elif show_tool_use and not show_tool_call_result:
                await event.send(
                    MessageChain(type="tool_call").message(
                        translate("tool_call", locale, name=payload.name)
                    )
                )
        elif isinstance(payload, (ToolFinished, ToolRejected)):
            if isinstance(payload, ToolFinished):
                name, call_id = names.pop(
                    payload.execution_id, ("unknown", payload.call_id)
                )
            else:
                name, call_id = payload.name, payload.call_id
            text = "".join(
                part.text for part in payload.content if isinstance(part, PlainOutput)
            )
            if not text and payload.error:
                text = payload.error.message
            event.trace.record("agent_tool_result", tool_result=text)
            if not emit_output:
                continue
            if event.get_platform_name() == "webchat":
                await event.send(
                    MessageChain(
                        type="tool_call_result",
                        chain=[
                            Json(
                                data={
                                    "id": call_id,
                                    "result": text,
                                    "ts": output.created_at.timestamp(),
                                }
                            )
                        ],
                    )
                )
            elif show_tool_use and show_tool_call_result:
                await event.send(
                    MessageChain(type="tool_call").message(
                        translate("tool_call", locale, name=name)
                        + "\n"
                        + translate(
                            "tool_result", locale, result=_truncate_tool_result(text)
                        )
                    )
                )
        elif (
            emit_output
            and isinstance(payload, UsageUpdated)
            and event.get_platform_name() == "webchat"
        ):
            tokens = payload.usage.tokens
            metrics = payload.metrics
            await event.send(
                MessageChain(
                    type="agent_stats",
                    chain=[
                        Json(
                            data={
                                "token_usage": {
                                    "input_other": tokens.input_tokens
                                    - (tokens.cached_input_tokens or 0)
                                    if tokens.input_tokens is not None
                                    else None,
                                    "input_cached": tokens.cached_input_tokens,
                                    "output": tokens.output_tokens,
                                },
                                "current_context_tokens": payload.usage.context.tokens,
                                "duration": metrics.duration_ms / 1000
                                if metrics.duration_ms is not None
                                else None,
                                "time_to_first_token": metrics.first_token_ms / 1000
                                if metrics.first_token_ms is not None
                                else None,
                            }
                        )
                    ],
                )
            )


async def deliver_agent_turn(
    context: Context, turn: AgentTurn, event: AstrMessageEvent
) -> None:
    """Present SDK output through the existing decoration and response stages.

    Args:
        context: Host configuration and plugin services.
        turn: Independently executing turn whose output should be presented.
        event: Chat event carrying the target and delivery settings.
    """
    from astrbot.core.message.message_event_result import (
        MessageEventResult,
        ResultContentType,
    )
    from astrbot.core.pipeline.context import PipelineContext
    from astrbot.core.pipeline.respond.stage import RespondStage
    from astrbot.core.pipeline.result_decorate.stage import ResultDecorateStage
    from astrbot.core.pipeline.scheduler import PipelineScheduler

    config = context.get_config(umo=event.unified_msg_origin)
    manager = context._star_manager
    if manager is None:
        raise RuntimeError("Plugin manager is unavailable for agent output")
    pipeline = PipelineScheduler(
        PipelineContext(config, manager, event.get_platform_id())
    )
    # Input admission and execution are already owned by the service and runtime.
    pipeline.stages = [ResultDecorateStage(), RespondStage()]
    for stage in pipeline.stages:
        await stage.initialize(pipeline.ctx)
    settings = config.get("provider_settings", {})
    async for chain in present_turn(
        turn,
        event=event,
        streaming=False,
        show_tool_use=settings.get("show_tool_use_status", True),
        show_tool_call_result=settings.get("show_tool_call_result", False),
        show_reasoning=settings.get("display_reasoning_text", False),
        buffer_intermediate_messages=settings.get(
            "buffer_intermediate_messages", False
        ),
        context=context,
    ):
        if not chain.chain or event.is_stopped():
            continue
        event.set_result(
            MessageEventResult(
                chain=chain.chain, result_content_type=ResultContentType.LLM_RESULT
            )
        )
        try:
            await pipeline.execute(event)
        finally:
            event.clear_result()
