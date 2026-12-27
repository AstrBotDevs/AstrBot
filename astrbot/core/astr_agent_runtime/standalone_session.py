"""In-memory native sessions with explicit tools and no platform bindings."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncGenerator
from copy import deepcopy
from typing import TYPE_CHECKING, Self
from uuid import uuid4

from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.events import TurnResult, TurnStatus
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.input import FileInput, ImageInput, PlainInput
from astrbot.core.agent.message import dump_messages
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.runtime import AgentInput, AgentSession, AgentTurn
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.agent.tool_executor import BaseFunctionToolExecutor
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.provider.provider import Provider

from .execution import execute_native_loop

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


class _StandaloneToolExecutor(BaseFunctionToolExecutor[AgentInput]):
    @classmethod
    async def execute(
        cls, tool: FunctionTool, run_context: ContextWrapper[AgentInput], **tool_args
    ) -> AsyncGenerator[CallToolResult, None]:
        """Run an explicitly supplied tool without platform dispatch.

        Args:
            tool: Tool selected from the session's authorized set.
            run_context: The current input and working messages.
            **tool_args: Arguments supplied by the model.

        Yields:
            The tool response in the runner's native format.

        Raises:
            TypeError: If the tool requires a different calling convention.
        """
        call = tool.handler or tool.call
        async with asyncio.timeout(
            tool.execution_timeout or run_context.tool_call_timeout
        ):
            pending = call(run_context, **tool_args)
            if not inspect.isawaitable(pending):
                raise TypeError("Standalone tools must return an awaitable")
            result = await pending
        if isinstance(result, str):
            result = CallToolResult(content=[TextContent(type="text", text=result)])
        if not isinstance(result, CallToolResult):
            raise TypeError("Standalone tools must return text or CallToolResult")
        yield result


class StandaloneAgentSession(AgentSession):
    """A native conversation whose messages live only until close."""

    _provider: Provider
    _system_prompt: str
    _tools: list[FunctionTool]
    _max_steps: int
    _history: list[dict]

    @classmethod
    async def create(cls, context: Context, options: dict) -> Self:
        """Resolve the model and pin the caller's tool selection.

        Args:
            context: Host provider services.
            options: Optional provider_id, system_prompt, tools and max_steps.
                Only nonpersistent sessions are supported.

        Returns:
            A fresh session with no inherited chat state.

        Raises:
            ValueError: If a setting cannot be honored or the model is unavailable.
        """
        unknown = options.keys() - {
            "provider_id",
            "system_prompt",
            "tools",
            "max_steps",
            "persistent",
        }
        if unknown:
            raise ValueError(
                f"Unsupported standalone session options: {sorted(unknown)}"
            )
        if options.get("persistent", False) is not False:
            raise ValueError("Standalone sessions require persistent=False")
        prompt = options.get("system_prompt", "")
        if not isinstance(prompt, str):
            raise ValueError("system_prompt must be a string")
        steps = options.get("max_steps", 128)
        if type(steps) is not int or steps < 1:
            raise ValueError("max_steps must be a positive integer")
        tools = options.get("tools", [])
        if not isinstance(tools, (ToolSet, list)) or any(
            not isinstance(tool, FunctionTool) for tool in tools
        ):
            raise ValueError("tools must be a ToolSet or a list of function tools")
        if any(tool.is_background_task for tool in tools):
            raise ValueError("Standalone sessions do not support background tools")

        if "provider_id" in options:
            provider_id = options["provider_id"]
            if not isinstance(provider_id, str) or not provider_id.strip():
                raise ValueError("provider_id must be a nonempty string")
            provider = await context.provider_manager.get_provider_by_id(provider_id)
        else:
            provider = await context.get_using_provider_async()
        if not isinstance(provider, Provider):
            raise ValueError("Standalone chat provider is unavailable")

        session = cls(uuid4().hex)
        session._provider = provider
        session._system_prompt = prompt
        session._max_steps = steps
        session._tools = [tool for tool in tools if tool.active]
        session._history = []
        return session

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        """Run a fresh native loop over the last successful conversation.

        Args:
            turn: Explicit portable input for this execution.

        Returns:
            Final outcome after committing successful messages in memory.

        Raises:
            ValueError: If input is empty or contains unsupported file references.
        """
        content = turn.input.content
        if not content or any(isinstance(item, FileInput) for item in content):
            raise ValueError(
                "Standalone sessions require text or images and do not support files"
            )
        tools = ToolSet([tool for tool in self._tools if tool.active])
        request = ProviderRequest(
            session_id=self.id,
            prompt="\n".join(
                item.text for item in content if isinstance(item, PlainInput)
            ),
            image_urls=[
                item.source for item in content if isinstance(item, ImageInput)
            ],
            system_prompt=self._system_prompt,
            func_tool=tools if not tools.empty() else None,
            contexts=self._history,
        )
        runner = ToolLoopAgentRunner[AgentInput]()
        await runner.reset(
            provider=self._provider,
            request=request,
            run_context=ContextWrapper(context=turn.input),
            tool_executor=_StandaloneToolExecutor(),
            agent_hooks=BaseAgentRunHooks(),
            streaming=bool(turn.input.streaming),
        )
        result = await execute_native_loop(runner, turn, self._max_steps)
        if result.status == TurnStatus.COMPLETED:
            messages = runner.run_context.messages
            if messages and messages[0].role == "system":
                messages = messages[1:]
            self._history = dump_messages(
                [message for message in messages if not message._no_save]
            )
        return result

    async def history(self) -> list[dict]:
        """Read committed messages.

        Returns:
            A detached snapshot of the current in-memory conversation.
        """
        return deepcopy(self._history)

    async def close(self) -> None:
        """Stop pending work before dropping messages and authorized tools."""
        await super().close()
        self._history.clear()
        self._tools.clear()
        self._system_prompt = ""
