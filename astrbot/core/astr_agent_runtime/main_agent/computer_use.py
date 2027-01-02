"""Local and sandbox computer capabilities with their runtime instructions."""

from __future__ import annotations

import platform

from astrbot.core import logger
from astrbot.core.agent.tool import ToolSet
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tools.computer_tools import build_computer_tools
from astrbot.core.computer.computer_client import get_cached_booter, tool_capabilities
from astrbot.core.computer.providers.registry import DEFAULT_SANDBOX, sandbox_provider
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.context import Context
from astrbot.core.utils.runtime_env import resolve_windows_shell
from astrbot.integrations import SANDBOX_TOOL_EXTENSIONS

from .config import MainAgentBuildConfig
from .workspace import resolve_workspace_path

SANDBOX_MODE_PROMPT = "You have access to a sandboxed environment and can execute shell commands and Python code securely."


def _apply_local_env_tools(req: ProviderRequest, settings: dict, role: str) -> str:
    """Register local computer tools and return their runtime instructions.

    Args:
        req: Request receiving local computer tools.

    Returns:
        Instructions describing the local shell and execution environment.
    """
    if req.func_tool is None:
        req.func_tool = ToolSet()
    tools = build_computer_tools("local", settings=settings, role=role)
    for tool in tools.values():
        req.func_tool.add_tool(tool)
    if "astrbot_shell_session" not in tools:
        return ""
    return f"## Shell and sessions\n{_build_local_mode_prompt()}\n"


def _build_local_mode_prompt() -> str:
    """Describe the host shell and the lifecycle of local command sessions.

    Returns:
        Platform-specific local execution instructions.
    """
    system_name = platform.system() or "Unknown"
    if system_name.lower() != "windows":
        shell_hint = (
            "The runtime shell is Unix-like. Use POSIX-compatible shell commands."
        )
    elif resolve_windows_shell() == "pwsh.exe":
        shell_hint = (
            "The runtime shell is PowerShell 7 (pwsh.exe). "
            "Use PowerShell 7-compatible syntax and cmdlets, and do not "
            "assume a full Unix userland or GNU utilities are available."
        )
    else:
        shell_hint = (
            "The runtime shell is Windows PowerShell 5.1 (powershell.exe). "
            "Use Windows PowerShell 5.1-compatible syntax and cmdlets; do not use "
            "PowerShell 7-only syntax or assume Unix commands like cat/ls/grep are available."
        )
    return (
        "Local computer tools are available subject to your role's file and execution permissions. "
        f"Current operating system: {system_name}. "
        f"{shell_hint} "
        "Local shell commands automatically return a managed session when they "
        "outlive the initial wait. Manage those sessions with `astrbot_shell_session`; "
        "its actions are `list`, `poll`, `write`, `write_line`, `interrupt`, and "
        "`terminate`. "
        "Use its `write_line` action for line-oriented programs so the session receives "
        "a real line feed. Do not add `&`, `nohup`, or another detachment wrapper for "
        "ordinary long-running commands."
        + (
            " Restricted Windows execution uses AppContainer. "
            "PowerShell starts at Workspace:\\, a PSDrive mapped to the real workspace. "
            "Use relative paths or Workspace:\\ paths with cmdlets; native programs "
            "need relative or actual filesystem paths, not PSDrive paths. "
            "An InitializeDefaultDrives warning can occur because ancestor directories "
            "are inaccessible; it does not imply the workspace command failed. "
            "Access-denied errors on absolute paths can be retried with a workspace-relative "
            "path or astrbot_execute_python. Python/runtime files "
            "are read-only; use the workspace for temporary files and caches. "
            "Network capabilities do not guarantee localhost access, including local "
            "proxy ports. Host proxy environment variables are not inherited. Console "
            "interrupts are unavailable; use session terminate when needed. "
            "Job limits cover CPU time, process count and committed memory; "
            "per-file size and open-handle limits are unavailable. "
            "Missing startup authorization requires restarting AstrBot; tool calls "
            "never request administrator access or retry without isolation."
            if system_name.lower() == "windows"
            else ""
        )
    )


def _apply_sandbox_tools(
    config: MainAgentBuildConfig,
    req: ProviderRequest,
    session_id: str,
    *,
    settings: dict | None = None,
    role: str = "member",
) -> str:
    """Register sandbox capabilities and return their runtime instructions.

    Args:
        config: Resolved sandbox settings.
        req: Request receiving the sandbox tool set.
        session_id: Session used to inspect already-booted sandbox capabilities.

    Returns:
        Runtime instructions, or an empty string for incomplete configuration.
    """
    if req.func_tool is None:
        req.func_tool = ToolSet()
    runtime_prompt = ""
    name = config.sandbox_cfg.get("booter", DEFAULT_SANDBOX)
    try:
        provider = sandbox_provider(name)
        if provider.configure:
            provider.configure(config.sandbox_cfg)
        capabilities = tool_capabilities("sandbox", name, session_id)
    except ValueError as exc:
        logger.error(str(exc))
        return ""
    tools = build_computer_tools(
        "sandbox", capabilities=capabilities, settings=settings, role=role
    )
    if not tools:
        return ""
    for tool in tools.values():
        req.func_tool.add_tool(tool)

    if "relative_paths" in capabilities and "astrbot_file_read_tool" in tools:
        runtime_prompt += (
            "\n## Workspace paths\n"
            "Use paths relative to the sandbox workspace root for file operations. "
            "Use `result.png` instead of `/workspace/result.png`.\n"
        )
    extension = SANDBOX_TOOL_EXTENSIONS.get(name.lower())
    if extension is not None and (
        settings is None
        or "astrbot_execute_shell" in tools
        or "astrbot_execute_python" in tools
        or "astrbot_execute_ipython" in tools
    ):
        runtime_prompt += extension(req.func_tool, get_cached_booter(session_id, name))

    if {
        "astrbot_cua_screenshot",
        "astrbot_cua_mouse_click",
        "astrbot_cua_keyboard_type",
    }.intersection(tools):
        runtime_prompt += "\n## CUA Desktop Control\n"
        if "astrbot_execute_shell" in tools and "astrbot_shell_session" not in tools:
            runtime_prompt += (
                "Use `astrbot_execute_shell` with `background=true` to launch GUI apps. "
                'Use Firefox for browser tasks, for example `firefox "https://example.com"`. '
            )
        if "astrbot_cua_screenshot" in tools:
            runtime_prompt += (
                "After each visible step, call `astrbot_cua_screenshot` with "
                "`send_to_user=true` and `return_image_to_llm=true` so the user can "
                "monitor progress. "
            )
        if "astrbot_cua_mouse_click" in tools:
            runtime_prompt += "Use `astrbot_cua_mouse_click` for coordinates. "
        if "astrbot_cua_keyboard_type" in tools:
            if "astrbot_cua_screenshot" in tools:
                runtime_prompt += (
                    "When typing, inspect the screenshot first and confirm "
                    "the target field is focused and empty or safe to append to. "
                )
            runtime_prompt += "Use `astrbot_cua_keyboard_type` for text input; use text=`\\n` for Enter.\n"

    sandbox_prompt = (
        SANDBOX_MODE_PROMPT
        if "astrbot_execute_shell" in tools
        and {"astrbot_execute_python", "astrbot_execute_ipython"}.intersection(tools)
        else "You have access to a sandboxed environment."
    )
    return f"{runtime_prompt}\n## Sandbox\n{sandbox_prompt}\n"


async def apply_computer_use(
    req: ProviderRequest,
    plugin_context: Context,
    config: MainAgentBuildConfig,
    agent_context: AstrAgentContext,
) -> None:
    """Register computer tools and append instructions for the selected runtime.

    Args:
        req: Request receiving computer tools and runtime instructions.
        plugin_context: Workspace services.
        config: Local or sandbox runtime settings.
        agent_context: Event and services used to resolve workspace paths.
    """
    runtime_prompt = ""
    execution = getattr(agent_context, "execution", None)
    permissions = (
        execution.permissions
        if execution
        else getattr(agent_context, "permissions", None)
    )
    role = "admin" if permissions and permissions.is_admin else "member"
    settings = (
        execution._authorization(agent_context.event.unified_msg_origin)[0]
        if execution
        else config.provider_settings
    )
    if config.computer_use_runtime == "sandbox":
        runtime_prompt = _apply_sandbox_tools(
            config,
            req,
            execution.session_id
            if execution
            else agent_context.event.unified_msg_origin,
            settings=settings,
            role=role,
        )
    elif config.computer_use_runtime == "local":
        runtime_prompt = _apply_local_env_tools(req, settings, role)
        if not req.func_tool or not req.func_tool.get_tool("astrbot_file_read_tool"):
            return
        if not req.func_tool.get_tool("astrbot_execute_shell"):
            runtime_prompt = "Use relative paths in the persistent workspace. Code execution is unavailable."
        else:
            runtime_prompt += "\n## Workspace\n" + await get_workspace_instructions(
                agent_context.event, plugin_context, config.computer_use_runtime
            )
    elif config.computer_use_runtime == "none":
        tools = build_computer_tools("none", settings=settings, role=role)
        if tools:
            if req.func_tool is None:
                req.func_tool = ToolSet()
            for tool in tools.values():
                req.func_tool.add_tool(tool)
            runtime_prompt = "Use relative paths in the persistent workspace. Code execution is unavailable."
    if runtime_prompt:
        req._set_core_section(
            "computer_use",
            f'\n<execution_environment runtime="{config.computer_use_runtime}">\n'
            f"{runtime_prompt.strip()}\n"
            "</execution_environment>\n",
        )


async def get_workspace_instructions(
    event: AstrMessageEvent,
    plugin_context: Context,
    runtime: str,
) -> str:
    """Describe local tool paths within the execution environment instructions.

    Args:
        event: Event identifying the current session.
        plugin_context: Workspace services.
        runtime: Selected computer-use runtime.

    Returns:
        Working-directory guidance for local tools, or an empty string.
    """
    if runtime != "local":
        return ""
    workspace_root = await resolve_workspace_path(
        event.unified_msg_origin, plugin_context
    )
    return (
        f"\nCurrent workspace: `{workspace_root}`. "
        "`astrbot_execute_shell` and `astrbot_execute_python` use it as "
        "their working directory. `astrbot_file_read_tool`, "
        "`astrbot_file_write_tool`, `astrbot_file_edit_tool`, and "
        "`astrbot_grep_tool` resolve relative paths from it. Prefer relative "
        "paths within the workspace; do not assume this behavior for other "
        "tools.\n"
    )
