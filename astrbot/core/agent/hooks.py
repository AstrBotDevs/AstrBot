from collections.abc import Iterator
from contextlib import contextmanager
from typing import Generic

import mcp

from astrbot.core.agent.events import RuntimeEventPayload
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.provider.entities import LLMResponse, ProviderRequest

from .run_context import ContextWrapper, TContext


class BaseAgentRunHooks(Generic[TContext]):
    async def on_agent_begin(self, run_context: ContextWrapper[TContext]) -> None: ...
    async def on_llm_request(
        self, run_context: ContextWrapper[TContext], request: ProviderRequest
    ) -> bool:
        """Return whether the host stopped the request.

        Args:
            run_context: Context associated with this request.
            request: Mutable request before submission to a model.

        Returns:
            True if execution should skip this request.
        """
        return False

    async def on_stream_event(self, payload: RuntimeEventPayload) -> None:
        """Observe one live event in the native model stream.

        Args:
            payload: Model or tool event before publication to turn readers.
        """

    async def on_llm_response(
        self,
        run_context: ContextWrapper[TContext],
        llm_response: LLMResponse,
    ) -> None:
        """Handle a final model reply independently from execution cleanup.

        Args:
            run_context: Context associated with the response.
            llm_response: Final model response, available before delivery.
        """

    async def on_tool_start(
        self,
        run_context: ContextWrapper[TContext],
        tool: FunctionTool,
        tool_args: dict | None,
    ) -> None: ...
    async def on_tool_end(
        self,
        run_context: ContextWrapper[TContext],
        tool: FunctionTool,
        tool_args: dict | None,
        tool_result: mcp.types.CallToolResult | None,
    ) -> None: ...
    async def on_agent_done(
        self,
        run_context: ContextWrapper[TContext],
        llm_response: LLMResponse | None,
    ) -> None:
        """Handle execution exit, including failures and cancellation.

        Args:
            run_context: Context with run_end_reason and any run_error populated
                by the built-in tool-loop runner.
            llm_response: Final response, or None if execution produced none.
        """


class AgentTurnHooks:
    """Optional plugin callbacks for runtimes running inside a Core chat.

    Core manages the agent lifecycle. Runtimes invoke these callbacks at their
    model and tool boundaries. Calls outside the execution scope are inert.
    """

    def __init__(self) -> None:
        self._binding: tuple[BaseAgentRunHooks[None], ContextWrapper[None]] | None = (
            None
        )

    @contextmanager
    def _bind(
        self, callbacks: BaseAgentRunHooks[None], state: ContextWrapper[None]
    ) -> Iterator[None]:
        """Limit host callbacks to the lifetime of one execution.

        Args:
            callbacks: Hook implementations supplied by Core.
            state: Working state shared with the model loop.

        Yields:
            Execution with the callbacks available, even across task boundaries.
        """
        self._binding = callbacks, state
        try:
            yield
        finally:
            self._binding = None

    async def on_llm_request(self, request: ProviderRequest) -> bool:
        """Apply plugin edits before calling the model.

        Args:
            request: Request that will be sent to the provider.

        Returns:
            True if a plugin stopped the request. Skip the model call in this case.
        """
        if self._binding is None:
            return False
        callbacks, state = self._binding
        return await callbacks.on_llm_request(state, request)

    async def on_llm_response(self, response: LLMResponse) -> None:
        """Apply plugin edits before reporting the final reply.

        Args:
            response: Mutable model reply.
        """
        if self._binding is not None:
            callbacks, state = self._binding
            await callbacks.on_llm_response(state, response)

    async def on_tool_start(self, tool: FunctionTool, tool_args: dict | None) -> None:
        """Notify plugins before calling an authorized tool.

        Args:
            tool: Selected tool.
            tool_args: Arguments for this call.
        """
        if self._binding is not None:
            callbacks, state = self._binding
            await callbacks.on_tool_start(state, tool, tool_args)

    async def on_tool_end(
        self,
        tool: FunctionTool,
        tool_args: dict | None,
        tool_result: mcp.types.CallToolResult | None,
    ) -> None:
        """Notify plugins after a tool call.

        Args:
            tool: Executed tool.
            tool_args: Arguments for this call.
            tool_result: Tool output, if any.
        """
        if self._binding is not None:
            callbacks, state = self._binding
            await callbacks.on_tool_end(state, tool, tool_args, tool_result)
