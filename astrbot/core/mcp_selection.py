"""Profile-level MCP access, independent of persona tool selection."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context


# SDK handoffs inherit a caller's denial. Authorized calls narrow the check to
# the chosen server for the duration of transport retries.
current_mcp_access: ContextVar[Callable[[], bool] | None] = ContextVar(
    "current_mcp_access", default=None
)


def validate_mcp_settings(settings: object) -> set[str] | None:
    """Validate a profile's selection of saved MCP servers.

    Args:
        settings: The profile's MCP section, containing only a mode and names.

    Returns:
        None for inheritance, an empty set for no access, or the selected names.

    Raises:
        ValueError: The mode, fields or list of server names are invalid.
    """
    if not isinstance(settings, dict) or settings.keys() - {"mode", "servers"}:
        raise ValueError("MCP settings must contain only mode and servers")
    mode = settings.get("mode")
    if mode not in ("inherit", "selected", "disabled"):
        raise ValueError("Invalid MCP selection mode")
    servers = settings.get("servers", [] if mode != "selected" else None)
    if not isinstance(servers, list):
        raise ValueError("MCP servers must be a list")
    if mode != "selected" and servers:
        raise ValueError("Only selected mode accepts MCP server names")
    if not all(isinstance(name, str) and name.strip() for name in servers):
        raise ValueError("MCP server names must be nonempty strings")
    names = set(servers)
    if len(names) != len(servers):
        raise ValueError("MCP server names must be unique")
    return None if mode == "inherit" else names


def selected_mcp_servers(settings: object) -> set[str] | None:
    """Read the current selection, denying access on invalid manual edits.

    Args:
        settings: The effective MCP section, absent on older profiles.

    Returns:
        The allowed server names, or None to inherit all available servers.
    """
    if settings is None:
        return None
    try:
        return validate_mcp_settings(settings)
    except ValueError:
        return set()


def filter_mcp_tools(
    tools: ToolSet | None, context: Context, event: AstrMessageEvent
) -> ToolSet | None:
    """Intersect hook and SDK tools with the current profile before a turn.

    Args:
        tools: Tools already selected by the caller.
        context: Host services for the running agent.
        event: Event identifying the effective profile.

    Returns:
        Current authorized tools without expanding a selection or mutating the
        caller's tool set.
    """
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.resource_settings import tool_ref

    if not tools or not any(tool_ref(t).source == "mcp" for t in tools):
        return tools
    allowed = current_mcp_access.get()
    if allowed is not None and not allowed():
        return ToolSet(tools=[t for t in tools if tool_ref(t).source != "mcp"])
    settings = context.get_config(umo=event.unified_msg_origin).get("mcp")
    manager = context.get_llm_tool_manager()
    available = {
        tool_ref(tool): tool
        for tool in manager.get_registered_tools(mcp_settings=settings)
        if tool.active and tool_ref(tool).source == "mcp"
    }
    result = []
    for tool in tools:
        ref = tool_ref(tool)
        if ref.source != "mcp":
            result.append(tool)
        elif tool.active and ref in available:
            result.append(available[ref])
    return ToolSet(tools=result)
