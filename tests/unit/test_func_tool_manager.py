import asyncio
import inspect
import json
import os
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest

from astrbot.core.astr_agent_runtime.computer.booters.local import LocalShellComponent
from astrbot.core.astr_agent_runtime.tools.computer_tools.shell import (
    ExecuteShellTool,
    LocalExecuteShellTool,
    ShellSessionTool,
)
from astrbot.core.mcp_selection import filter_mcp_tools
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

    async def fake_list_tools(self):
        self.tools = []

    async def fake_cleanup(self):
        seen["cleanup_task"] = asyncio.current_task()

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "list_tools_and_save", fake_list_tools)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", fake_cleanup)

    await manager.enable_mcp_server("dummy", {"command": "python"}, timeout=5)
    await manager.disable_mcp_server("dummy", timeout=5)

    assert seen["cleanup_task"] is seen["connect_task"]
    assert "dummy" not in manager.mcp_client_dict


def test_mcp_profile_filters_supplied_tools_by_real_server():
    manager = FunctionToolManager()
    inherited = {"mode": "inherit", "servers": []}
    selected = {"mode": "selected", "servers": ["work"]}
    expected = []
    for server in ("work", "personal"):
        manager.func_list.append(
            ftm.MCPTool(
                SimpleNamespace(name="search", description=server, inputSchema={}),
                ftm.MCPClient(),
                server,
            )
        )
        # Only inheritance follows servers added after the initial selection.
        expected.append(f"mcp__{server}__search")
        assert manager.get_full_tool_set().names() == expected
        assert manager.get_full_tool_set(mcp_settings=inherited).names() == expected
        assert manager.get_full_tool_set(mcp_settings=selected).names() == [
            "mcp__work__search"
        ]
    for settings in (
        {"mode": "disabled", "servers": []},
        {"mode": "selected", "servers": []},
        {"mode": "selected", "servers": ["work", "work"]},
        {"mode": "selected", "servers": ["offline"]},
        {"mode": "inherit", "servers": ["personal"]},
        {"mode": "invalid"},
    ):
        assert manager.get_full_tool_set(mcp_settings=settings).empty()

    settings = {"mode": "selected", "servers": ["personal"]}
    host = SimpleNamespace(
        get_config=lambda umo: {"mcp": settings}, get_llm_tool_manager=lambda: manager
    )
    event = SimpleNamespace(unified_msg_origin="test:GroupMessage:room")
    supplied = ftm.ToolSet(manager.func_list)
    allowed = filter_mcp_tools(supplied, host, event)
    assert allowed.names() == ["mcp__personal__search"]
    assert allowed.tools[0] is not manager.func_list[1]
    assert supplied.names() == ["mcp__work__search", "mcp__personal__search"]
    settings["servers"] = ["work"]
    assert filter_mcp_tools(allowed, host, event).empty()


@pytest.mark.asyncio
async def test_mcp_rechecks_profile_and_permissions_at_dispatch(monkeypatch):
    """A retained tool cannot outlive the caller's permission or selected server."""
    manager = FunctionToolManager()
    client = ftm.MCPClient()
    client.call_tool_with_reconnect = AsyncMock(return_value="private")
    raw = ftm.MCPTool(
        SimpleNamespace(name="kb.search", description="", inputSchema={}),
        client,
        "personal",
    )
    manager.func_list.append(raw)
    settings = {"mode": "selected", "servers": ["personal"]}
    event = SimpleNamespace(unified_msg_origin="test:GroupMessage:room")
    host = SimpleNamespace(get_config=lambda umo: {"mcp": settings})
    context = SimpleNamespace(
        context=SimpleNamespace(event=event, context=host), tool_call_timeout=30
    )
    (tool,) = manager.get_registered_tools(mcp_settings=settings)
    assert ftm.tool_ref(tool) == ftm.tool_ref(raw)
    read_rule = AsyncMock(return_value={"permission": "admin"})
    monkeypatch.setattr(ftm.sp, "get_async", read_rule)
    monkeypatch.setattr(ftm, "legacy_setting", AsyncMock(return_value={}))
    assert "Permission denied" in await tool.call(context)
    read_rule.return_value = {"enabled": False}
    assert "disabled" in await tool.call(context)
    client.call_tool_with_reconnect.assert_not_awaited()

    read_rule.return_value = {}
    assert await tool.call(context, server="query") == "private"
    args = client.call_tool_with_reconnect.await_args.kwargs
    assert args["tool_name"] == "kb.search"
    assert args["arguments"] == {"server": "query"}
    settings["servers"] = ["work"]
    assert (await tool.call(context)).isError
    settings.update(mode="inherit", servers=[])
    assert await raw.call(context) == "private"
    settings["mode"] = "disabled"
    assert (await tool.call(context)).isError
    settings["mode"] = "inherit"
    raw.active = False
    assert (await tool.call(context)).isError
    assert client.call_tool_with_reconnect.await_count == 2


@pytest.mark.asyncio
async def test_mcp_namespace_collision_and_inactive_state(monkeypatch):
    manager = FunctionToolManager()

    async def fake_list_tools(self):
        self.tools = [SimpleNamespace(name="search", description="", inputSchema={})]

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", AsyncMock())
    monkeypatch.setattr(ftm.MCPClient, "list_tools_and_save", fake_list_tools)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", AsyncMock())
    server = "知识库"
    namespace = ftm.MCPTool.server_namespace(server)
    monkeypatch.setattr(
        ftm, "legacy_setting", AsyncMock(return_value=[f"mcp__{namespace}__search"])
    )
    monkeypatch.setattr(ftm, "global_settings", AsyncMock(return_value={}))
    config = {"mcpServers": {server: {"command": "python"}}}
    await manager.enable_mcp_server(server, config, timeout=5)
    try:
        tool = manager.get_func(f"mcp__{namespace}__search")
        assert tool is not None and not tool.active
        selected = {"mode": "selected", "servers": [server]}
        for settings in (None, selected):
            (guarded,) = manager.get_registered_tools(mcp_settings=settings)
            assert guarded.name == tool.name and not guarded.active
        with pytest.raises(ftm.MCPInitError, match="share tool namespace"):
            await manager.enable_mcp_server(namespace, config, timeout=5)
    finally:
        await manager.disable_mcp_server(server, timeout=5)


@pytest.mark.asyncio
async def test_mcp_shutdown_cleanup_survives_late_cancellation(monkeypatch):
    """A cancellation arriving mid-cleanup must not abort the cleanup."""
    manager = FunctionToolManager()
    cleanup_calls = []

    async def fake_connect(self, config, name):
        pass

    async def fake_list_tools(self):
        self.tools = []

    async def fake_cleanup(self):
        cleanup_calls.append(asyncio.current_task())
        if len(cleanup_calls) == 1:
            raise asyncio.CancelledError()

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "list_tools_and_save", fake_list_tools)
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
        pass

    async def fake_list_tools(self):
        # Tool names must be strings to be sanitized for the LLM API.
        self.tools = [SimpleNamespace(name=123, description="", inputSchema={})]

    async def fake_cleanup(self):
        cleanup_calls.append(self)

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", fake_connect)
    monkeypatch.setattr(ftm.MCPClient, "list_tools_and_save", fake_list_tools)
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

    async def fake_enable_mcp_server(name, config, **kwargs):
        enabled_servers.append((name, config))

    def save_config(config):
        saved_configs.append(config)
        return True

    monkeypatch.setattr(ftm.aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(
        manager,
        "load_mcp_config",
        lambda **kwargs: saved_configs[-1] if saved_configs else default_config,
    )
    monkeypatch.setattr(manager, "save_mcp_config", save_config)
    monkeypatch.setattr(manager, "enable_mcp_server", fake_enable_mcp_server)

    def reject_reuse(names):
        assert names == {"valid"}
        raise ValueError("confirmation required")

    with pytest.raises(ValueError, match="confirmation required"):
        await manager.sync_modelscope_mcp_servers("token", before_save=reject_reuse)
    assert not saved_configs and not enabled_servers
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
