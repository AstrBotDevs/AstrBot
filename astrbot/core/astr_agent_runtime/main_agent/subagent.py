"""Native main-agent integration for asynchronous subagent workers."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from html import escape
from typing import TYPE_CHECKING, Any

from astrbot import logger
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.subagents.caller import AgentCaller
from astrbot.core.astr_agent_runtime.subagents.context import SubAgentContext
from astrbot.core.astr_agent_runtime.subagents.service import SubAgentService
from astrbot.core.astr_agent_runtime.subagents.store import AgentScope
from astrbot.core.astr_agent_runtime.tools.subagent import (
    SUBAGENT_TOOL_NAMES,
    CancelAgentTool,
    GetAgentResultTool,
    ListAgentsTool,
    SendAgentMessageTool,
    SpawnAgentTool,
    WaitAgentTool,
)
from astrbot.core.resource_settings import resolve_tools
from astrbot.core.utils.active_event_registry import active_event_registry

if TYPE_CHECKING:
    from collections.abc import Sequence

    from astrbot.core.agent.config import StoredAgentConfig
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.star.context import Context


def _collect_subagent_declared_tools(
    agent_config: StoredAgentConfig,
    context: Context,
) -> list[str] | None:
    """Return explicit tool selections owned by a native AstrBot subagent config.

    External runtimes, subagents without a resolved explicit ``persona_id``,
    and wildcard selections (``tools=None``) return ``None`` so main-agent
    tools are only removed when the delegated session will actually bind
    those explicit tools.

    Args:
        agent_config: Enabled stored subagent configuration.
        context: Host services providing persona lookup.

    Returns:
        Explicit tool selection list, or ``None`` if no explicit tools apply.
    """
    if agent_config.runtime != "astrbot":
        return None
    raw_config = agent_config.config if isinstance(agent_config.config, dict) else {}
    persona_cfg = raw_config.get("persona")
    if not isinstance(persona_cfg, dict):
        return None

    # Delegated native sessions normalize overrides with delegated=True, which
    # retains only persona_id (dropping inline persona.tools). Only deduplicate
    # tools declared on an explicitly selected, successfully resolved persona.
    persona_id = persona_cfg.get("persona_id")
    if not isinstance(persona_id, str) or not persona_id.strip():
        return None
    persona_manager = getattr(context, "persona_manager", None)
    persona = (
        persona_manager.get_persona_v3_by_id(persona_id.strip())
        if persona_manager is not None
        else None
    )
    if persona is None:
        return None

    declared = (
        persona.get("tools")
        if isinstance(persona, Mapping)
        else getattr(persona, "tools", None)
    )
    if isinstance(declared, list) and declared:
        return list(declared)
    return None


def deduplicate_main_tools(req: ProviderRequest) -> list[str]:
    """Remove subagent-owned duplicate tools from the main request idempotently.

    Removed tools are preserved on ``req._subagent_deduped_tools`` so
    ``begin_main_agent`` still forwards them into ``delegable_tools`` for
    delegated subagent sessions.

    Args:
        req: Prepared main-agent request whose toolset may contain duplicates.

    Returns:
        Names of tools removed during this call.
    """
    selections = getattr(req, "_subagent_dedup_selections", None)
    if not selections or req.func_tool is None or not req.func_tool.tools:
        return []

    to_remove: dict[str, FunctionTool] = {}
    for selection in selections:
        for tool in resolve_tools(selection, req.func_tool.tools):
            if tool.name in SUBAGENT_TOOL_NAMES:
                continue
            to_remove.setdefault(tool.name, tool)

    if not to_remove:
        return []

    preserved = list(getattr(req, "_subagent_deduped_tools", []) or [])
    preserved_by_name: dict[str, FunctionTool] = {
        tool.name: tool for tool in preserved if getattr(tool, "name", None)
    }
    removed_names: list[str] = []
    for name, tool in to_remove.items():
        preserved_by_name[name] = tool
        req.func_tool.remove_tool(name)
        removed_names.append(name)

    req._subagent_deduped_tools = list(preserved_by_name.values())
    logger.debug(
        "Removed %d subagent-delegated duplicate tool(s) from main agent: %s",
        len(removed_names),
        removed_names,
    )
    return removed_names


async def apply_subagents(
    req: ProviderRequest,
    context: Context,
    event: AstrMessageEvent,
    *,
    runtime: AstrAgentRuntime | None = None,
) -> bool:
    """Validate worker wakeups and add native delegation tools to main.

    Args:
        req: Main request after persona and capability selection.
        context: Application services supplying profile configuration and plugin tools.
        event: Incoming message or programmatic wakeup.
        runtime: Native owner supplying configuration storage and delegation services.

    Returns:
        Whether main-agent construction may continue.
    """
    service = runtime.subagents if runtime is not None else None
    config = (
        context.get_config(umo=event.unified_msg_origin)
        .get("agent", {})
        .get("config", {})
        .get("subagents", {})
    )
    enabled = config.get("enabled", False)
    wakeup = event.get_extra("_subagent_wakeup")
    if wakeup is not None:
        if req.conversation is None:
            event.stop_event()
            return False
        scope = AgentScope(
            event.unified_msg_origin,
            req.conversation.cid,
        )
        from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent

        if not isinstance(event, AgentWakeupEvent) or event.agent_session is None:
            event.stop_event()
            return False
        parent = event.agent_session
        if (
            list(wakeup) != [scope.umo, scope.conversation_id]
            or not isinstance(service, SubAgentService)
            or not enabled
            or active_event_registry.get_background_stop_signal(event).is_set()
            or req.conversation.cid != parent.session_id
        ):
            event.stop_event()
            return False
        if not await service.delivery.consume_wakeup(
            scope, parent, json.dumps(req.contexts, ensure_ascii=False)
        ):
            event.stop_event()
            return False
    if req.func_tool is None:
        req.func_tool = ToolSet()
    # Restore any tools removed by a previous apply_subagents() call on this
    # request so repeated invocations stay idempotent and never lose tools.
    for tool in getattr(req, "_subagent_deduped_tools", []) or []:
        if getattr(tool, "name", None) and req.func_tool.get_tool(tool.name) is None:
            req.func_tool.add_tool(tool)
    req._subagent_deduped_tools = []
    req._subagent_dedup_selections = []
    req._subagent_config_snapshots = {}
    for name in SUBAGENT_TOOL_NAMES:
        req.func_tool.remove_tool(name)
    if not enabled or req.conversation is None or runtime is None:
        return True
    for tool_type in (
        SpawnAgentTool,
        ListAgentsTool,
        WaitAgentTool,
        GetAgentResultTool,
        SendAgentMessageTool,
        CancelAgentTool,
    ):
        tool = tool_type()
        if tool.active:
            req.func_tool.add_tool(tool)

    if req.func_tool.get_tool("spawn_agent") is not None:
        configurations = []
        dedup_selections: list[list] = []
        config_snapshots: dict[str, StoredAgentConfig] = {}
        raw_dedupe = config.get("remove_main_duplicate_tools", False)
        if isinstance(raw_dedupe, bool):
            dedupe_enabled = raw_dedupe
        else:
            logger.warning(
                "Ignoring non-boolean remove_main_duplicate_tools setting: %r",
                raw_dedupe,
            )
            dedupe_enabled = False
        for config_id in config.get("config_ids", []):
            agent_config = await runtime.agent_configs.get(config_id)
            if not agent_config.enabled:
                continue
            if agent_config.runtime not in runtime.subagents.runtimes:
                logger.warning(
                    f"Skipping subagent configuration {agent_config.config_id}: "
                    f"runtime {agent_config.runtime!r} is unavailable"
                )
                continue
            configurations.append(
                {
                    "config_id": agent_config.config_id,
                    "name": agent_config.name,
                    "description": agent_config.description,
                    "runtime": agent_config.runtime,
                }
            )
            if dedupe_enabled:
                declared_tools = _collect_subagent_declared_tools(agent_config, context)
                if declared_tools:
                    dedup_selections.append(declared_tools)
                    snapshot = (
                        agent_config.model_copy(deep=True)
                        if hasattr(agent_config, "model_copy")
                        else copy.deepcopy(agent_config)
                    )
                    config_snapshots[agent_config.config_id] = snapshot
        if dedupe_enabled and dedup_selections:
            req._subagent_dedup_selections = dedup_selections
            req._subagent_config_snapshots = config_snapshots
            deduplicate_main_tools(req)
        req.system_prompt += (
            "\n<subagent_instructions>\n"
            "Delegate self-contained tasks with spawn_agent. Workers do not inherit "
            "your chat history. Choose a config_id from the catalog, or omit config_id "
            "for a generic native worker. Each agent configuration selects its own runtime and configuration.\n"
            f"<agent_configs>\n{escape(json.dumps(configurations, ensure_ascii=False), quote=False)}\n"
            "</agent_configs>\n</subagent_instructions>\n"
        )

    return True


async def begin_main_agent(
    run_context: ContextWrapper[AstrAgentContext],
    *,
    conversation_id: str | None,
    tools: ToolSet | None,
    extra_delegable_tools: Sequence[FunctionTool] | None = None,
    config_snapshots: Mapping[str, Any] | None = None,
) -> None:
    """Bind main's conversation ownership without constructing a worker or runner.

    Args:
        run_context: Main execution before its first model step.
        conversation_id: Parent conversation ID from the prepared request.
        tools: Parent tools available at the start of execution.
        extra_delegable_tools: Tools deduplicated from the main agent that must
            remain available for delegated subagent sessions.
        config_snapshots: Turn-scoped subagent configuration snapshots captured
            during deduplication so worker creation matches the same selection.
    """
    original = run_context.context
    if isinstance(original, SubAgentContext) and original.is_subagent:
        return
    from astrbot.core.astr_agent_runtime.runtime import AstrAgentRuntime

    runtime = original._runtime
    if not isinstance(runtime, AstrAgentRuntime):
        return
    service = runtime.subagents
    if not isinstance(service, SubAgentService):
        return
    if (
        not original.context.get_config(umo=original.event.unified_msg_origin)
        .get("agent", {})
        .get("config", {})
        .get("subagents", {})
        .get("enabled", False)
    ):
        return
    if conversation_id is None or original.agent_session is None:
        return
    scope = AgentScope(original.event.unified_msg_origin, conversation_id)
    delegable_by_name: dict[str, FunctionTool] = {}
    if tools:
        for tool in tools.tools:
            if tool.name not in SUBAGENT_TOOL_NAMES:
                delegable_by_name[tool.name] = tool
    if extra_delegable_tools:
        for tool in extra_delegable_tools:
            if tool.name not in SUBAGENT_TOOL_NAMES:
                delegable_by_name.setdefault(tool.name, tool)
    parent = SubAgentContext(
        context=original.context,
        event=original.event,
        extra=original.extra,
        permissions=original.permissions,
        plugin_tools=original.plugin_tools,
        plugin_skills=original.plugin_skills,
        agent_session=original.agent_session,
        _runtime=runtime,
        subagent_scope=scope,
        send_to_user=original.send_to_user,
        _output_turn=original._output_turn,
        delegable_tools=ToolSet(tools=list(delegable_by_name.values())),
        subagent_config_snapshots=dict(config_snapshots or {}),
    )
    run_context.context = parent
    caller = AgentCaller(
        parent.context,
        parent.event,
        scope,
        parent.delegable_tools,
        parent,
        limits=original.context.get_config(umo=scope.umo)
        .get("agent", {})
        .get("config", {})
        .get("subagents", {}),
    )
    service.delivery.callers[scope] = caller
