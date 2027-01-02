from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.computer_access import check_admin_permission
from astrbot.core.computer.computer_client import tool_capabilities
from astrbot.core.computer.policy import (
    configured_local_policy,
    sandbox_execution,
    workspace_access,
)

from .browser import BrowserBatchExecTool, BrowserExecTool, RunBrowserSkillTool
from .cua import (
    CuaKeyboardTypeTool,
    CuaMouseClickTool,
    CuaScreenshotTool,
)
from .fs import (
    FileDownloadTool,
    FileEditTool,
    FileReadTool,
    FileUploadTool,
    FileWriteTool,
    GrepTool,
)
from .python import LocalPythonTool, PythonTool
from .shell import ExecuteShellTool, LocalExecuteShellTool, ShellSessionTool

__all__ = [
    "BrowserBatchExecTool",
    "BrowserExecTool",
    "CuaKeyboardTypeTool",
    "CuaMouseClickTool",
    "CuaScreenshotTool",
    "ExecuteShellTool",
    "FileDownloadTool",
    "FileEditTool",
    "FileReadTool",
    "FileUploadTool",
    "FileWriteTool",
    "GrepTool",
    "LocalExecuteShellTool",
    "LocalPythonTool",
    "PythonTool",
    "RunBrowserSkillTool",
    "ShellSessionTool",
    "build_computer_tools",
    "check_admin_permission",
]


def build_computer_tools(
    runtime: str,
    booter: str | None = None,
    *,
    session_id: str | None = None,
    for_handoff: bool = False,
    capabilities: frozenset[str] | None = None,
    settings: dict | None = None,
    role: str = "member",
) -> dict[str, FunctionTool]:
    """Build fresh tools without booting a computer or extending its lifetime.

    Args:
        runtime: Configured computer-use runtime.
        booter: Sandbox provider, when applicable.
        session_id: Unified message origin for a previously booted sandbox.
        for_handoff: Omit browser tools from default handoffs.
        capabilities: Resolved session capabilities shared with the prompt builder.
        settings: Effective settings when building a caller-specific tool set.
        role: Role of the admitted caller.

    Returns:
        Tools indexed by name. Until a sandbox reports its capabilities, the
        first turn retains the provider's default tools.
    """
    if capabilities is None:
        capabilities = tool_capabilities(runtime, booter, session_id)
    writable = True
    if settings is not None and (
        "computer_use_local_permissions" in settings or runtime == "none"
    ):
        access = workspace_access(settings, role)
        if runtime == "sandbox":
            if settings.get("computer_use_require_admin", True) and role != "admin":
                return {}
            if not sandbox_execution(settings, role):
                capabilities = capabilities.intersection(
                    {"filesystem", "native_search", "relative_paths", "download"}
                )
            if access == "off":
                capabilities = capabilities - {"upload"}
        else:
            if access == "off":
                return {}
            writable = access == "read_write"
            if runtime == "none":
                capabilities = frozenset({"filesystem", "native_search"})
            elif not configured_local_policy(settings, role).allow_execution:
                capabilities = capabilities - {
                    "shell",
                    "shell_session",
                    "python",
                    "process_python",
                }
    tools: list[FunctionTool] = []
    if "shell" in capabilities:
        if "shell_session" in capabilities:
            tools.extend((LocalExecuteShellTool(), ShellSessionTool()))
        else:
            tools.append(ExecuteShellTool())
    if "python" in capabilities:
        tools.append(
            LocalPythonTool() if "process_python" in capabilities else PythonTool()
        )
    if "filesystem" in capabilities:
        if "upload" in capabilities:
            tools.append(FileUploadTool())
        if "download" in capabilities:
            tools.append(FileDownloadTool())
        tools.append(FileReadTool())
        if writable:
            tools.extend((FileWriteTool(), FileEditTool()))
        if capabilities.intersection({"native_search", "shell"}):
            tools.append(GrepTool())

    if "screenshot" in capabilities:
        tools.append(CuaScreenshotTool())
    if "mouse" in capabilities:
        tools.append(CuaMouseClickTool())
    if "keyboard" in capabilities:
        tools.append(CuaKeyboardTypeTool())
    if "browser" in capabilities and not for_handoff:
        tools.extend((BrowserExecTool(), BrowserBatchExecTool(), RunBrowserSkillTool()))
    return {tool.name: tool for tool in tools}
