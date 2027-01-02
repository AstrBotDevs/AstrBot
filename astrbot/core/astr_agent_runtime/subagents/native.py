"""Host-side preparation and settlement of private child requests."""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import TYPE_CHECKING

from astrbot.core.agent.input import ImageInput, InputComponent, format_input_content
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.message import (
    ContentPart,
    ImageURLPart,
    Message,
    TextPart,
    dump_messages,
    load_messages,
)
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import AgentSessionRef, TurnResult, TurnStatus
from astrbot.core.agent.tool import ToolSet
from astrbot.core.agent_chat import bind_chat_event
from astrbot.core.astr_agent_runtime.delegated_session import (
    DelegatedAgentSession,
    NativeConversation,
)
from astrbot.core.astr_agent_runtime.main_agent.builder import MainAgentBuildResult
from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
from astrbot.core.astr_agent_runtime.main_agent.persona import (
    apply_safety_instructions,
    apply_skills,
)
from astrbot.core.astr_agent_runtime.main_agent.runner import create_native_runner
from astrbot.core.astr_agent_runtime.main_agent.settlement import run_prepared_turn
from astrbot.core.astr_agent_runtime.subagents.caller import AgentCaller
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool
from astrbot.core.db.po import Conversation
from astrbot.core.provider import Provider
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.resource_settings import resolve_tools, tool_ref
from astrbot.core.star.star import star_map
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.image_ref_utils import normalize_external_image_url

if TYPE_CHECKING:
    from astrbot.core.agent_chat import ActiveChat

    from .service import SubAgentService


async def open_native_child(
    service: SubAgentService,
    caller: AgentCaller,
    *,
    session_id: str | None = None,
    initial_config: dict | None = None,
) -> DelegatedAgentSession:
    """Check ownership before opening or reusing a private native conversation.

    Args:
        service: Host registry for ownership and expert configuration.
        caller: Current owner of the requested child.
        session_id: Existing child identity, or None for a new worker.
        initial_config: Initial overrides applied only when creating a worker.

    Returns:
        A native session whose settings stay fixed until it is closed.

    Raises:
        ValueError: If ownership, profile or provider validation fails.
    """
    runtime = service.runtimes["astrbot"]
    owner = caller.scope.umo
    record = None
    if session_id is not None:
        record = service.store.find_native_conversation(owner, session_id)
        if record is None or record.scope != caller.scope:
            raise ValueError(
                "Child conversation is missing or belongs to another UMO or principal"
            )
    with bind_chat_event(None):
        session = await runtime.open_session(
            session_id=session_id, options={"profile": "subagent"}
        )
    if not isinstance(session, DelegatedAgentSession):
        raise ValueError("Expected a native child session")
    if session_id is not None and session.id != session_id:
        raise ValueError("Agent runtime returned a different session")
    if session.conversation is not None:
        return session
    try:
        overrides = initial_config or {}
        history = []
        token_usage = 0
        if record is not None:
            loaded = await session.store.read_for_execution(session.id)
            if loaded is None or loaded[0].user_id != owner:
                raise ValueError("Child conversation is inaccessible")
            stored, _ = loaded
            history = load_messages(stored.content or [])
            token_usage = stored.token_usage
            config_id = record.options.get("config_id")
            if config_id is not None:
                selected = await service.agent_configs.get(config_id)
                if not selected.enabled or selected.runtime != "astrbot":
                    raise ValueError(
                        f"Native agent configuration is unavailable: {config_id}"
                    )
                overrides = selected.config
        overrides = runtime.normalize_config(overrides, delegated=True)
        config = runtime.normalize_config(
            caller.context.get_config(umo=caller.scope.umo)
            .get("agent", {})
            .get("config", {})
        )
        explicit_persona_id = overrides["persona"]["persona_id"]
        if explicit_persona_id:
            config["persona"]["persona_id"] = explicit_persona_id
        elif isinstance(
            resolved_persona_id := caller.event.get_extra("_trace_persona_id"), str
        ):
            config["persona"]["persona_id"] = resolved_persona_id
        if overrides["model"]["provider_id"]:
            config["model"]["provider_id"] = overrides["model"]["provider_id"]
        persona_config = config["persona"]
        instructions = (
            persona_config.get("system_prompt")
            or "Complete the delegated task. Follow its constraints and return a concise result with evidence and unresolved limitations."
        )
        tools = persona_config.get("tools")
        dialogs = []
        skills = persona_config.get("skills")
        persona_id = persona_config.get("persona_id")
        if persona_id:
            persona = caller.context.persona_manager.get_persona_v3_by_id(persona_id)
            if persona is None and explicit_persona_id:
                raise ValueError(f"Agent persona is unavailable: {persona_id}")
            if persona is not None:
                instructions = str(persona.get("prompt", "")).strip() or instructions
                tools = persona.get("tools")
                dialogs = persona.get("_begin_dialogs_processed") or []
                skills = persona.get("skills")
        provider_id = overrides["model"]["provider_id"]
        if tools is not None and not isinstance(tools, list):
            tools = []
        provider_id = provider_id or await caller.context.get_current_chat_provider_id(
            caller.scope.umo
        )
        config["model"]["provider_id"] = provider_id
        available = [
            provider.provider_config["id"]
            for provider in caller.context.get_all_providers()
        ]
        if provider_id not in available:
            raise ValueError(
                f"Unknown or unavailable chat provider: {provider_id}. Available chat provider IDs: {available}"
            )
        session.conversation = NativeConversation(
            conversation_id=session.id,
            provider_id=provider_id,
            instructions=instructions,
            tools=tools,
            skills=skills,
            runtime_config=config,
            messages=history,
            token_usage=token_usage,
            initial_dialogs=load_messages(
                [
                    {**item.model_dump(), "_no_save": item._no_save}
                    if isinstance(item, Message)
                    else copy.deepcopy(item)
                    for item in dialogs
                ]
            ),
        )
        return session
    except BaseException:
        await session.close()
        raise


async def native_user_message(
    caller: AgentCaller, content: list[InputComponent], *, follow_up: bool
) -> Message:
    """Convert explicit input once into a portable native model message.

    Args:
        caller: Current owner and workspace permissions.
        content: Validated message components.
        follow_up: Preserve attachment labels and report missing images on later turns.

    Returns:
        One user message, preserving component order and capturing image bytes.
    """

    if follow_up and not any(isinstance(item, ImageInput) for item in content):
        return Message(role="user", content=format_input_content(content))

    parts: list[ContentPart] = []
    downloaded_paths: list[str] = []
    try:
        for item in content:
            if isinstance(item, ImageInput):
                if follow_up and item.text:
                    parts.append(TextPart(text=item.text))
                if item.path is not None:
                    resolver = SendMessageToUserTool()
                    try:
                        (
                            reference,
                            downloaded,
                        ) = await resolver._resolve_path_from_sandbox(
                            ContextWrapper(context=caller.agent_context),
                            item.path,
                            component_type="image",
                        )
                    except FileNotFoundError:
                        if not follow_up:
                            raise
                        parts.append(TextPart(text="[Image unavailable]"))
                        continue
                    if downloaded:
                        downloaded_paths.append(reference)
                else:
                    normalized_url = normalize_external_image_url(item.source)
                    if normalized_url is None:
                        raise ValueError(
                            "Image url must be an http://, https://, data:, or base64:// URL "
                            "(use path for local or sandbox files)"
                        )
                    reference = normalized_url
                parts.append(
                    ImageURLPart(image_url=ImageURLPart.ImageURL(url=reference))
                )
            else:
                parts.append(TextPart(text=format_input_content([item])))
        data = await ProviderRequest(extra_user_content_parts=parts).assemble_context()
        return Message.model_validate(data)
    finally:
        for path in downloaded_paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass


async def run_native_child(
    session: DelegatedAgentSession,
    caller: AgentCaller,
    chat: ActiveChat,
    sequence: int,
) -> TurnResult:
    """Assemble a delegated request from only the child's authorized input.

    Args:
        session: Open child configuration and committed messages.
        caller: Parent workspace, authorization and delegable tools.
        chat: Core-side binding for this execution.
        sequence: Position of this input in the child conversation.

    Returns:
        The child outcome after committing its private history.

    Raises:
        ValueError: If the child belongs to another chat or its model is unavailable.
    """
    from astrbot.core.astr_agent_runtime.tools.subagent import SUBAGENT_TOOL_NAMES

    if session.conversation is None:
        raise ValueError("Child conversation has not been prepared")
    if (
        caller.event.is_stopped()
        or active_event_registry.get_background_stop_signal(caller.event).is_set()
    ):
        raise asyncio.CancelledError()
    request = chat.turn.input
    if request.permissions.scope_principal != caller.scope.principal:
        raise ValueError("Child conversation belongs to another principal")
    conversation = session.conversation
    config = caller.context.get_config(umo=caller.scope.umo)
    build_config = MainAgentBuildConfig.from_config(
        {
            **config,
            "agent": {"runtime": "astrbot", "config": conversation.runtime_config},
        }
    )
    build_config.streaming_response = False
    user_message = await native_user_message(
        caller, request.content, follow_up=sequence > 1
    )
    prior_history = conversation.messages or conversation.initial_dialogs

    manager = caller.context.get_llm_tool_manager()
    plugin_tools = request.tools
    if plugin_tools is None:
        plugin_tools = manager.get_full_tool_set()
    parent_plugin_tools = caller.agent_context.plugin_tools
    resolve_candidates = caller.tools.tools
    if conversation.tools is not None:
        # Dedicated subagent tools often live only on their own persona and
        # have no counterpart in the parent persona. They are still served by
        # the plugin registry, so extend the candidate pool by declaration,
        # but only when the subagent explicitly declares tools. None (inherit
        # from the parent) keeps the original behavior and does not widen
        # permissions.
        resolve_candidates = list(resolve_candidates)
        # Only add tools that have no usable version in the parent pool: when
        # the same name maps to a different source, let the parent-resolved
        # instance keep its legacy name so a later variant cannot displace it.
        known_refs = set()
        known_names = set()
        for candidate in resolve_candidates:
            if getattr(candidate, "active", True):
                known_refs.add(tool_ref(candidate))
                known_names.add(candidate.name)
        for registered in plugin_tools:
            ref = tool_ref(registered)
            if (
                ref in known_refs
                or registered.name in known_names
                or not getattr(registered, "active", True)
            ):
                continue
            known_refs.add(ref)
            known_names.add(registered.name)
            resolve_candidates.append(registered)
    selected = resolve_tools(conversation.tools, resolve_candidates)
    registered_by_ref = {tool_ref(tool): tool for tool in plugin_tools}
    tools = ToolSet()
    for tool in selected:
        if (
            tool is None
            or tool.name in SUBAGENT_TOOL_NAMES
            or tool.name.startswith("transfer_to_")
        ):
            continue
        # Refresh plugin and MCP instances while keeping the runtime
        # instance the parent selected, including same-named variants.
        if parent_plugin_tools is None:
            tool = registered_by_ref.get(tool_ref(tool)) or tool
        elif (
            parent_plugin_tools.get_tool(tool.name) is tool
            or tool.handler is not None
            or tool.handler_module_path
            or isinstance(tool, MCPTool)
            or manager.get_func(tool.name) is tool
        ):
            tool = registered_by_ref.get(tool_ref(tool))
        if tool is None or not tool.active:
            continue
        # A plugin may be reloaded or disabled after the parent captured its
        # candidates, so re-check against the current registry.
        live_tool = manager.get_func(tool.name)
        if live_tool is not None and not getattr(live_tool, "active", True):
            continue
        metadata = (
            star_map.get(tool.handler_module_path) if tool.handler_module_path else None
        )
        allowed = caller.event.plugins_name
        if (
            metadata is not None
            and not metadata.reserved
            and allowed is not None
            and allowed != ["*"]
            and metadata.name not in allowed
        ):
            continue
        tools.add_tool(tool)
    provider = await caller.context.provider_manager.get_provider_by_id(
        conversation.provider_id
    )
    if not isinstance(provider, Provider):
        raise ValueError(f"Agent provider is unavailable: {conversation.provider_id}")
    req = ProviderRequest(
        contexts=dump_messages(prior_history, include_temporary=True),
        func_tool=tools if tools.tools else None,
        conversation=Conversation(
            platform_id=caller.event.get_platform_id(),
            user_id=caller.scope.umo,
            cid=session.id,
            history="[]",
            token_usage=conversation.token_usage,
        ),
    )
    req._set_core_section(
        "persona",
        f"<persona_instructions>\n{conversation.instructions}\n</persona_instructions>\n",
    )
    await apply_skills(
        req,
        config.get("provider_settings", {}),
        caller.context,
        caller.event,
        allowed_skills=conversation.skills,
        plugin_skills=request.skills,
    )
    if build_config.llm_safety_mode:
        apply_safety_instructions(build_config, req)
    worker_event = copy.copy(caller.event)
    worker_event.clear_result()
    context = SubAgentContext(
        context=caller.context,
        event=worker_event,
        subagent_scope=caller.scope,
        is_subagent=True,
        permissions=request.permissions,
        plugin_tools=request.tools,
        plugin_skills=request.skills,
        agent_session=AgentSessionRef("astrbot", session.id),
        send_to_user=chat.send_to_user,
        _output_chat=caller.agent_context._output_chat
        if not chat.send_to_user and caller.agent_context._output_chat is not None
        else chat,
    )
    runner = await create_native_runner(
        caller.context, provider, req, build_config, context
    )
    runner.context_usage_snapshot = session._usage_snapshot
    runner.run_context.messages.append(user_message)
    result = MainAgentBuildResult(
        agent_runner=runner, provider_request=req, provider=provider
    )

    async def commit(history: list[dict], token_usage: int | None) -> None:
        await session._commit_history(
            history, token_usage, system_sections=req.system_sections
        )
        # Only a committed prefix from this live runner can validate reported usage.
        session._usage_snapshot = (
            runner.capture_context_usage(token_usage)
            if token_usage and token_usage > 0
            else None
        )

    requested_images = (
        sum(isinstance(item, ImageInput) for item in request.content)
        if sequence > 1
        else 0
    )
    missing_images = (
        requested_images
        - sum(isinstance(part, ImageURLPart) for part in user_message.content)
        if requested_images
        else 0
    )
    outcome = await run_prepared_turn(
        session,
        chat,
        result,
        build_config.max_steps,
        commit,
    )
    if requested_images and outcome.status == TurnStatus.COMPLETED:
        modalities = runner.provider.provider_config.get("modalities")
        if modalities and "image" not in modalities:
            warning = "The responding model does not support image input."
        elif missing_images:
            warning = f"{missing_images} of {requested_images} follow-up images could not be loaded."
        else:
            return outcome
        notice = PlainOutput(text=f"[{warning}]\n")
        return outcome.model_copy(update={"content": (notice, *outcome.content)})
    return outcome
