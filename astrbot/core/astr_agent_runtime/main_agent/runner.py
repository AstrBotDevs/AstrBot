"""Wire Core services into a prepared model loop."""

from __future__ import annotations

from typing import TYPE_CHECKING

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.hooks import ChatCallbacks

if TYPE_CHECKING:
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.provider.provider import Provider
    from astrbot.core.star.context import Context


AgentRunner = ToolLoopAgentRunner[None]


async def create_native_runner(
    context: Context,
    provider: Provider,
    request: ProviderRequest,
    config: MainAgentBuildConfig,
    agent_context: AstrAgentContext,
    *,
    fallback_providers: list[Provider] | None = None,
    history_prefix_length: int | None = None,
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
        history_prefix_length: History count before request hooks appended messages.
        writer: Host-owned writer for this conversation, when bound.

    Returns:
        A runner ready for the shared native execution lifecycle.

    Raises:
        ValueError: If the configured compression model is unavailable.
    """
    from astrbot.core.astr_agent_runtime.main_agent import providers
    from astrbot.core.utils.astrbot_path import get_astrbot_system_tmp_path
    from astrbot.core.utils.media_utils import model_image_max_size

    fallback_limit = config.fallback_max_context_tokens
    max_context_tokens = providers.resolve_context_limit(
        provider, fallback_limit, request.model
    )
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
            fallback_context_limits.setdefault(
                fb_id, providers.resolve_context_limit(fb, fallback_limit)
            )
    runner = AgentRunner()
    read_tool = (
        request.func_tool.get_tool("astrbot_file_read_tool")
        if request.func_tool
        else None
    )
    compression_provider, compression_model = providers.resolve_compression_provider(
        context, provider, config.llm_compress_provider_id, request.model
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
        conversation_writer=writer,
        streaming=config.streaming_response,
        max_context_tokens=max_context_tokens,
        llm_compress_instruction=config.llm_compress_instruction,
        llm_compress_keep_recent_ratio=config.llm_compress_keep_recent_ratio,
        llm_compress_provider=compression_provider,
        llm_compress_model=compression_model,
        tool_schema_mode=config.tool_schema_mode,
        fallback_providers=resolved_fallbacks,
        fallback_context_limits=fallback_context_limits,
        history_prefix_length=history_prefix_length,
        request_max_retries=config.request_max_retries,
        tool_result_overflow_dir=get_astrbot_system_tmp_path() if read_tool else None,
        read_tool=read_tool,
    )
    return runner
