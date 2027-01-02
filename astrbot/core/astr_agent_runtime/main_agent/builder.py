"""The single entry point for building a ready-to-run main agent."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.events import AgentSessionRef
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.tool import ToolSet
from astrbot.core.agent_input import CollectedInput
from astrbot.core.astr_agent_runtime.context import (
    AstrAgentContext,
)
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from astrbot.core.astr_agent_runtime.main_agent.providers import decoded_blocked
from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
from astrbot.core.astr_agent_runtime.tools.message_tools import (
    GetGroupMessageHistoryTool,
    SendMessageToUserTool,
)
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.llm_error_messages import LLM_ERROR_MESSAGE_EXTRA_KEY
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType
from astrbot.core.provider import Provider
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.skills.skill_manager import SkillInfo
from astrbot.core.star import agent_capabilities as plugins
from astrbot.core.star.context import Context
from astrbot.core.star.star_handler import EventType
from astrbot.core.utils.image_input import prepare_request_images

from . import (
    computer_use,
    knowledge_base,
    persona,
    providers,
    request,
    subagent,
    web_search,
    workspace,
)
from .config import MainAgentBuildConfig

if TYPE_CHECKING:
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.agent_chat import ActiveChat
    from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
    from astrbot.core.db.conversation import ConversationSnapshot

TOOL_CALL_PROMPT_SKILLS_LIKE_MODE = (
    "<tool_use_instructions>\n"
    "You MUST NOT return an empty response, especially after invoking a tool."
    " Before calling any tool, provide a brief explanatory message to the user stating the purpose of the tool call."
    " Tool schemas are provided in two stages: first only name and description; "
    "if you decide to use a tool, the full parameter schema will be provided in "
    "a follow-up step. Do not guess arguments before you see the schema."
    " After the tool call is completed, you must briefly summarize the results returned by the tool for the user."
    " Keep the role-play and style consistent throughout the conversation."
    "\n</tool_use_instructions>"
)

LIVE_MODE_SYSTEM_PROMPT = (
    "<live_mode_instructions>\n"
    "You are in a real-time conversation. "
    "Speak like a real person, casual and natural. "
    "Keep replies short, one thought at a time. "
    "No templates, no lists, no formatting. "
    "No parentheses, quotes, or markdown. "
    "It is okay to pause, hesitate, or speak in fragments. "
    "Respond to tone and emotion. "
    "Simple questions get simple answers. "
    "Sound like a real conversation, not a Q&A system."
    "\n</live_mode_instructions>"
)


@dataclass(slots=True)
class MainAgentBuildResult:
    """An initialized main agent together with its prepared request and provider."""

    agent_runner: ToolLoopAgentRunner[None]
    provider_request: ProviderRequest
    provider: Provider
    conversation_events: "ConversationEventWriter | None" = None


async def build_main_agent(
    *,
    event: AstrMessageEvent,
    plugin_context: Context,
    config: MainAgentBuildConfig,
    provider: Provider | None = None,
    req: ProviderRequest | None = None,
    collected_input: CollectedInput | None = None,
    plugin_tools: ToolSet | None = None,
    plugin_skills: list[SkillInfo] | None = None,
    subagents: "SubAgentService | None" = None,
    chat: "ActiveChat | None" = None,
    conversation_snapshot: "ConversationSnapshot | None" = None,
) -> MainAgentBuildResult | None:
    """Build a main agent through the same ordered stages for every trigger.

    Args:
        event: Triggering event, including session identity and permissions.
        plugin_context: Provider, conversation, persona, and tool services.
        config: Resolved session settings.
        provider: Explicit model, or None to select the session's model.
        req: Explicit request, or None to collect input from the event.
        collected_input: Core-collected input and temporary media ownership.
        plugin_tools: Core-authorized plugin tools, or None for legacy lookup.
        plugin_skills: Core-authorized plugin skills, or None for legacy lookup.
        subagents: Host service for delegated work, if available.
        chat: Core-owned policy for callbacks made on behalf of this turn.
        conversation_snapshot: Committed history already loaded by the session.

    Returns:
        An initialized runner with its request and provider, or None when the
        provider/input is unavailable, validation fails, or a hook stops the run.
    """
    # Resolve the model and prepare content before composing capabilities.
    provider = provider or await providers.select_chat_provider(event, plugin_context)
    if provider is None:
        logger.info("No chat provider is available; skipping the request.")
        if not event.get_extra(LLM_ERROR_MESSAGE_EXTRA_KEY):
            providers.set_llm_error_message(event, "noProvider")
        return None
    prepared = await request.prepare_request(
        event, plugin_context, config, provider, req, collected_input
    )
    if prepared is None:
        return None
    req = prepared.request

    # Seed caller capabilities before persona selection.
    if config.enable_message_delivery:
        if req.func_tool is None:
            req.func_tool = ToolSet()
        req.func_tool.add_tool(SendMessageToUserTool())
    await persona.apply_persona(
        req,
        config.provider_settings,
        plugin_context,
        event,
        plugin_tools=plugin_tools,
        plugin_skills=plugin_skills,
    )

    # Add session context before capability instructions.
    from astrbot.core.agent_permissions import AgentPermissions
    from astrbot.core.computer.policy import workspace_access

    permissions = (
        chat.turn.input.permissions if chat else AgentPermissions.from_event(event)
    )
    if (
        config.computer_use_runtime != "sandbox"
        and workspace_access(config.provider_settings, permissions.role) != "off"
    ):
        await workspace.apply_workspace_instructions(event, req, plugin_context)
    await knowledge_base.apply_knowledge_base(event, req, plugin_context, config)

    # Session plugin filtering precedes builtins, which have their own settings.
    if req.func_tool is not None:
        req.func_tool = plugins.filter_tools(event, req.func_tool)
    search_instructions = web_search.apply_web_search(
        req, config.provider_settings, event
    )
    if config.llm_safety_mode:
        persona.apply_safety_instructions(config, req)
    agent_context = AstrAgentContext(
        context=plugin_context,
        event=event,
        plugin_tools=plugin_tools,
        plugin_skills=plugin_skills,
        _subagents=subagents,
        permissions=chat.turn.input.permissions if chat else None,
        agent_session=AgentSessionRef("astrbot", chat.turn.session.id)
        if chat
        else None,
        send_to_user=chat.send_to_user if chat else True,
        _output_chat=chat,
        execution=chat.turn.context if chat else None,
    )
    await computer_use.apply_computer_use(req, plugin_context, config, agent_context)

    runtime_tool_types = []
    if config.add_cron_tools:
        runtime_tool_types.append(FutureTaskTool)
    if event.platform_meta.support_proactive_message:
        runtime_tool_types.append(SendMessageToUserTool)
    if (
        event.get_message_type() == MessageType.GROUP_MESSAGE
        and config.group_message_history_enabled
    ):
        runtime_tool_types.append(GetGroupMessageHistoryTool)
    if runtime_tool_types:
        if req.func_tool is None:
            req.func_tool = ToolSet()
        for tool_type in runtime_tool_types:
            req.func_tool.add_tool(tool_type())

    if not await subagent.apply_subagents(
        req, plugin_context, event, service=subagents
    ):
        return None

    # Final instructions describe the assembled capabilities and output mode.
    if (
        req.func_tool
        and req.func_tool.tools
        and config.tool_schema_mode == "skills_like"
    ):
        req._set_core_section(
            "tool_instructions", f"\n{TOOL_CALL_PROMPT_SKILLS_LIKE_MODE}\n"
        )
    if event.get_extra("action_type") == "live":
        req._set_core_section("live_mode", f"\n{LIVE_MODE_SYSTEM_PROMPT}\n")
    req._set_core_section("web_search", search_instructions)

    # Final model selection happens after captioning, so only remaining images count.
    fallbacks = providers.resolve_fallback_providers(
        provider, plugin_context, config.fallback_provider_ids
    )
    selected_provider = providers.select_image_provider(provider, req, fallbacks)
    if selected_provider is not provider:
        provider = selected_provider
        req.model = None
        fallbacks = [item for item in fallbacks if item is not provider]
    req.provider_id = provider.provider_config.get("id")
    req._provider_id_override = None
    await prepare_request_images(
        req,
        event,
        max_size=prepared.image_max_size,
        prepared=prepared.images,
        captioned_refs=prepared.captioned_refs,
        supports_image=providers.supports_modality(provider, "image"),
    )

    # Endpoint validation is independent of plugin hook dispatch.
    if config.validate_provider_endpoint:
        api_base = provider.provider_config.get("api_base", "")
        if any(host in api_base for host in decoded_blocked):
            providers.set_llm_error_message(event, "blockedProvider", api_base=api_base)
            logger.error(
                "Provider API base %s was blocked for security reasons", api_base
            )
            return None
    writer = None
    manager = plugin_context.conversation_manager
    if req.conversation is not None and isinstance(manager, ConversationManager):
        writer = await manager.create_event_writer(
            req.conversation.cid,
            unified_msg_origin=event.unified_msg_origin,
            expected_revision=req.conversation.revision,
            snapshot=conversation_snapshot,
            link_display=event.get_platform_name() == "webchat",
        )
    history_prefix_length = len(req.contexts or ())
    if config.call_request_hook:
        if await call_event_hook(
            event,
            EventType.OnLLMRequestEvent,
            req,
            context_observer=ConversationHistoryObserver(writer, req)
            if writer
            else None,
        ):
            return None
        if req._provider_id_override is not None:
            # Registry entries and input may have changed in subsequent hooks.
            try:
                provider = providers.validate_request_provider(
                    plugin_context.get_provider_by_id(req._provider_id_override), req
                )
            except ValueError as exc:
                providers.set_llm_error_message(event, "requestFailed", detail=str(exc))
                logger.error("Cannot apply request provider override: %s", exc)
                return None
            req.provider_id = req._provider_id_override
            fallbacks = providers.resolve_fallback_providers(
                provider, plugin_context, config.fallback_provider_ids
            )
        # Hooks may add images; preserve the cache from input preparation.
        await prepare_request_images(
            req,
            event,
            max_size=prepared.image_max_size,
            prepared=prepared.images,
            supports_image=providers.supports_modality(provider, "image"),
        )

    from .runner import create_native_runner

    agent_runner = await create_native_runner(
        plugin_context,
        provider,
        req,
        config,
        agent_context,
        fallback_providers=fallbacks,
        history_prefix_length=history_prefix_length,
        writer=writer,
    )
    return MainAgentBuildResult(
        agent_runner=agent_runner,
        provider_request=req,
        provider=provider,
        conversation_events=writer,
    )
