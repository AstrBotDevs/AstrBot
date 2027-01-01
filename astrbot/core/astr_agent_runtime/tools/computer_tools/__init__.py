from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.computer_access import check_admin_permission
from astrbot.core.computer.computer_client import tool_capabilities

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
from .skill_lifecycle import (
    AnnotateExecutionTool,
    CreateSkillCandidateTool,
    CreateSkillPayloadTool,
    EvaluateSkillCandidateTool,
    GetExecutionHistoryTool,
    GetSkillPayloadTool,
    ListSkillCandidatesTool,
    ListSkillReleasesTool,
    PromoteSkillCandidateTool,
    RollbackSkillReleaseTool,
    SyncSkillReleaseTool,
)

__all__ = [
    "AnnotateExecutionTool",
    "BrowserBatchExecTool",
    "BrowserExecTool",
    "CreateSkillCandidateTool",
    "CreateSkillPayloadTool",
    "CuaKeyboardTypeTool",
    "CuaMouseClickTool",
    "CuaScreenshotTool",
    "EvaluateSkillCandidateTool",
    "ExecuteShellTool",
    "FileDownloadTool",
    "FileEditTool",
    "FileReadTool",
    "FileUploadTool",
    "FileWriteTool",
    "GetExecutionHistoryTool",
    "GetSkillPayloadTool",
    "GrepTool",
    "ListSkillCandidatesTool",
    "ListSkillReleasesTool",
    "LocalExecuteShellTool",
    "LocalPythonTool",
    "PromoteSkillCandidateTool",
    "PythonTool",
    "RollbackSkillReleaseTool",
    "RunBrowserSkillTool",
    "ShellSessionTool",
    "SyncSkillReleaseTool",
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
) -> dict[str, FunctionTool]:
    """Build fresh tools without booting a computer or extending its lifetime.

    Args:
        runtime: Configured computer-use runtime.
        booter: Sandbox provider, when applicable.
        session_id: Unified message origin for a previously booted sandbox.
        for_handoff: Omit browser and skill administration from default handoffs.
        capabilities: Resolved session capabilities shared with the prompt builder.

    Returns:
        Tools indexed by name. Until a sandbox reports its capabilities, the
        first turn retains the provider's default tools.
    """
    if capabilities is None:
        capabilities = tool_capabilities(runtime, booter, session_id)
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
        tools.extend((FileReadTool(), FileWriteTool(), FileEditTool()))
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
    if "skill_lifecycle" in capabilities and not for_handoff:
        tools.extend(
            (
                GetExecutionHistoryTool(),
                AnnotateExecutionTool(),
                CreateSkillPayloadTool(),
                GetSkillPayloadTool(),
                CreateSkillCandidateTool(),
                ListSkillCandidatesTool(),
                EvaluateSkillCandidateTool(),
                PromoteSkillCandidateTool(),
                ListSkillReleasesTool(),
                RollbackSkillReleaseTool(),
                SyncSkillReleaseTool(),
            )
        )
    return {tool.name: tool for tool in tools}
