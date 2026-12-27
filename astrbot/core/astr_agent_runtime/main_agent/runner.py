"""Wire Core services into a prepared model loop."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing, contextmanager
from typing import TYPE_CHECKING, Any

from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.tool_executor import BaseFunctionToolExecutor
from astrbot.core.agent_chat import bind_chat_event
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.hooks import MainAgentHooks
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.provider.provider import Provider

if TYPE_CHECKING:
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.star.context import Context


AgentRunner = ToolLoopAgentRunner[None]


class ChatCallbacks(BaseAgentRunHooks[None], BaseFunctionToolExecutor[None]):
    """Give legacy hooks and tools their shared Core context only during callbacks."""

    def __init__(
        self,
        context: AstrAgentContext,
        request: ProviderRequest,
        observer: ConversationHistoryObserver | None,
    ) -> None:
        self._host = ContextWrapper(context=context)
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
        try:
            with bind_chat_event(host.context.event):
                yield host
        finally:
            # Hooks can replace the message list as well as mutate it in place.
            state.messages = host.messages
            state.tools = host.tools
            state.tool_call_timeout = host.tool_call_timeout
            state.run_end_reason = host.run_end_reason
            state.run_error = host.run_error

    async def on_agent_begin(self, run_context) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_agent_begin(host)

    async def on_llm_response(self, run_context, llm_response) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_llm_response(host, llm_response)

    async def on_tool_start(self, run_context, tool, tool_args) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_tool_start(host, tool, tool_args)

    async def on_tool_end(self, run_context, tool, tool_args, tool_result) -> None:
        with self._activate(run_context) as host:
            await self._hooks.on_tool_end(host, tool, tool_args, tool_result)

    async def on_agent_done(self, run_context, llm_response) -> None:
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
        with self._activate(run_context) as host:
            async with aclosing(
                FunctionToolExecutor.execute(tool, host, **tool_args)
            ) as results:
                async for result in results:
                    yield result


async def create_native_runner(
    context: Context,
    provider: Provider,
    request: ProviderRequest,
    config: MainAgentBuildConfig,
    agent_context: AstrAgentContext,
    *,
    fallback_providers: list[Provider] | None = None,
    writer: ConversationEventWriter | None = None,
) -> ToolLoopAgentRunner[None]:
    """Initialize the native loop identically for main and delegated requests.

    Args:
        context: Host provider and tool services.
        provider: Selected model for this request.
        request: Prepared prompt, history and authorized tools.
        config: Effective execution settings for this session.
        agent_context: Current permissions, event and session identity.
        fallback_providers: Already-selected image-compatible fallbacks, if any.
        writer: Host-owned writer for this conversation, when bound.

    Returns:
        A runner ready for the shared native execution lifecycle.

    Raises:
        ValueError: If the configured compression model is unavailable.
    """
    from astrbot.core.astr_agent_runtime.main_agent import providers
    from astrbot.core.utils.astrbot_path import get_astrbot_system_tmp_path
    from astrbot.core.utils.llm_metadata import LLM_METADATAS
    from astrbot.core.utils.media_utils import model_image_max_size

    def _resolve_max_context_tokens(candidate: Provider) -> int:
        model_info = LLM_METADATAS.get(candidate.get_model())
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
    callbacks = ChatCallbacks(agent_context, request, context_observer)
    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(
            context=None, tool_call_timeout=config.tool_call_timeout
        ),
        tool_executor=callbacks,
        agent_hooks=callbacks,
        tool_image_max_size=model_image_max_size(config.provider_settings),
        conversation_event_sink=writer.consume if writer else None,
        streaming=config.streaming_response,
        max_context_tokens=max_context_tokens,
        llm_compress_instruction=config.llm_compress_instruction,
        llm_compress_keep_recent_ratio=config.llm_compress_keep_recent_ratio,
        llm_compress_provider=compression_provider,
        tool_schema_mode=config.tool_schema_mode,
        fallback_providers=resolved_fallbacks,
        fallback_context_limits=fallback_context_limits,
        request_max_retries=config.request_max_retries,
        tool_result_overflow_dir=get_astrbot_system_tmp_path() if read_tool else None,
        read_tool=read_tool,
    )
    return runner
