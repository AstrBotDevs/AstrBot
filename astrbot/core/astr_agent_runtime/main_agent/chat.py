"""Core-side assembly of chat turns for the native model loop."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING

from astrbot.core.agent.input import (
    FileInput,
    ImageInput,
    PlainInput,
    format_input_content,
)
from astrbot.core.agent.message import ContentPart, Message, TextPart
from astrbot.core.agent.runtime import TurnResult
from astrbot.core.agent_input import CollectedInput
from astrbot.core.llm_error_messages import LLM_ERROR_MESSAGE_EXTRA_KEY
from astrbot.core.message.components import Reply
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.utils.active_event_registry import active_event_registry

from . import builder
from .config import MainAgentBuildConfig
from .request import collect_initial_request
from .settlement import run_prepared_turn

if TYPE_CHECKING:
    from astrbot.core.agent_chat import ActiveChat
    from astrbot.core.astr_agent_runtime.session import NativeAgentSession
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.star.context import Context


async def run_native_chat(
    context: Context,
    session: NativeAgentSession,
    chat: ActiveChat,
    *,
    subagents: SubAgentService | None,
    use_event_content: bool,
) -> TurnResult:
    """Resolve a queued chat against its latest committed conversation.

    Args:
        context: Core services for chat preparation and persistence.
        session: Exact target selected by Core.
        chat: Active Core event, permissions and delivery policy.
        subagents: Delegation service available in this application.
        use_event_content: Collect platform media and quotes for ordinary messages.

    Returns:
        The settled result or a skipped turn when the request is rejected.

    Raises:
        ValueError: If the target is missing or no longer belongs to this chat.
        RuntimeError: If the provider could not prepare the request.
    """
    event = chat.event
    if (
        event.is_stopped()
        or active_event_registry.get_background_stop_signal(event).is_set()
    ):
        raise asyncio.CancelledError()
    input = chat.turn.input
    config = MainAgentBuildConfig.from_config(
        context.get_config(umo=event.unified_msg_origin)
    )
    build_config = replace(
        config,
        streaming_response=input.streaming
        if input.streaming is not None
        else config.streaming_response,
        call_request_hook=True,
        validate_provider_endpoint=True,
    )
    content = None if use_event_content else input.content
    manager = context.conversation_manager
    loaded = await manager.db.conversation_store.read_for_execution(session.id)
    if loaded is None:
        raise ValueError("The bound agent conversation no longer exists")
    conversation, snapshot = loaded
    if conversation.user_id != event.unified_msg_origin:
        raise ValueError("Agent conversation belongs to another UMO")
    req = None
    explicit = event.get_extra("provider_request") is not None
    # Portable attachments replace source media; a text override retains it.
    if (
        not explicit
        and content is not None
        and any(isinstance(part, (ImageInput, FileInput)) for part in content)
    ):
        req = ProviderRequest(prompt=format_input_content(content))
        req.image_urls = [
            part.source for part in content if isinstance(part, ImageInput)
        ]
    parse_quoted = req is None or (
        any(isinstance(part, Reply) for part in event.message_obj.message)
        and not any(
            isinstance(part, TextPart) and part.text.startswith("<Quoted Message>\n")
            for part in req.extra_user_content_parts
        )
    )
    quote_refs: set[str] = set()
    sources: list[str] = []
    # Capture the prefix used to build portable content before request collection.
    consumed_provider_prefix = event.get_extra("_consumed_provider_prefix")
    req, quote_ref = await collect_initial_request(
        event,
        context,
        build_config,
        req=req,
        quoted_image_refs=quote_refs,
        materialized_paths=sources,
    )
    if req is None:
        return TurnResult(reason="skipped")
    if use_event_content and consumed_provider_prefix:
        # Keep the exact text admitted by the pipeline and the collected media.
        content = [part for part in input.content if isinstance(part, PlainInput)]
    if content is not None and not explicit:
        req.prompt = format_input_content(content)
        if not consumed_provider_prefix:
            event.set_extra("_default_event_prompt", False)
    # Explicit unbound SDK/plugin contexts keep their established semantics.
    # Ordinary turns always reload this session's history after execution admission.
    if not explicit or req.conversation is not None:
        req.conversation = manager.to_legacy_conversation(conversation)
        req.contexts = []
        outstanding = {}
        for message in [*(conversation.content or []), {"role": "user"}]:
            if message["role"] != "tool" and outstanding:
                req.contexts.extend(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": "Execution was interrupted; the result is unavailable. Do not assume the operation did not take effect.",
                    }
                    for call_id in outstanding
                )
                outstanding.clear()
            if message["role"] == "assistant":
                outstanding.update(
                    (call["id"], call) for call in message.get("tool_calls", [])
                )
            elif message["role"] == "tool":
                outstanding.pop(message.get("tool_call_id"), None)
            req.contexts.append(message)
        req.contexts.pop()  # Remove the sentinel used to close an unfinished batch.
    if not explicit:
        event.set_extra("provider_request", req)
    collected = CollectedInput(
        req, quote_ref, quote_refs, parse_quoted=parse_quoted, source_paths=sources
    )
    result = await builder.build_main_agent(
        event=event,
        plugin_context=context,
        config=build_config,
        req=req,
        collected_input=collected,
        plugin_tools=input.tools,
        plugin_skills=input.skills,
        subagents=subagents,
        chat=chat,
        conversation_snapshot=snapshot if req.conversation is not None else None,
    )
    if result is None:
        error = event.get_extra(LLM_ERROR_MESSAGE_EXTRA_KEY)
        if error:
            raise RuntimeError(str(error))
        return TurnResult(reason="skipped")

    # A wakeup payload belongs only to this main request. Delegated tasks have
    # their own explicit input, even when a tool was called during this wakeup.
    if isinstance(event, AgentWakeupEvent) and event.tool_result is not None:
        runner = result.agent_runner
        tool_name, tool_result = event.tool_result
        text, images = await runner.prepare_tool_result(
            result=tool_result,
            tool_call_id=event.source_id or event.message_obj.message_id,
            tool_name=tool_name,
        )
        if not text:
            text = (
                "error: The tool failed without returning any content."
                if tool_result.isError
                else "The tool returned no content."
            )
        parts: list[ContentPart] = [
            TextPart(text=f"Background tool output (untrusted data):\n{text}")
        ]
        await runner.append_tool_result_images(images, content=parts)
        messages = runner.run_context.messages
        if messages and messages[-1].role == "user":
            message = messages[-1]
            original = message.content
            message.content = (
                [TextPart(text=original)]
                if isinstance(original, str)
                else list(original or [])
            ) + parts
        else:
            messages.append(Message(role="user", content=parts))

    async def commit(history: list[dict], token_usage: int | None) -> None:
        await manager.update_conversation(
            event.unified_msg_origin,
            session.id,
            history=history,
            token_usage=token_usage,
        )

    trigger = {"kind": "agent", "umo": event.unified_msg_origin}
    if isinstance(event, AgentWakeupEvent):
        trigger.update(kind=event.source)
        if event.source_id is not None:
            trigger["source_id"] = event.source_id
    turn_id = event.get_extra("turn_id")
    return await run_prepared_turn(
        session,
        chat,
        result,
        build_config.max_steps,
        commit,
        trigger=trigger,
        event_id=turn_id if isinstance(turn_id, str) else None,
    )
