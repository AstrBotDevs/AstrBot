from typing import TYPE_CHECKING, Any

from mcp.types import CallToolResult

from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.star.star_handler import EventType

if TYPE_CHECKING:
    from astrbot.core.provider.entities import ProviderRequest


class MainAgentHooks(BaseAgentRunHooks[AstrAgentContext]):
    def __init__(
        self,
        request: "ProviderRequest | None" = None,
        *,
        context_observer: ConversationHistoryObserver | None = None,
    ) -> None:
        """Bind hooks to the prepared native request when one is available.

        Args:
            request: Native request with conversation and tool settings.
            context_observer: Host observer for plugin context mutations.
        """
        self._request = request
        self._context_observer = context_observer

    @staticmethod
    def _is_subagent(run_context: Any) -> bool:
        """Return True when the run belongs to a delegated subagent.

        Delegated subagents share the caller's mutable ``AstrMessageEvent``.
        Even when a construction path bypasses the runner-level
        ``EmptyAgentHooks`` wiring, the main-session hooks must never mutate
        that event or broadcast plugin lifecycle hooks on the subagent's behalf.

        Args:
            run_context: Native agent run context wrapper for the current turn.

        Returns:
            True if ``run_context.context.is_subagent`` is truthy; False otherwise.
        """
        context = getattr(run_context, "context", None)
        return bool(getattr(context, "is_subagent", False))

    async def on_agent_begin(
        self, run_context: ContextWrapper[AstrAgentContext]
    ) -> None:
        if self._is_subagent(run_context):
            return
        if self._request is not None:
            from astrbot.core.astr_agent_runtime.main_agent import subagent

            conversation = self._request.conversation
            await subagent.begin_main_agent(
                run_context,
                conversation_id=conversation.cid if conversation is not None else None,
                tools=self._request.func_tool,
            )
        await call_event_hook(
            run_context.context.event,
            EventType.OnAgentBeginEvent,
            run_context,
            context_observer=self._context_observer,
        )

    async def on_llm_response(self, run_context, llm_response) -> None:
        if self._is_subagent(run_context):
            return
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
        if self._is_subagent(run_context):
            return
        run_context.context.event.clear_result()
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
