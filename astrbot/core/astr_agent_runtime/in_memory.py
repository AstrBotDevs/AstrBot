"""In-memory native sessions with explicit tools and no platform bindings."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Self

from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.input import FileInput, ImageInput, PlainInput
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.runtime import AgentInput, AgentTurn
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.agent.tool_executor import BaseFunctionToolExecutor
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.provider.provider import Provider

if TYPE_CHECKING:
    from astrbot.core.star.context import Context


class _SessionToolExecutor(BaseFunctionToolExecutor[AgentInput]):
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
                raise TypeError("Session tools must return an awaitable")
            result = await pending
        if isinstance(result, str):
            result = CallToolResult(content=[TextContent(type="text", text=result)])
        if not isinstance(result, CallToolResult):
            raise TypeError("Session tools must return text or CallToolResult")
        yield result


class InMemoryConversation:
    """A native conversation whose messages live only until close."""

    _provider: Provider
    _system_prompt: str
    _tools: list[FunctionTool]
    max_steps: int
    messages: list[dict]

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
                f"Unsupported in-memory session options: {sorted(unknown)}"
            )
        if options.get("persistent", False) is not False:
            raise ValueError("In-memory sessions require persistent=False")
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
            raise ValueError("In-memory sessions do not support background tools")

        if "provider_id" in options:
            provider_id = options["provider_id"]
            if not isinstance(provider_id, str) or not provider_id.strip():
                raise ValueError("provider_id must be a nonempty string")
            provider = await context.provider_manager.get_provider_by_id(provider_id)
        else:
            provider = await context.get_using_provider_async()
        if not isinstance(provider, Provider):
            raise ValueError("Chat provider is unavailable")

        session = cls()
        session._provider = provider
        session._system_prompt = prompt
        session.max_steps = steps
        session._tools = [tool for tool in tools if tool.active]
        session.messages = []
        return session

    async def prepare(self, turn: AgentTurn) -> ToolLoopAgentRunner[AgentInput]:
        """Build a native request over the last successful conversation.

        Args:
            turn: A missing tool selection inherits the session tools. An explicit
                selection can only narrow them, including disabling all tools.

        Returns:
            Runner containing only the explicitly supplied tools and input.

        Raises:
            ValueError: If input is empty or contains unsupported file references.
        """
        content = turn.input.content
        if not content or any(isinstance(item, FileInput) for item in content):
            raise ValueError(
                "In-memory sessions require text or images and do not support files"
            )
        allowed = turn.input.tools
        # A same-named tool from another registration cannot authorize a pinned one.
        tools = [
            tool
            for tool in self._tools
            if tool.active and (allowed is None or allowed.get_tool(tool.name) is tool)
        ]
        request = ProviderRequest(
            session_id=turn.session.id,
            prompt="\n".join(
                item.text for item in content if isinstance(item, PlainInput)
            ),
            image_urls=[
                item.source for item in content if isinstance(item, ImageInput)
            ],
            system_prompt=self._system_prompt,
            func_tool=ToolSet(tools) if tools else None,
            contexts=self.messages,
        )
        runner = ToolLoopAgentRunner[AgentInput]()
        await runner.reset(
            provider=self._provider,
            request=request,
            run_context=ContextWrapper(context=turn.input),
            tool_executor=_SessionToolExecutor(),
            agent_hooks=BaseAgentRunHooks(),
            streaming=bool(turn.input.streaming),
        )
        return runner
