from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing, contextmanager
from typing import TYPE_CHECKING, Any

from mcp.types import CallToolResult

from astrbot.core.agent.events import (
    AgentSessionRef,
    ReasoningDelta,
    RequestFinished,
    RequestStarted,
    RuntimeEventPayload,
    TextDelta,
    TurnResult,
    TurnStatus,
)
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.agent.tool_executor import BaseFunctionToolExecutor
from astrbot.core.agent_chat import ActiveChat, bind_chat_event
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.llm_stream import LLMStreamObservers
from astrbot.core.config.runtime import current_message_config
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.star.star_handler import EventType

if TYPE_CHECKING:
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.provider.entities import LLMResponse, ProviderRequest
    from astrbot.core.star.context import Context


class MainAgentHooks(BaseAgentRunHooks[AstrAgentContext]):
    """Lifecycle hooks for main-agent runs (plugin hooks are skipped for delegated subagents)."""

    def __init__(
        self,
        request: ProviderRequest | None = None,
        *,
        context_observer: ConversationHistoryObserver | None = None,
        stream_observers: LLMStreamObservers | None = None,
    ) -> None:
        """Bind hooks to the prepared native request when one is available.

        Args:
            request: Native request with conversation and tool settings.
            context_observer: Host observer for plugin context mutations.
            stream_observers: Third-party stream to drain before the final response.
        """
        self._request = request
        self._context_observer = context_observer
        self._stream_observers = stream_observers

    @staticmethod
    def _is_subagent(run_context: ContextWrapper[AstrAgentContext]) -> bool:
        return bool(getattr(run_context.context, "is_subagent", False))

    async def on_agent_begin(
        self, run_context: ContextWrapper[AstrAgentContext]
    ) -> None:
        if self._is_subagent(run_context):
            return
        if self._request is not None:
            from astrbot.core.astr_agent_runtime.main_agent import subagent

            conversation = self._request.conversation
            agent_session = getattr(run_context.context, "agent_session", None)
            conversation_id = (
                conversation.cid
                if conversation is not None
                else (agent_session.session_id if agent_session is not None else None)
            )
            await subagent.begin_main_agent(
                run_context,
                conversation_id=conversation_id,
                tools=self._request.func_tool,
            )
        await call_event_hook(
            run_context.context.event,
            EventType.OnAgentBeginEvent,
            run_context,
            context_observer=self._context_observer,
        )

    async def on_llm_request(
        self, run_context: ContextWrapper[AstrAgentContext], request: ProviderRequest
    ) -> bool:
        if self._is_subagent(run_context):
            return False
        return await call_event_hook(
            run_context.context.event,
            EventType.OnLLMRequestEvent,
            request,
            context_observer=self._context_observer,
        )

    async def on_llm_response(self, run_context, llm_response) -> None:
        if self._is_subagent(run_context):
            return
        if self._stream_observers is not None:
            await self._stream_observers.finish()
        if llm_response.reasoning_content:
            # we will use this in result_decorate stage to inject reasoning content to chain
            run_context.context.event.set_extra(
                "_llm_reasoning_content", llm_response.reasoning_content
            )

        await call_event_hook(
            run_context.context.event,
            EventType.OnLLMResponseEvent,
            llm_response,
            context_observer=self._context_observer,
        )

    async def on_agent_done(self, run_context, llm_response) -> None:
        if self._is_subagent(run_context):
            return
        await call_event_hook(
            run_context.context.event,
            EventType.OnAgentDoneEvent,
            run_context,
            llm_response,
            context_observer=self._context_observer,
        )

    async def on_tool_start(
        self,
        run_context: ContextWrapper[AstrAgentContext],
        tool: FunctionTool[Any],
        tool_args: dict | None,
    ) -> None:
        if self._is_subagent(run_context):
            return
        await call_event_hook(
            run_context.context.event,
            EventType.OnUsingLLMToolEvent,
            tool,
            tool_args,
            context_observer=self._context_observer,
        )

    async def on_tool_end(
        self,
        run_context: ContextWrapper[AstrAgentContext],
        tool: FunctionTool[Any],
        tool_args: dict | None,
        tool_result: CallToolResult | None,
    ) -> None:
        run_context.context.event.clear_result()
        if self._is_subagent(run_context):
            return
        await call_event_hook(
            run_context.context.event,
            EventType.OnLLMToolRespondEvent,
            tool,
            tool_args,
            tool_result,
            context_observer=self._context_observer,
        )


class EmptyAgentHooks(BaseAgentRunHooks[AstrAgentContext]):
    pass


class ChatCallbacks(BaseAgentRunHooks[None], BaseFunctionToolExecutor[None]):
    """Give legacy hooks and tools their shared Core context only during callbacks."""

    def __init__(
        self,
        context: AstrAgentContext,
        request: ProviderRequest | None = None,
        observer: ConversationHistoryObserver | None = None,
    ) -> None:
        self._host = ContextWrapper(context=context)
        self._stream: LLMStreamObservers | None = None
        self._message_config = current_message_config.get()
        self.last_response: LLMResponse | None = None
        self._hooks = MainAgentHooks(request, context_observer=observer)
        if observer is not None:
            observer.runtime_context = self._host

    @contextmanager
    def _activate(
        self, state: ContextWrapper[None]
    ) -> Iterator[ContextWrapper[AstrAgentContext]]:
        """Share the loop's working state without attaching the event to the loop.

        Args:
            state: Current messages, tools and terminal state.

        Yields:
            The same mutable wrapper across callbacks, including delegated tools.
        """
        host = self._host
        host.messages = state.messages
        host.tools = state.tools
        host.tool_call_timeout = state.tool_call_timeout
        host.run_end_reason = state.run_end_reason
        host.run_error = state.run_error
        # An external runtime starts in a clean context. Restore message overrides
        # only for the callback and keep the runtime's own context intact.
        token = current_message_config.set(self._message_config)
        try:
            with bind_chat_event(host.context.event):
                yield host
        finally:
            current_message_config.reset(token)
            # Hooks can replace the message list as well as mutate it in place.
            state.messages = host.messages
            state.tools = host.tools
            state.tool_call_timeout = host.tool_call_timeout
            state.run_end_reason = host.run_end_reason
            state.run_error = host.run_error

    async def on_agent_begin(self, run_context) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_agent_begin(host)

    async def on_llm_request(self, run_context, request) -> bool:
        with self._activate(run_context) as host:
            return await self._hooks.on_llm_request(host, request)

    async def on_stream_event(self, payload: RuntimeEventPayload) -> None:
        """Publish live model chunks only to the originating chat's observers.

        Args:
            payload: One event from the current native request.
        """
        if isinstance(payload, RequestStarted):
            if payload.streaming and not self._hooks._is_subagent(self._host):
                self._stream = LLMStreamObservers(self._host.context.event)
        elif self._stream is not None:
            if isinstance(payload, RequestFinished):
                await self._stream.finish(cancel=payload.status == TurnStatus.CANCELLED)
                self._stream = None
            elif self._stream.active:
                if isinstance(payload, TextDelta | ReasoningDelta):
                    with bind_chat_event(self._host.context.event):
                        await self._stream.publish(
                            payload.text,
                            reasoning=isinstance(payload, ReasoningDelta),
                            position=(payload.message_id, payload.part_index),
                        )
                else:
                    self._stream.flush()

    async def on_llm_response(self, run_context, llm_response) -> None:
        self.last_response = llm_response
        with self._activate(run_context) as host:
            await self._hooks.on_llm_response(host, llm_response)

    async def on_tool_start(self, run_context, tool, tool_args) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_tool_start(host, tool, tool_args)

    async def on_tool_end(self, run_context, tool, tool_args, tool_result) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_tool_end(host, tool, tool_args, tool_result)

    async def on_agent_done(self, run_context, llm_response) -> None:
        if self._stream is not None:
            await self._stream.finish(cancel=True)
            self._stream = None
        with self._activate(run_context) as host:
            await self._hooks.on_agent_done(host, llm_response)

    async def execute(
        self, tool, run_context, **tool_args
    ) -> AsyncGenerator[Any, None]:
        """Run one Core tool in its own iterator task and restore the callback scope.

        Args:
            tool: Authorized function selected by the loop.
            run_context: Current messages and available tools.
            **tool_args: Validated arguments for the tool.

        Yields:
            Progress and results from the existing in-process tool executor.
        """
        from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor

        with self._activate(run_context) as host:
            async with aclosing(
                FunctionToolExecutor.execute(tool, host, **tool_args)
            ) as results:
                async for result in results:
                    yield result


async def run_chat_with_hooks(
    chat: ActiveChat, context: Context, subagents: SubAgentService | None
) -> TurnResult:
    """Supply plugin lifecycle hooks for runtimes that own their model loop.

    Args:
        chat: Admitted chat with the source retained in Core.
        context: Core services exposed to plugin handlers.
        subagents: Delegation service available to this chat.

    Returns:
        The runtime result before output delivery.
    """
    turn = chat.turn
    session = turn.session
    callbacks = ChatCallbacks(
        AstrAgentContext(
            context=context,
            event=chat.event,
            permissions=turn.input.permissions,
            plugin_tools=turn.input.tools,
            plugin_skills=turn.input.skills,
            agent_session=AgentSessionRef(session.runtime_name, session.id),
            _subagents=subagents,
            send_to_user=chat.send_to_user,
            _output_chat=chat,
        )
    )
    state = ContextWrapper(context=None, tools=turn.input.tools)
    try:
        await callbacks.on_agent_begin(state)
        with turn.hooks._bind(callbacks, state):
            result = await chat.execute()
        if result.status == TurnStatus.FAILED:
            state.run_end_reason = "error"
            state.run_error = result.error.message if result.error else result.reason
        elif result.status == TurnStatus.CANCELLED:
            state.run_end_reason = "cancelled"
        elif result.reason == "max_steps":
            state.run_end_reason = "max_steps"
        else:
            state.run_end_reason = "completed"
        return result
    except asyncio.CancelledError:
        state.run_end_reason = "cancelled"
        raise
    except Exception as exc:
        state.run_end_reason = "error"
        state.run_error = str(exc) or type(exc).__name__
        raise
    finally:
        await callbacks.on_agent_done(state, callbacks.last_response)
