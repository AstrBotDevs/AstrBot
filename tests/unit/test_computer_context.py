"""Exercise the public computer handle of a real AstrAgentContext."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.core.agent.runtime import AgentPermissions
from astrbot.core.astr_agent_runtime import computer_access as util
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.computer.providers.local import LocalBooter
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.star.context import Context


@pytest.fixture
def agent():
    host = Mock(spec=Context)
    settings = {
        "computer_use_runtime": "local",
        "computer_use_local_permissions": {
            "member": {"allow_execution": False, "filesystem_scope": "workspace"}
        },
    }
    host.get_config.return_value = {"provider_settings": settings}
    event = Mock(spec=AstrMessageEvent)
    event.unified_msg_origin = "test:FriendMessage:alice"
    event.get_sender_id.return_value = "alice"
    # The caller's captured permissions take precedence over the event role.
    event.role = "admin"
    ctx = AstrAgentContext(context=host, event=event, permissions=AgentPermissions())
    return ctx, settings


@pytest.mark.asyncio
async def test_retained_computer_applies_file_policy_without_booting(
    agent, tmp_path, monkeypatch
):
    ctx, settings = agent
    root = tmp_path / "project"
    monkeypatch.setattr(
        util, "workspace_root_for_context", AsyncMock(return_value=root)
    )
    booter = AsyncMock(side_effect=AssertionError("Unexpected provider acquisition"))
    monkeypatch.setattr(util, "get_booter", booter)

    computer = ctx.computer
    files = computer.workspace
    assert not root.exists()
    policy = settings["computer_use_local_permissions"]["member"]
    policy["allow_execution"] = True
    probe = Mock(
        side_effect=AssertionError("File access must not probe a process sandbox")
    )
    monkeypatch.setattr(util, "get_process_sandbox_status", probe)
    await files.write("example.txt", "original")
    assert await files.edit("example.txt", "original", "updated") == 1
    assert await computer.fs.read("example.txt") == "updated"
    with pytest.raises(PermissionError):
        await computer.fs.write("../sibling.txt", "outside")
    probe.assert_not_called()
    policy["allow_execution"] = False
    with pytest.raises(PermissionError):
        await computer.exec("echo blocked")
    with pytest.raises(PermissionError):
        await computer.python("pass")
    settings["computer_use_local_permissions"]["member"]["filesystem_scope"] = "none"
    with pytest.raises(PermissionError):
        await files.read("example.txt")
    booter.assert_not_awaited()


@pytest.mark.asyncio
async def test_context_execution_uses_workspace_and_rechecks_changes(
    agent, tmp_path, monkeypatch
):
    ctx, settings = agent
    policy = settings["computer_use_local_permissions"]["member"]
    policy.update(allow_execution=True, allow_network=True, filesystem_scope="host")
    provider = LocalBooter()
    monkeypatch.setattr(util, "get_booter", AsyncMock(return_value=provider))
    monkeypatch.setattr(
        util, "workspace_root_for_context", AsyncMock(return_value=tmp_path)
    )
    computer = ctx.computer
    await computer.workspace.write("message.txt", "hello")
    try:
        result = await computer.exec("echo workspace > shell.txt")
        assert result["exit_code"] == 0
        assert (await computer.workspace.read("shell.txt")).strip() == "workspace"
        await computer.python(
            "from pathlib import Path; Path('result.txt').write_text(Path('message.txt').read_text().upper())"
        )
        assert await computer.workspace.read("result.txt") == "HELLO"

        async def revoke_during_lookup(_):
            policy["allow_execution"] = False
            return tmp_path

        monkeypatch.setattr(util, "workspace_root_for_context", revoke_during_lookup)
        with pytest.raises(PermissionError):
            await computer.python("pass")
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_context_rechecks_execution_after_remote_boot(agent, monkeypatch):
    ctx, settings = agent
    settings.update(computer_use_runtime="sandbox", computer_use_require_admin=False)
    execute = AsyncMock()

    async def acquire(*_):
        settings["computer_use_require_admin"] = True
        return SimpleNamespace(shell=SimpleNamespace(exec=execute))

    monkeypatch.setattr(util, "get_booter", acquire)
    with pytest.raises(PermissionError):
        await ctx.computer.exec("echo denied")
    execute.assert_not_awaited()
