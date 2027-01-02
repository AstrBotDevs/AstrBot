import json
import shlex
import uuid
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

from astrbot.api import FunctionTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import get_agent_permissions
from astrbot.core.agent.tool import ToolExecResult
from astrbot.core.astr_agent_runtime.computer_access import (
    LOCAL_NETWORK_POLICY_NOTICE,
    check_local_execution_permission,
    computer_for_context,
    is_local_runtime,
)
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.computer.components.shell import ShellSessions
from astrbot.core.computer.computer_client import (
    get_local_booter,
)


def _shell_failed(result: dict[str, Any]) -> bool:
    status = result.get("status")
    return status in {"failed", "timed_out"} or (
        status not in {"terminated", "output_limited"}
        and result.get("exit_code") not in (None, 0)
    )


@dataclass
class ExecuteShellTool(FunctionTool):
    name: str = "astrbot_execute_shell"
    description: str = "Execute a command in the shell."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The shell command to execute in the current runtime shell (for example, PowerShell on Windows). Equal to 'cd {working_dir} && {your_command}'.",
                },
                "background": {
                    "type": "boolean",
                    "description": "Run the command in the background. Use the file read tool to read the output later. For long running commands, using this option.",
                    "default": False,
                },
                "timeout": {
                    "type": "integer",
                    "description": "Optional timeout in seconds for the command execution.",
                    "default": 300,
                },
                "env": {
                    "type": "object",
                    "description": "Optional environment variables to set.",
                    "additionalProperties": {"type": "string"},
                    "default": {},
                },
            },
            "required": ["command"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        command: str,
        background: bool = False,
        timeout: int | None = None,
        env: dict[str, Any] | None = None,
        yield_time_ms: int = 10_000,
    ) -> ToolExecResult:
        local_policy, permission_error = check_local_execution_permission(
            context,
            "Shell execution",
        )
        if permission_error:
            return permission_error
        try:
            computer = computer_for_context(context)
            if local_policy is not None or isinstance(self, LocalExecuteShellTool):
                started_at = monotonic()
                result = await computer.exec(
                    command,
                    env=env,
                    timeout=timeout,
                    background=background,
                    yield_time_ms=yield_time_ms,
                )
                elapsed_seconds = monotonic() - started_at
                network_restricted = (
                    local_policy is not None and not local_policy.allow_network
                )
                if result.get("session_closed") and result.get("status") in {
                    "completed",
                    "failed",
                }:
                    message = (
                        f"Command completed with exit code {result['exit_code']} "
                        f"(wall time: {elapsed_seconds:.2f}s)."
                    )
                    output = f"{result['stdout']}{result['stderr']}"
                    notice = (
                        f"\n{LOCAL_NETWORK_POLICY_NOTICE}"
                        if network_restricted and _shell_failed(result)
                        else ""
                    )
                    return f"{message}{notice}\nOutput:\n{output}"
                if network_restricted and _shell_failed(result):
                    result = {"policy_notice": LOCAL_NETWORK_POLICY_NOTICE, **result}
                return json.dumps(result, ensure_ascii=False)

            effective_background = background and not _is_self_detached_command(command)

            stdout_file: str | None = None
            if effective_background:
                stdout_file = f"/tmp/astrbot_shell_stdout_{uuid.uuid4().hex[:8]}.log"
                command = f'({command}) > "{stdout_file}" 2>&1'

            result = await computer.exec(
                command,
                background=effective_background,
                env=env,
                timeout=timeout or 300,
            )
            if stdout_file:
                result["stdout"] = (
                    f"Command is running in the background. stdout/stderr is being "
                    f"written to `{stdout_file}`. Use astrbot_file_read_tool to read it."
                )
            return json.dumps(result, ensure_ascii=False)
        except Exception as e:
            detail = str(e) or type(e).__name__
            suffix = (
                f"\n{LOCAL_NETWORK_POLICY_NOTICE}"
                if local_policy and not local_policy.allow_network
                else ""
            )
            return f"Error executing command: {detail}{suffix}"


@dataclass
class LocalExecuteShellTool(ExecuteShellTool):
    """Local shell tool that automatically yields long-running commands."""

    description: str = (
        "Execute a command in the shell. If it is still running after "
        "yield_time_ms, the tool returns a managed shell session ID. "
        "Restricted calls run inside an operating-system sandbox. "
        "On Windows, commands use PowerShell; restricted commands start on the Workspace: drive."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The shell command to execute in the current workspace.",
                },
                "yield_time_ms": {
                    "type": "integer",
                    "description": "Maximum time to wait for completion before returning a managed shell session. This does not stop the process.",
                    "default": 10000,
                    "minimum": 0,
                    "maximum": 30000,
                },
                "timeout": {
                    "type": "integer",
                    "description": "Optional hard process lifetime in seconds. Omit it to allow the managed session to keep running.",
                    "minimum": 1,
                },
                "env": {
                    "type": "object",
                    "description": "Optional environment variables to set.",
                    "additionalProperties": {"type": "string"},
                    "default": {},
                },
            },
            "required": ["command"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        command: str,
        yield_time_ms: int = 10_000,
        timeout: int | None = None,
        env: dict[str, Any] | None = None,
    ) -> ToolExecResult:
        """Execute a local command without a background-mode argument.

        Args:
            context: Current agent tool context.
            command: Shell command to execute.
            yield_time_ms: Maximum initial wait before returning a session.
            timeout: Optional hard process lifetime.
            env: Additional environment variables.

        Returns:
            JSON command result or a user-facing error.
        """
        return await super().call(
            context,
            command,
            background=False,
            timeout=timeout,
            env=env,
            yield_time_ms=yield_time_ms,
        )


@dataclass
class ShellSessionTool(FunctionTool):
    """Manage sessions created by the current shell."""

    name: str = "astrbot_shell_session"
    description: str = (
        "List, poll, write raw text or complete lines to, interrupt, or terminate "
        "managed shell sessions. "
        "Sessions are isolated to the current conversation and sender. "
        "Administrators can manage all sessions in the conversation."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "list",
                        "poll",
                        "write",
                        "write_line",
                        "interrupt",
                        "terminate",
                    ],
                    "description": "Session operation to perform.",
                },
                "session_id": {
                    "type": "string",
                    "description": "Required for every action except list.",
                },
                "chars": {
                    "type": "string",
                    "description": (
                        "Text sent verbatim by write. For write_line, provide one "
                        "line without a line ending; a real LF is appended automatically."
                    ),
                    "default": "",
                },
                "cursor": {
                    "type": "integer",
                    "description": "Optional byte cursor for poll, write, or write_line. Omit to continue from the last returned output.",
                    "minimum": 0,
                },
                "yield_time_ms": {
                    "type": "integer",
                    "description": "Maximum wait in milliseconds for output or exit on poll, write, write_line, or interrupt (up to 5 minutes). Writes send input before waiting. Output or exit may return early; this does not stop the process.",
                    "default": 5000,
                    "minimum": 0,
                    "maximum": 300000,
                },
                "max_output_chars": {
                    "type": "integer",
                    "description": "Maximum output bytes returned by poll, write, write_line, interrupt, or terminate.",
                    "default": 10000,
                    "minimum": 1,
                    "maximum": 100000,
                },
            },
            "required": ["action"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        action: str,
        session_id: str | None = None,
        chars: str = "",
        cursor: int | None = None,
        yield_time_ms: int = 5_000,
        max_output_chars: int = 10_000,
    ) -> ToolExecResult:
        """Perform an identity-scoped shell session operation.

        Args:
            context: Current agent tool context.
            action: Session operation to perform.
            session_id: Managed session identifier, except for list.
            chars: Text written verbatim for write or with a trailing LF for write_line.
            cursor: Optional output byte cursor.
            yield_time_ms: Maximum wait for output or process exit.
            max_output_chars: Maximum output bytes to return.

        Returns:
            JSON session operation result or a user-facing error.
        """
        local_policy, permission_error = check_local_execution_permission(
            context,
            "Shell session management",
        )
        host = is_local_runtime(context)
        if permission_error and not (host and action == "terminate"):
            return permission_error

        try:
            owner_id = context.context.event.unified_msg_origin
            execution = getattr(context.context, "execution", None)
            if execution is not None:
                _, permissions = execution._authorization(owner_id)
                owner_id = execution.session_id
                sessions = await execution.computer.sessions()
            elif host:
                permissions = get_agent_permissions(context)
                sessions = get_local_booter().shell
                if not isinstance(sessions, ShellSessions):
                    return (
                        "Error managing shell session: shell sessions are unavailable."
                    )
            else:
                permissions = get_agent_permissions(context)
                sessions = await computer_for_context(context).sandbox_sessions()
            requester_id = permissions.resource_owner
            if not requester_id:
                return "Error managing shell session: sender identity is unavailable."
            requester_is_admin = permissions.is_admin
            if action == "list":
                result = await sessions.list_sessions(
                    owner_id=owner_id,
                    requester_id=requester_id,
                    requester_is_admin=requester_is_admin,
                )
            else:
                if not session_id:
                    return (
                        "Error managing shell session: session_id is required "
                        f"when action={action}."
                    )
                if action in {"poll", "write", "write_line"}:
                    written = None
                    if action in {"write", "write_line"}:
                        # Validate polling arguments before sending input to the process.
                        if yield_time_ms < 0 or yield_time_ms > 300_000:
                            raise ValueError(
                                "`yield_time_ms` must be between 0 and 300000."
                            )
                        if max_output_chars < 1:
                            raise ValueError(
                                "`max_output_chars` must be greater than 0."
                            )
                        if cursor is not None and cursor < 0:
                            raise ValueError(
                                "`cursor` must be greater than or equal to 0."
                            )
                        written = await sessions.write_session(
                            owner_id=owner_id,
                            requester_id=requester_id,
                            requester_is_admin=requester_is_admin,
                            session_id=session_id,
                            chars=f"{chars}\n" if action == "write_line" else chars,
                        )
                    result = await sessions.poll_session(
                        owner_id=owner_id,
                        requester_id=requester_id,
                        requester_is_admin=requester_is_admin,
                        session_id=session_id,
                        cursor=cursor,
                        yield_time_ms=yield_time_ms,
                        max_output_chars=max_output_chars,
                    )
                    if written is not None:
                        result["written_chars"] = written["written_chars"]
                elif action == "interrupt":
                    result = await sessions.interrupt_session(
                        owner_id=owner_id,
                        requester_id=requester_id,
                        requester_is_admin=requester_is_admin,
                        session_id=session_id,
                        yield_time_ms=yield_time_ms,
                        max_output_chars=max_output_chars,
                    )
                elif action == "terminate":
                    result = await sessions.terminate_session(
                        owner_id=owner_id,
                        requester_id=requester_id,
                        requester_is_admin=requester_is_admin,
                        session_id=session_id,
                        max_output_chars=max_output_chars,
                    )
                else:
                    return f"Error managing shell session: unsupported action {action}."
            if (
                local_policy
                and not local_policy.allow_network
                and _shell_failed(result)
            ):
                result = {"policy_notice": LOCAL_NETWORK_POLICY_NOTICE, **result}
            return json.dumps(result, ensure_ascii=False)
        except Exception as exc:
            detail = str(exc) or type(exc).__name__
            suffix = (
                f"\n{LOCAL_NETWORK_POLICY_NOTICE}"
                if local_policy and not local_policy.allow_network
                else ""
            )
            return f"Error managing shell session: {detail}{suffix}"


def _is_self_detached_command(command: str) -> bool:
    lex = shlex.shlex(command, posix=False)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        tokens = list(lex)
    except ValueError:
        return False
    comment_index = next(
        (index for index, token in enumerate(tokens) if token.startswith("#")),
        None,
    )
    if comment_index is not None:
        tokens = tokens[:comment_index]
    if not tokens:
        return False

    first = tokens[0].lower()
    if first in {"nohup", "setsid", "disown", "start", "start-process"}:
        return True
    return tokens[-1] == "&"
