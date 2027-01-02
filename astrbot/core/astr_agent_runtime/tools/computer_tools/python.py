import platform
from dataclasses import dataclass, field

import mcp

from astrbot.api import FunctionTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import ToolExecResult
from astrbot.core.astr_agent_runtime.computer_access import (
    LOCAL_NETWORK_POLICY_NOTICE,
    check_admin_permission,
    check_local_execution_permission,
    computer_for_context,
)
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tools.output import prepare_tool_output
from astrbot.core.computer.computer_client import tool_capabilities
from astrbot.core.message.message_event_result import MessageChain

_OS_NAME = platform.system()

param_schema = {
    "type": "object",
    "properties": {
        "code": {
            "type": "string",
            "description": "The Python code to execute.",
        },
        "silent": {
            "type": "boolean",
            "description": "Whether to suppress the output of the code execution.",
            "default": False,
        },
        "timeout": {
            "type": "integer",
            "description": "Optional timeout in seconds for code execution.",
            "default": 30,
        },
    },
    "required": ["code"],
}


async def handle_result(
    result: dict, agent_context: AstrAgentContext
) -> mcp.types.CallToolResult:
    """Preserve model output and prepare webchat images under the turn policy.

    Args:
        result: Python execution result, including text, images, and errors.
        agent_context: Execution context owning image delivery.

    Returns:
        Model-visible execution output and any caller-owned delivery notice.
    """
    event = agent_context.event
    data = result.get("data", {})
    output = data.get("output", {})
    error = data.get("error", "")
    images: list[dict] = output.get("images", [])
    text: str = output.get("text", "")

    resp = mcp.types.CallToolResult(content=[])

    if error:
        resp.content.append(mcp.types.TextContent(type="text", text=f"error: {error}"))

    if images:
        for img in images:
            resp.content.append(
                mcp.types.ImageContent(
                    type="image", data=img["image/png"], mimeType="image/png"
                )
            )

            if event.get_platform_name() == "webchat":
                message = MessageChain().base64_image(img["image/png"])
                if prepare_tool_output(agent_context, message):
                    await event.send(message=message)
        if event.get_platform_name() == "webchat" and not agent_context.send_to_user:
            resp.content.append(
                mcp.types.TextContent(
                    type="text",
                    text="Images prepared for caller delivery. They have not been sent.",
                )
            )
    if text:
        resp.content.append(mcp.types.TextContent(type="text", text=text))

    if not resp.content:
        resp.content.append(mcp.types.TextContent(type="text", text="No output."))

    return resp


@dataclass
class PythonTool(FunctionTool):
    name: str = "astrbot_execute_ipython"
    description: str = f"Run codes in an IPython shell. Current OS: {_OS_NAME}."
    parameters: dict = field(default_factory=lambda: param_schema)

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        code: str,
        silent: bool = False,
        timeout: int = 30,
    ) -> ToolExecResult:
        if permission_error := check_admin_permission(context, "Python execution"):
            return permission_error
        effective_timeout = (
            min(timeout, context.tool_call_timeout)
            if timeout > 0
            else context.tool_call_timeout
        )
        try:
            computer = computer_for_context(context)
            result = await computer.python(
                code,
                timeout=effective_timeout,
                silent=silent,
            )
            return await handle_result(result, context.context)
        except Exception as e:
            return f"Error executing code: {str(e)}"


@dataclass
class LocalPythonTool(FunctionTool):
    name: str = "astrbot_execute_python"
    description: str = (
        f"Execute codes in a Python environment. Current OS: {_OS_NAME}. "
        "Use system-compatible commands. Restricted calls run "
        "inside an operating-system sandbox."
    )

    parameters: dict = field(default_factory=lambda: param_schema)

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        code: str,
        silent: bool = False,
        timeout: int = 30,
    ) -> ToolExecResult:
        local_policy, permission_error = check_local_execution_permission(
            context,
            "Python execution",
        )
        if permission_error:
            return permission_error
        if local_policy is None:
            # A retained process tool must not silently switch to a notebook kernel.
            session_id = context.context.event.unified_msg_origin
            settings = context.context.context.get_config(umo=session_id).get(
                "provider_settings", {}
            )
            capabilities = tool_capabilities(
                settings.get("computer_use_runtime", "none"),
                settings.get("sandbox", {}).get("booter"),
                session_id,
            )
            if not {"python", "process_python"}.issubset(capabilities):
                return "Error executing code: only local runtime is supported."
            return await PythonTool().call(
                context, code, silent=silent, timeout=timeout
            )
        effective_timeout = (
            min(timeout, context.tool_call_timeout)
            if timeout > 0
            else context.tool_call_timeout
        )
        try:
            computer = computer_for_context(context)
            result = await computer.python(
                code,
                timeout=effective_timeout,
                silent=silent,
            )
            response = await handle_result(result, context.context)
            if not local_policy.allow_network and result.get("data", {}).get("error"):
                response.content.insert(
                    0,
                    mcp.types.TextContent(
                        type="text", text=LOCAL_NETWORK_POLICY_NOTICE
                    ),
                )
            return response
        except Exception as e:
            suffix = (
                f"\n{LOCAL_NETWORK_POLICY_NOTICE}"
                if not local_policy.allow_network
                else ""
            )
            return f"Error executing code: {str(e)}{suffix}"
