import asyncio
import inspect
import json
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest
import pytest_asyncio
from mcp import Tool
from mcp.server import NotificationOptions, Server
from mcp.shared.memory import create_client_server_memory_streams
from mcp.types import TextContent

from astrbot.core.agent import mcp_client
from astrbot.core.astr_agent_runtime.computer.booters.local import LocalShellComponent
from astrbot.core.astr_agent_runtime.tools.computer_tools.shell import (
    ExecuteShellTool,
    LocalExecuteShellTool,
    ShellSessionTool,
)
from astrbot.core.config.default import DEFAULT_SHELL_BLOCKLIST
from astrbot.core.provider import func_tool_manager as ftm
from astrbot.core.provider.func_tool_manager import FunctionToolManager


@pytest.mark.asyncio
async def test_async_tool_toggle_waits_for_preference_persistence(monkeypatch):
    manager = FunctionToolManager()

    async def handler():
        return None

    manager.add_func("custom_tool", [], "Custom tool", handler)
    get_async = AsyncMock(return_value={"permission": "admin"})
    put_async = AsyncMock()
    monkeypatch.setattr(ftm.sp, "get_async", get_async)
    monkeypatch.setattr(ftm.sp, "put_async", put_async)

    assert await manager.deactivate_llm_tool_async("custom_tool") is True
    assert manager.get_func("custom_tool").active is False
    put_async.assert_awaited_once_with(
        "global_resource_settings",
        "global",
        "astrbot/tools/custom_tool",
        {"enabled": False, "permission": "admin"},
    )

    get_async.return_value = {"enabled": False, "permission": "admin"}
    put_async.reset_mock()

    assert await manager.activate_llm_tool_async("custom_tool", {}) is True
    assert manager.get_func("custom_tool").active is True
    put_async.assert_awaited_once_with(
        "global_resource_settings",
        "global",
        "astrbot/tools/custom_tool",
        {"enabled": True, "permission": "admin"},
    )


def test_sandbox_execute_shell_schema_supports_background():
    tool = ExecuteShellTool()

    assert tool.name == "astrbot_execute_shell"
    assert tool.parameters["properties"]["background"]["default"] is False


def test_local_execute_shell_schema_replaces_background_with_yield():
    tool = LocalExecuteShellTool()

    assert tool.name == "astrbot_execute_shell"
    assert "background" not in tool.parameters["properties"]
    assert tool.parameters["properties"]["yield_time_ms"]["default"] == 10_000
    assert "background" not in inspect.signature(tool.call).parameters


def test_shell_session_schema_supports_line_writes():
    tool = ShellSessionTool()

    assert "write_line" in tool.parameters["properties"]["action"]["enum"]
    assert tool.parameters["properties"]["yield_time_ms"]["maximum"] == 300_000
    assert (
        "LF is appended automatically"
        in tool.parameters["properties"]["chars"]["description"]
    )


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Restricted execution needs POSIX.")
@pytest.mark.parametrize("allow_network", [False, True])
async def test_local_execute_shell_manages_running_and_closed_results(
    monkeypatch,
    tmp_path,
    allow_network,
):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    shell = LocalShellComponent()
    shell.exec_managed = AsyncMock(
        return_value={
            "session_id": "sh_test",
            "status": "running",
            "stdout": "ready\n",
            "stderr": "",
            "exit_code": None,
        }
    )

    class FakeBooter:
        pass

    booter = FakeBooter()
    booter.shell = shell

    class FakeConfig:
        def get_config(self, umo):
            return {
                "provider_settings": {
                    "computer_use_runtime": "local",
                    "computer_use_local_permissions": {
                        "admin": {"allow_network": allow_network, "filesystem_scope": "workspace"}
                    },
                }
            }

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

        @staticmethod
        def get_sender_id():
            return "admin-user"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return booter

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)
    monkeypatch.setattr(
        shell_tools,
        "workspace_root_for_context",
        AsyncMock(return_value=tmp_path),
    )
    monotonic_values = iter((10.0, 10.5, 20.0, 21.234, 30.0, 32.346))
    monkeypatch.setattr(shell_tools, "monotonic", lambda: next(monotonic_values))

    result = await LocalExecuteShellTool().call(
        FakeWrapper(),
        command="python server.py",
        yield_time_ms=250,
    )

    assert json.loads(result)["session_id"] == "sh_test"
    assert "policy_notice" not in json.loads(result)
    shell.exec_managed.assert_awaited_once_with(
        "python server.py",
        owner_id="umo",
        creator_id="admin-user",
        creator_is_admin=True,
        sandboxed=True,
        command_mode="blocklist",
        commands=tuple(DEFAULT_SHELL_BLOCKLIST),
        permission_check=ANY,
        allow_network=allow_network,
        filesystem_scope="workspace",
        readable_roots=ANY,
        writable_roots=ANY,
        cwd=str(tmp_path),
        env={},
        timeout=300,
        yield_time_ms=250,
    )
    for status, exit_code, wall_time in (
        ("completed", 0, "1.23"),
        ("failed", 1, "2.35"),
    ):
        shell.exec_managed.return_value = {
            "session_id": "sh_test",
            "pid": 12345,
            "status": status,
            "stdout": "done\n",
            "stderr": "",
            "exit_code": exit_code,
            "cursor": 5,
            "has_more": False,
            "session_closed": True,
        }

        result = await LocalExecuteShellTool().call(
            FakeWrapper(),
            command="echo done",
        )

        expected_notice = (
            f"\n{shell_tools.LOCAL_NETWORK_POLICY_NOTICE}"
            if not allow_network and exit_code != 0
            else ""
        )
        assert result == (
            f"Command completed with exit code {exit_code} "
            f"(wall time: {wall_time}s).{expected_notice}\nOutput:\ndone\n"
        )

    monkeypatch.setattr(shell_tools, "monotonic", lambda: 0)
    shell.exec_managed.side_effect = RuntimeError("execution failed")
    result = await LocalExecuteShellTool().call(FakeWrapper(), command="echo done")
    expected_err_suffix = (
        f"\n{shell_tools.LOCAL_NETWORK_POLICY_NOTICE}" if not allow_network else ""
    )
    assert result == f"Error executing command: execution failed{expected_err_suffix}"


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Restricted execution needs POSIX.")
async def test_local_shell_tools_fail_closed_without_sender_identity(
    monkeypatch,
    tmp_path,
):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    shell = LocalShellComponent()
    shell.exec_managed = AsyncMock()
    shell.list_sessions = AsyncMock()

    class FakeBooter:
        pass

    booter = FakeBooter()
    booter.shell = shell

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "local"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

        @staticmethod
        def get_sender_id():
            return ""

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return booter

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)
    monkeypatch.setattr(
        shell_tools,
        "workspace_root_for_context",
        AsyncMock(return_value=tmp_path),
    )

    execute_result = await LocalExecuteShellTool().call(
        FakeWrapper(),
        command="python server.py",
    )
    session_result = await ShellSessionTool().call(FakeWrapper(), action="list")

    assert execute_result == "Error executing command: sender identity is unavailable."
    assert (
        session_result
        == "Error managing shell session: sender identity is unavailable."
    )
    shell.exec_managed.assert_not_awaited()
    shell.list_sessions.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Restricted execution needs POSIX.")
async def test_local_member_shell_uses_sandbox_backend(
    monkeypatch,
    tmp_path,
):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        util as computer_util,
    )

    shell = LocalShellComponent()
    shell.exec_managed = AsyncMock(
        return_value={
            "session_id": "sh_test",
            "status": "running",
            "stdout": "",
            "stderr": "",
            "exit_code": None,
        }
    )
    booter = type("FakeBooter", (), {"shell": shell})()

    class FakeConfig:
        def get_config(self, umo):
            return {
                "provider_settings": {
                    "computer_use_runtime": "local",
                    "computer_use_require_admin": False,
                }
            }

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "member"

        @staticmethod
        def get_sender_id():
            return "member-user"

    wrapper = type(
        "FakeWrapper",
        (),
        {
            "context": type(
                "FakeAstrContext", (), {"context": FakeConfig(), "event": FakeEvent()}
            )()
        },
    )()

    async def fake_get_booter(context, session_id):
        return booter

    monkeypatch.setattr(
        computer_util, "get_process_sandbox_status", lambda: {"status": "detected"}
    )
    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)
    monkeypatch.setattr(
        shell_tools,
        "workspace_root_for_context",
        AsyncMock(return_value=tmp_path),
    )

    result = await LocalExecuteShellTool().call(
        wrapper,
        command="python server.py",
        yield_time_ms=250,
    )

    assert json.loads(result)["session_id"] == "sh_test"
    shell.exec_managed.assert_awaited_once_with(
        "python server.py",
        owner_id="umo",
        creator_id="member-user",
        creator_is_admin=False,
        cwd=str(tmp_path),
        env={},
        timeout=300,
        yield_time_ms=250,
        sandboxed=True,
        command_mode="blocklist",
        commands=tuple(DEFAULT_SHELL_BLOCKLIST),
        permission_check=ANY,
        allow_network=False,
        filesystem_scope="workspace",
        readable_roots=ANY,
        writable_roots=ANY,
    )


@pytest.mark.asyncio
async def test_local_member_shell_is_denied_without_supported_sandbox(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        util as computer_util,
    )

    class FakeConfig:
        def get_config(self, umo):
            return {
                "provider_settings": {
                    "computer_use_runtime": "local",
                    "computer_use_local_permissions": {
                        "member": {
                            "filesystem_scope": "workspace",
                            "allow_execution": True,
                        }
                    },
                }
            }

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "member"

    wrapper = type(
        "FakeWrapper",
        (),
        {
            "context": type(
                "FakeAstrContext", (), {"context": FakeConfig(), "event": FakeEvent()}
            )()
        },
    )()

    monkeypatch.setattr(
        computer_util, "get_process_sandbox_status", lambda: {"status": "unsupported"}
    )

    result = await LocalExecuteShellTool().call(wrapper, command="pwd")

    assert "Local isolation unavailable" in result
    assert "not supported on this platform" in result
    assert "Shell execution was blocked" in result
    assert "1. Keep the configured restrictions:" in result
    assert "2. Allow execution without Local isolation:" in result
    assert "Local Permission Policies" in result
    assert "Do not bypass" not in result


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Restricted execution needs POSIX.")
async def test_shell_session_tool_lists_sessions_for_current_owner(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    shell = LocalShellComponent()
    shell.list_sessions = AsyncMock(
        return_value={"sessions": [{"session_id": "sh_test", "status": "running"}]}
    )

    class FakeBooter:
        pass

    booter = FakeBooter()
    booter.shell = shell

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "local"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

        @staticmethod
        def get_sender_id():
            return "admin-user"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    monkeypatch.setattr(shell_tools, "get_local_booter", lambda: booter)

    result = await ShellSessionTool().call(FakeWrapper(), action="list")

    assert json.loads(result)["sessions"][0]["session_id"] == "sh_test"
    shell.list_sessions.assert_awaited_once_with(
        owner_id="umo",
        requester_id="admin-user",
        requester_is_admin=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("yield_time_ms", [0, 5_000, 300_000])
@pytest.mark.parametrize(
    ("action", "component_action"),
    [
        ("poll", "poll"),
        ("write", "write"),
        ("write_line", "write"),
        ("interrupt", "interrupt"),
        ("terminate", "terminate"),
    ],
)
@pytest.mark.skipif(os.name == "nt", reason="Restricted execution needs POSIX.")
async def test_shell_session_tool_passes_member_identity_to_session_actions(
    monkeypatch,
    action,
    component_action,
    yield_time_ms,
):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    shell = LocalShellComponent()
    operation = AsyncMock(return_value={"session_id": "sh_test", "status": "running"})
    setattr(shell, f"{component_action}_session", operation)
    if component_action == "write":
        operation.return_value["written_chars"] = len("input") + (
            action == "write_line"
        )
        shell.poll_session = AsyncMock(
            return_value={"session_id": "sh_test", "stdout": "reply", "status": "running"}
        )

    class FakeBooter:
        pass

    booter = FakeBooter()
    booter.shell = shell

    class FakeConfig:
        def get_config(self, umo):
            return {
                "provider_settings": {
                    "computer_use_runtime": "local",
                    "computer_use_require_admin": False,
                }
            }

    class FakeEvent:
        unified_msg_origin = "group-umo"
        role = "member"

        @staticmethod
        def get_sender_id():
            return "member-user"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    monkeypatch.setattr(shell_tools, "get_local_booter", lambda: booter)

    result = await ShellSessionTool().call(
        FakeWrapper(),
        action=action,
        session_id="sh_test",
        chars="input",
        yield_time_ms=yield_time_ms,
        cursor=7,
        max_output_chars=42,
    )

    payload = json.loads(result)
    assert payload["session_id"] == "sh_test"
    assert "policy_notice" not in payload
    assert operation.await_args.kwargs["owner_id"] == "group-umo"
    assert operation.await_args.kwargs["requester_id"] == "member-user"
    assert operation.await_args.kwargs["requester_is_admin"] is False
    if component_action == "write":
        expected_chars = "input\n" if action == "write_line" else "input"
        assert operation.await_args.kwargs["chars"] == expected_chars
        assert json.loads(result)["written_chars"] == len(expected_chars)
        assert json.loads(result)["stdout"] == "reply"
    if component_action in {"poll", "write"}:
        shell.poll_session.assert_awaited_once_with(
            owner_id="group-umo",
            requester_id="member-user",
            requester_is_admin=False,
            session_id="sh_test",
            cursor=7,
            yield_time_ms=yield_time_ms,
            max_output_chars=42,
        )
    if component_action == "poll" and yield_time_ms == 0:
        shell.poll_session.return_value = {"session_id": "sh_test", "status": "failed", "exit_code": 1}
        failed = await ShellSessionTool().call(FakeWrapper(), action="poll", session_id="sh_test", yield_time_ms=0)
        assert json.loads(failed)["policy_notice"] == shell_tools.LOCAL_NETWORK_POLICY_NOTICE

    if component_action == "write":
        operation.reset_mock()
        for invalid_args in (
            {"yield_time_ms": -1},
            {"yield_time_ms": 300_001},
            {"max_output_chars": 0},
            {"cursor": -1},
        ):
            result = await ShellSessionTool().call(
                FakeWrapper(),
                action=action,
                session_id="sh_test",
                chars="input",
                **invalid_args,
            )
            assert result.startswith("Error managing shell session:")
        operation.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_shell_defaults_to_foreground(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    calls = []

    class FakeShell:
        async def exec(
            self, command, cwd=None, background=False, env=None, timeout=None
        ):
            calls.append({"command": command, "background": background})
            return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}

    class FakeBooter:
        shell = FakeShell()

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "sandbox"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return FakeBooter()

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)

    result = await ExecuteShellTool().call(
        FakeWrapper(), command="chromium https://example.com"
    )

    assert json.loads(result)["success"] is True
    assert calls == [{"command": "chromium https://example.com", "background": False}]


@pytest.mark.asyncio
async def test_execute_shell_uses_fresh_default_env_per_call(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    calls = []

    class FakeShell:
        async def exec(
            self, command, cwd=None, background=False, env=None, timeout=None
        ):
            env["MUTATED_BY_FAKE_SHELL"] = command
            calls.append(env)
            return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}

    class FakeBooter:
        shell = FakeShell()

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "sandbox"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return FakeBooter()

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)
    tool = ExecuteShellTool()

    await tool.call(FakeWrapper(), command="first")
    await tool.call(FakeWrapper(), command="second")

    assert calls[0] is not calls[1]
    assert calls[0]["MUTATED_BY_FAKE_SHELL"] == "first"
    assert calls[1] == {"MUTATED_BY_FAKE_SHELL": "second"}


@pytest.mark.asyncio
async def test_execute_shell_copies_user_env_before_execution(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    calls = []

    class FakeShell:
        async def exec(
            self, command, cwd=None, background=False, env=None, timeout=None
        ):
            env["MUTATED_BY_FAKE_SHELL"] = command
            calls.append(env)
            return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}

    class FakeBooter:
        shell = FakeShell()

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "sandbox"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return FakeBooter()

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)
    original_env = {"FOO": "bar"}

    await ExecuteShellTool().call(FakeWrapper(), command="first", env=original_env)

    assert original_env == {"FOO": "bar"}
    assert calls == [{"FOO": "bar", "MUTATED_BY_FAKE_SHELL": "first"}]


@pytest.mark.asyncio
async def test_execute_shell_avoids_double_background_for_detached_commands(
    monkeypatch,
):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    calls = []

    class FakeShell:
        async def exec(
            self, command, cwd=None, background=False, env=None, timeout=None
        ):
            calls.append({"command": command, "background": background})
            return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}

    class FakeBooter:
        shell = FakeShell()

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "sandbox"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return FakeBooter()

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)

    command = "nohup firefox >/tmp/astrbot-firefox.log 2>&1 &"
    result = await ExecuteShellTool().call(
        FakeWrapper(), command=command, background=True
    )

    assert json.loads(result)["success"] is True
    assert calls == [{"command": command, "background": False}]


@pytest.mark.asyncio
async def test_execute_shell_recognizes_commented_background_command(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    calls = []

    class FakeShell:
        async def exec(
            self, command, cwd=None, background=False, env=None, timeout=None
        ):
            calls.append({"command": command, "background": background})
            return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}

    class FakeBooter:
        shell = FakeShell()

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "sandbox"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return FakeBooter()

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)

    command = "firefox & # already detached"
    result = await ExecuteShellTool().call(
        FakeWrapper(), command=command, background=True
    )

    assert json.loads(result)["success"] is True
    assert calls == [{"command": command, "background": False}]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("echo '#'", False),
        ("echo '&'", False),
        ("echo foo#bar &", True),
        ("echo 'unterminated", False),
        ("firefox & # already detached", True),
        ("nohup firefox >/tmp/astrbot-firefox.log 2>&1 &", True),
        ("firefox", False),
    ],
)
def test_is_self_detached_command_handles_quotes_and_comments(command, expected):
    from astrbot.core.astr_agent_runtime.tools.computer_tools.shell import (
        _is_self_detached_command,
    )

    assert _is_self_detached_command(command) is expected


@pytest.mark.asyncio
async def test_execute_shell_reports_blank_exception_type(monkeypatch):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import (
        shell as shell_tools,
    )

    class BlankError(Exception):
        def __str__(self):
            return ""

    class FakeShell:
        async def exec(
            self, command, cwd=None, background=False, env=None, timeout=None
        ):
            raise BlankError()

    class FakeBooter:
        shell = FakeShell()

    class FakeConfig:
        def get_config(self, umo):
            return {"provider_settings": {"computer_use_runtime": "sandbox"}}

    class FakeEvent:
        unified_msg_origin = "umo"
        role = "admin"

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    async def fake_get_booter(context, session_id):
        return FakeBooter()

    monkeypatch.setattr(shell_tools, "get_booter", fake_get_booter)

    result = await ExecuteShellTool().call(FakeWrapper(), command="firefox")

    assert result == "Error executing command: BlankError"


def _mcp_session(*tools):
    return SimpleNamespace(
        list_tools=AsyncMock(return_value=SimpleNamespace(tools=list(tools)))
    )


@pytest.mark.asyncio
async def test_mcp_shutdown_cleanup_runs_in_lifecycle_task(monkeypatch):
    """Disabling an MCP server must clean up in the task that connected.

    anyio cancel scopes entered in connect_to_server() can only be exited
    from the same task, otherwise the scope state is corrupted and its
    cancellation loop spins at 100% CPU (#9068).
    """
    manager = FunctionToolManager()
    seen = {}

    async def fake_connect(self, config, name):
        seen["connect_task"] = asyncio.current_task()
        self.session = _mcp_session()

    async def fake_cleanup(self):
        seen["cleanup_task"] = asyncio.current_task()

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", fake_cleanup)

    await manager.enable_mcp_server("dummy", {"command": "python"}, timeout=5)
    await manager.disable_mcp_server("dummy", timeout=5)

    assert seen["cleanup_task"] is seen["connect_task"]
    assert "dummy" not in manager.mcp_client_dict


@pytest.mark.asyncio
async def test_mcp_namespace_collision_and_inactive_state(monkeypatch):
    manager = FunctionToolManager()

    async def fake_connect(self, config, name):
        self.session = _mcp_session(Tool(name="search", inputSchema={}))

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", AsyncMock())
    server = "知识库"
    namespace = ftm.MCPTool.server_namespace(server)
    monkeypatch.setattr(
        ftm, "legacy_setting", AsyncMock(return_value=[f"mcp__{namespace}__search"])
    )
    monkeypatch.setattr(ftm, "global_settings", AsyncMock(return_value={}))
    config = {"command": "python"}
    await manager.enable_mcp_server(server, config, timeout=5)
    try:
        tool = manager.get_func(f"mcp__{namespace}__search")
        assert tool is not None and not tool.active
        with pytest.raises(ftm.MCPInitError, match="share tool namespace"):
            await manager.enable_mcp_server(namespace, config, timeout=5)
    finally:
        await manager.disable_mcp_server(server, timeout=5)


@pytest_asyncio.fixture
async def mcp_runtime(monkeypatch):
    """Run real MCP sessions in memory so notifications use the SDK receive loop."""
    manager = FunctionToolManager()
    server = Server("demo")
    remote = SimpleNamespace(
        tools=[Tool(name="search", inputSchema={})],
        calls=[],
        config={"url": "https://example.com/mcp", "transport": "streamable_http"},
    )

    @server.call_tool()
    async def call_tool(name, arguments):
        # A server may still accept names it no longer advertises.
        remote.calls.append(name)
        return [TextContent(type="text", text=name)]

    @server.list_tools()
    async def list_tools():
        remote.session = server.request_context.session
        if isinstance(remote.tools, Exception):
            raise remote.tools
        return remote.tools

    @asynccontextmanager
    async def transport(**_kwargs):
        options = server.create_initialization_options(
            NotificationOptions(tools_changed=True)
        )
        async with (
            create_client_server_memory_streams() as (client, streams),
            asyncio.TaskGroup() as group,
        ):
            task = group.create_task(server.run(*streams, options))
            try:
                yield (*client, None)
            finally:
                task.cancel()

    monkeypatch.setattr(mcp_client, "streamable_http_client_legacy", transport)
    monkeypatch.setattr(
        mcp_client, "_quick_test_mcp_connection", AsyncMock(return_value=(True, ""))
    )
    monkeypatch.setattr(ftm, "legacy_setting", AsyncMock(return_value=[]))
    monkeypatch.setattr(ftm, "global_settings", AsyncMock(return_value={}))
    await manager.enable_mcp_server("demo", remote.config, timeout=5)
    try:
        yield manager, remote
    finally:
        await manager.disable_mcp_server(timeout=5)


@pytest.fixture
def mcp_call_context(monkeypatch):
    monkeypatch.setattr(ftm.sp, "get_async", AsyncMock(return_value={}))
    return SimpleNamespace(
        context=SimpleNamespace(
            event=SimpleNamespace(unified_msg_origin="test:GroupMessage:room"),
            context=SimpleNamespace(get_config=lambda umo: {}),
        ),
        tool_call_timeout=5,
    )


@pytest.mark.asyncio
async def test_mcp_reconnect_and_notifications_update_agent_tools(
    mcp_runtime, mcp_call_context
):
    manager, remote = mcp_runtime
    (search,) = manager.get_registered_tools()
    client = manager.mcp_client_dict["demo"]
    remote.tools.append(Tool(name="fetch", inputSchema={}))
    await client._reconnect()
    assert client.tools == remote.tools
    assert {tool.name for tool in manager.get_registered_tools()} == {
        "mcp__demo__search",
        "mcp__demo__fetch",
    }
    assert not (await search.call(mcp_call_context)).isError
    previous_fetch = manager.get_func("mcp__demo__fetch")
    assert previous_fetch is not None

    # Waiting for tools/list inside the SDK's receive loop would deadlock here.
    session = client.session
    remote.tools = [Tool(name="fetch", inputSchema={"type": "object"})]
    await remote.session.send_tool_list_changed()
    async with asyncio.timeout(5):
        while manager.get_func("mcp__demo__search") is not None:
            await remote.session.send_ping()
    assert client.session is session
    assert client.tools == remote.tools
    (tool,) = manager.get_registered_tools()
    assert tool.name == "mcp__demo__fetch"
    assert tool.parameters == {"type": "object"}
    assert (await search.call(mcp_call_context)).isError
    assert (await previous_fetch.call(mcp_call_context)).isError
    assert not (await tool.call(mcp_call_context)).isError
    assert remote.calls == ["search", "fetch"]


@pytest.mark.asyncio
async def test_mcp_retained_tools_follow_successful_refreshes(
    mcp_runtime, mcp_call_context
):
    manager, remote = mcp_runtime
    (old,) = manager.get_registered_tools()
    original = remote.tools[0]
    remote.tools = [original, original]
    with pytest.raises(ftm.MCPInitError, match="duplicate"):
        await manager.refresh_mcp_server("demo")
    assert not (await old.call(mcp_call_context)).isError

    remote.tools = []
    await manager.refresh_mcp_server("demo")
    assert (await old.call(mcp_call_context)).isError
    remote.tools = [original]
    await manager.refresh_mcp_server("demo")
    assert (await old.call(mcp_call_context)).isError
    (current,) = manager.get_registered_tools()
    assert not (await current.call(mcp_call_context)).isError

    await manager.disable_mcp_server("demo")
    assert (await old.call(mcp_call_context)).isError
    assert (await current.call(mcp_call_context)).isError
    assert remote.calls == ["search", "search"]


@pytest.mark.asyncio
async def test_mcp_retry_rechecks_tool_after_reconnect(
    mcp_runtime, mcp_call_context, monkeypatch
):
    manager, remote = mcp_runtime
    (search,) = manager.get_registered_tools()
    client = manager.mcp_client_dict["demo"]
    remote.tools = [Tool(name="fetch", inputSchema={})]
    monkeypatch.setattr(client.session, "call_tool", AsyncMock(side_effect=TimeoutError))
    assert (await search.call(mcp_call_context)).isError
    assert client.tools == remote.tools
    assert not remote.calls


@pytest.mark.asyncio
async def test_mcp_reconnect_blocks_calls_until_registration_succeeds(
    mcp_runtime, mcp_call_context, monkeypatch
):
    manager, remote = mcp_runtime
    (search,) = manager.get_registered_tools()
    client = manager.mcp_client_dict["demo"]
    monkeypatch.setattr(
        client.session, "call_tool", AsyncMock(side_effect=TimeoutError)
    )
    monkeypatch.setattr(mcp_client, "_TOOL_REFRESH_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(mcp_client, "wait_exponential", lambda **_: lambda _: 0)

    # The handshake succeeds, but the new connection cannot list its tools.
    remote.tools = RuntimeError("Temporary discovery failure")
    assert (await search.call(mcp_call_context)).isError

    # Neither the retry nor a later call may use the old registration.
    fetch = Tool(name="fetch", inputSchema={})
    remote.tools = [fetch, fetch]
    with pytest.raises(ftm.MCPInitError, match="duplicate"):
        await manager.refresh_mcp_server("demo")
    assert (await search.call(mcp_call_context)).isError
    assert not remote.calls

    # Recovery must not depend on the server sending a notification.
    remote.tools = [fetch]
    async with asyncio.timeout(5):
        while manager.get_func("mcp__demo__fetch") is None:
            await asyncio.sleep(0.01)
    (current,) = manager.get_registered_tools()
    assert (await search.call(mcp_call_context)).isError
    assert not (await current.call(mcp_call_context)).isError
    assert remote.calls == ["fetch"]


@pytest.mark.asyncio
async def test_mcp_notification_retries_transient_failure(mcp_runtime, monkeypatch):
    manager, remote = mcp_runtime
    client = manager.mcp_client_dict["demo"]
    original = client.session.list_tools
    attempts = 0

    async def list_tools():
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise TimeoutError
        return await original()

    monkeypatch.setattr(mcp_client, "_TOOL_REFRESH_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(client.session, "list_tools", list_tools)
    remote.tools = [Tool(name="fetch", inputSchema={})]
    await remote.session.send_tool_list_changed()
    async with asyncio.timeout(4):
        while manager.get_func("mcp__demo__fetch") is None:
            await asyncio.sleep(0.01)
    assert attempts == 4
    assert client.tools == remote.tools
    assert manager.get_func("mcp__demo__search") is None


@pytest.mark.asyncio
async def test_mcp_manual_refresh_respects_session_timeout(mcp_runtime, monkeypatch):
    manager, remote = mcp_runtime
    config = {**remote.config, "session_read_timeout": 0.1}
    await manager.enable_mcp_server("slow", config, timeout=5)
    client = manager.mcp_client_dict["slow"]
    previous = manager.get_func("mcp__slow__search")
    with monkeypatch.context() as patch:
        patch.setattr(client.session, "list_tools", asyncio.Event().wait)
        async with asyncio.timeout(3):
            with pytest.raises(TimeoutError):
                await manager.refresh_mcp_server("slow")
    assert manager.get_func("mcp__slow__search") is previous
    assert client.tools == remote.tools
    remote.tools = []
    await manager.refresh_mcp_server("slow")
    assert manager.get_func("mcp__slow__search") is None


@pytest.mark.asyncio
async def test_mcp_manual_refresh_is_atomic_and_scoped(mcp_runtime, monkeypatch):
    manager, remote = mcp_runtime
    await manager.enable_mcp_server("other", remote.config, timeout=5)
    settings = {
        "mcp_servers/demo/tools/search": {"enabled": False},
        "mcp_servers/demo/tools/fetch": {"permission": "admin"},
    }

    async def get_setting(scope, scope_id, key, default):
        return settings.get(key, default)

    monkeypatch.setattr(ftm, "global_settings", AsyncMock(return_value=settings))
    monkeypatch.setattr(ftm.sp, "get_async", get_setting)
    client = manager.mcp_client_dict["demo"]
    remote.tools.append(Tool(name="fetch", inputSchema={}))
    await manager.refresh_mcp_server("demo")
    tools = {tool.name: tool for tool in manager.get_registered_tools()}
    assert not tools["mcp__demo__search"].active
    assert tools["mcp__other__search"].active
    assert "Permission denied" in await tools["mcp__demo__fetch"].check_permission(None)

    previous = remote.tools
    remote.tools = [Tool(name="duplicate", inputSchema={})] * 2
    with pytest.raises(ftm.MCPInitError, match="duplicate"):
        await manager.refresh_mcp_server("demo")
    assert client.tools == previous
    assert {tool.name for tool in manager.get_registered_tools()} == set(tools)

    remote.tools = []
    await manager.refresh_mcp_server("demo")
    assert client.tools == []
    assert [t.name for t in manager.get_registered_tools()] == ["mcp__other__search"]


@pytest.mark.asyncio
async def test_mcp_disable_applies_to_tool_replaced_during_write(
    mcp_runtime, monkeypatch
):
    manager, remote = mcp_runtime

    async def save_setting(ref, *, enabled):
        remote.tools = [Tool(name="search", inputSchema={"type": "object"})]
        await manager.refresh_mcp_server("demo")

    monkeypatch.setattr(ftm, "update_setting", save_setting)
    assert await manager.deactivate_llm_tool_async("mcp__demo__search")
    (tool,) = manager.get_registered_tools()
    assert tool.parameters == {"type": "object"}
    assert not tool.active


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_mcp_sync_toggle_during_settings_read(mcp_runtime, monkeypatch, enabled):
    manager, _ = mcp_runtime
    name = "mcp__demo__search"
    manager.get_func(name).active = not enabled
    settings = {"mcp_servers/demo/tools/search": {"enabled": not enabled}}
    started = asyncio.Event()
    resume = asyncio.Event()

    async def read_settings():
        snapshot = settings.copy()
        started.set()
        await resume.wait()
        return snapshot

    monkeypatch.setattr(ftm, "global_settings", read_settings)
    monkeypatch.setattr(
        ftm.sp, "get", lambda key, default, **kw: settings.get(key, default)
    )
    monkeypatch.setattr(
        ftm.sp, "put", lambda key, value, **kw: settings.update({key: value})
    )
    refresh = asyncio.create_task(manager.refresh_mcp_server("demo"))
    await started.wait()
    try:
        if enabled:
            assert manager.activate_llm_tool(name, {})
        else:
            with pytest.warns(DeprecationWarning):
                assert manager.deactivate_llm_tool(name)
    finally:
        resume.set()
        await refresh
    assert manager.get_func(name).active is enabled


@pytest.mark.asyncio
async def test_late_mcp_refresh_cannot_replace_new_server(mcp_runtime, monkeypatch):
    manager, remote = mcp_runtime
    started = asyncio.Event()
    resume = asyncio.Event()

    async def delayed_settings():
        if not started.is_set():
            started.set()
            await resume.wait()
        return {}

    monkeypatch.setattr(ftm, "global_settings", delayed_settings)
    async with asyncio.timeout(5):
        refresh = asyncio.create_task(manager.refresh_mcp_server("demo"))
        try:
            await started.wait()
            await manager.disable_mcp_server("demo")
            remote.tools = [Tool(name="replacement", inputSchema={})]
            await manager.enable_mcp_server("demo", remote.config, timeout=5)
        finally:
            resume.set()
        with pytest.raises(ValueError):
            await refresh
    assert manager.mcp_client_dict["demo"].tools == remote.tools
    assert [t.name for t in manager.get_registered_tools()] == [
        "mcp__demo__replacement"
    ]


@pytest.mark.asyncio
async def test_mcp_shutdown_cleanup_survives_late_cancellation(monkeypatch):
    """A cancellation arriving mid-cleanup must not abort the cleanup."""
    manager = FunctionToolManager()
    cleanup_calls = []

    async def fake_connect(self, config, name):
        self.session = _mcp_session()

    async def fake_cleanup(self):
        cleanup_calls.append(asyncio.current_task())
        if len(cleanup_calls) == 1:
            raise asyncio.CancelledError()

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", fake_cleanup)

    await manager.enable_mcp_server("dummy", {"command": "python"}, timeout=5)
    await manager.disable_mcp_server("dummy", timeout=5)

    assert len(cleanup_calls) == 2
    assert "dummy" not in manager.mcp_client_dict


@pytest.mark.asyncio
async def test_mcp_registration_error_surfaces_instead_of_timeout(monkeypatch):
    """A tool that cannot be registered must fail fast with the real error.

    Registration happens after the handshake succeeded, so an exception raised
    there used to kill the lifecycle task silently and resurface as an
    initialization timeout long after the connection was actually usable.
    """
    manager = FunctionToolManager()
    cleanup_calls = []
    previous_tool = ftm.MCPTool(
        mcp_tool=SimpleNamespace(name="previous_tool", description="", inputSchema={}),
        mcp_client=SimpleNamespace(),
        mcp_server_name="dummy",
    )
    manager.func_list.append(previous_tool)

    async def fake_connect(self, config, name):
        # Tool names must be strings to be sanitized for the LLM API.
        self.session = _mcp_session(
            SimpleNamespace(name=123, description="", inputSchema={})
        )

    async def fake_cleanup(self):
        cleanup_calls.append(self)

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", fake_cleanup)

    start = asyncio.get_running_loop().time()
    with pytest.raises(TypeError):
        await manager.enable_mcp_server("dummy", {"command": "python"}, timeout=5)
    elapsed = asyncio.get_running_loop().time() - start

    assert elapsed < 2, "registration errors must not wait for the timeout"
    assert len(cleanup_calls) == 1
    assert "dummy" not in manager.mcp_client_dict
    assert manager.func_list == [previous_tool], (
        "failed registration must not touch func_list"
    )


@pytest.mark.asyncio
async def test_modelscope_sync_enables_only_synced_servers(monkeypatch):
    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def json(self):
            return {
                "data": {
                    "mcp_server_list": [
                        {
                            "name": "valid",
                            "operational_urls": [{"url": "https://example.com/mcp"}],
                        },
                        {"name": "missing-url", "operational_urls": []},
                        {"name": "empty-url", "operational_urls": [{}]},
                        {"operational_urls": [{"url": "https://example.com/no-name"}]},
                    ]
                }
            }

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def get(self, *_args, **_kwargs):
            return FakeResponse()

    saved_configs = []
    enabled_servers = []
    default_config = {"mcpServers": {}}
    manager = FunctionToolManager()

    async def fake_enable_mcp_server(name, config):
        enabled_servers.append((name, config))

    monkeypatch.setattr(ftm.aiohttp, "ClientSession", lambda: FakeSession())
    monkeypatch.setattr(manager, "load_mcp_config", lambda: default_config)
    monkeypatch.setattr(manager, "save_mcp_config", saved_configs.append)
    monkeypatch.setattr(manager, "enable_mcp_server", fake_enable_mcp_server)

    await manager.sync_modelscope_mcp_servers("token")

    assert default_config == {"mcpServers": {}}
    assert saved_configs == [
        {
            "mcpServers": {
                "valid": {
                    "url": "https://example.com/mcp",
                    "transport": "sse",
                    "active": True,
                    "provider": "modelscope",
                }
            }
        }
    ]
    assert enabled_servers == [
        (
            "valid",
            {
                "url": "https://example.com/mcp",
                "transport": "sse",
                "active": True,
                "provider": "modelscope",
            },
        )
    ]
