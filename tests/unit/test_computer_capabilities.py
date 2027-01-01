"""Provider-independent tool discovery, startup and host access boundaries."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from astrbot.core.astr_agent_runtime.computer_access import get_booter
from astrbot.core.astr_agent_runtime.main_agent.computer_use import _apply_sandbox_tools
from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
from astrbot.core.astr_agent_runtime.tools.computer_tools import build_computer_tools
from astrbot.core.computer import computer_client
from astrbot.core.computer.base import ComputerBooter
from astrbot.core.computer.providers.registry import SANDBOX_PROVIDERS, SandboxProvider
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.context import Context
from astrbot.core.workspace import LocalAccess, LocalPermissionPolicy, bind_workspace


def test_tools_and_instructions_follow_capabilities_across_providers(monkeypatch):
    """A provider with both GUI and browser support gets both tool groups."""
    profile = ("browser", "mouse", "screenshot", "keyboard", "filesystem")
    services = frozenset({"download"})
    session_id = "capability-parity"

    def unexpected_boot(*_):
        pytest.fail("Building tools must not instantiate a computer")

    monkeypatch.setitem(
        SANDBOX_PROVIDERS,
        "other",
        SandboxProvider(unexpected_boot, frozenset(profile) | services),
    )
    results = []
    for name in ("other", "cua", "shipyard_neo"):
        if name != "other":
            monkeypatch.setitem(
                computer_client.session_booter,
                session_id,
                SimpleNamespace(
                    provider_name=name, capabilities=profile, services=services
                ),
            )
        request = ProviderRequest()
        config = MainAgentBuildConfig(
            tool_call_timeout=60,
            computer_use_runtime="sandbox",
            sandbox_cfg={"booter": name},
        )
        prompt = _apply_sandbox_tools(config, request, session_id)
        assert request.func_tool is not None
        handoff = build_computer_tools(
            "sandbox", name, session_id=session_id, for_handoff=True
        )
        results.append((set(request.func_tool.names()), prompt, set(handoff)))

    assert results[0] == results[1] == results[2]
    names, prompt, delegated = results[0]
    assert {
        "astrbot_execute_browser",
        "astrbot_cua_screenshot",
        "astrbot_cua_keyboard_type",
        "astrbot_cua_mouse_click",
        "astrbot_download_file",
    } <= names
    assert names.isdisjoint(
        {
            "astrbot_upload_file",
            "astrbot_execute_shell",
            "astrbot_create_skill_candidate",
        }
    )
    assert "astrbot_cua_mouse_click" in prompt and "astrbot_execute_shell" not in prompt
    assert (
        "astrbot_cua_screenshot" in delegated
        and "astrbot_execute_browser" not in delegated
    )


@pytest.mark.asyncio
async def test_files_only_sandbox_can_boot_and_refresh_without_shell(monkeypatch):
    """Skill publication cannot assume a filesystem profile has a shell."""
    from astrbot.core.skills.sandbox_sync import sync_skills_to_active_sandboxes

    class FilesOnly(ComputerBooter):
        provider_name = "files-only"
        services = frozenset({"skill_sync", "upload"})
        boots = 0

        @property
        def capabilities(self):
            return ("filesystem",)

        @property
        def shell(self):
            pytest.fail("Shell access on a file-only profile")

        async def boot(self, session_id):
            self.boots += 1

        async def available(self):
            return True

    provider = FilesOnly()
    monkeypatch.setattr(computer_client, "session_booter", {})
    monkeypatch.setitem(
        SANDBOX_PROVIDERS,
        provider.provider_name,
        SandboxProvider(lambda *_: provider, frozenset({"filesystem", "shell"})),
    )
    settings = {
        "computer_use_runtime": "sandbox",
        "sandbox": {"booter": provider.provider_name},
    }
    host = Mock(spec=Context)
    host.get_config.return_value = {"provider_settings": settings}
    assert await get_booter(host, "files") is provider
    await sync_skills_to_active_sandboxes()
    assert await get_booter(host, "files") is provider
    assert provider.boots == 1
    tools = build_computer_tools("sandbox", provider.provider_name, session_id="files")
    assert "astrbot_file_read_tool" in tools
    assert "astrbot_execute_shell" not in tools


@pytest.mark.asyncio
async def test_declared_capabilities_cannot_grant_host_access(tmp_path):
    """Even a matching name and host capability list confer no host trust."""

    class Untrusted(ComputerBooter):
        provider_name = "local"

        @property
        def capabilities(self):
            return ("filesystem", "shell", "python", "shell_session", "host")

    provider = Untrusted()
    access = LocalAccess(
        LocalPermissionPolicy(True, True, "host"),
        "session",
        "owner",
        True,
        lambda: True,
    )
    with pytest.raises(PermissionError, match="host directory"):
        await bind_workspace(provider, root=tmp_path, access=access)
