from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.computer_access import check_admin_permission
from astrbot.core.computer.computer_client import get_cached_capabilities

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
from .shipyard_neo import (
    AnnotateExecutionTool,
    BrowserBatchExecTool,
    BrowserExecTool,
    CreateSkillCandidateTool,
    CreateSkillPayloadTool,
    EvaluateSkillCandidateTool,
    GetExecutionHistoryTool,
    GetSkillPayloadTool,
    ListSkillCandidatesTool,
    ListSkillReleasesTool,
    PromoteSkillCandidateTool,
    RollbackSkillReleaseTool,
    RunBrowserSkillTool,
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
) -> dict[str, FunctionTool]:
    """Build fresh tools without booting a computer or extending its lifetime.

    Args:
        runtime: Configured computer-use runtime.
        booter: Sandbox provider, when applicable.
        session_id: Unified message origin for a previously booted sandbox.
        for_handoff: Omit Neo browser and skill tools from default handoffs.

    Returns:
        Tools indexed by name. Until a sandbox reports its capabilities, the
        first turn retains the provider's default tools.
    """
    if runtime not in {"local", "sandbox"}:
        return {}
    local = runtime == "local"
    provider = str(booter or "shipyard_neo").lower() if not local else "local"
    capabilities = (
        get_cached_capabilities(session_id, provider)
        if not local and session_id
        else None
    )

    def supports(capability: str) -> bool:
        return capabilities is None or capability in capabilities

    tools: list[FunctionTool] = []
    if supports("shell"):
        if local:
            tools.extend((LocalExecuteShellTool(), ShellSessionTool()))
        else:
            tools.append(ExecuteShellTool())
    if supports("python"):
        tools.append(LocalPythonTool() if local else PythonTool())
    if supports("filesystem"):
        if not local:
            tools.extend((FileUploadTool(), FileDownloadTool()))
        tools.extend((FileReadTool(), FileWriteTool(), FileEditTool()))
        # Remote providers implement grep through the sandbox shell.
        if supports("shell"):
            tools.append(GrepTool())

    if provider == "cua":
        if supports("screenshot"):
            tools.append(CuaScreenshotTool())
        if supports("mouse"):
            tools.append(CuaMouseClickTool())
        if supports("keyboard"):
            tools.append(CuaKeyboardTypeTool())
    elif provider == "shipyard_neo" and not for_handoff:
        if supports("browser"):
            tools.extend(
                (BrowserExecTool(), BrowserBatchExecTool(), RunBrowserSkillTool())
            )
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
