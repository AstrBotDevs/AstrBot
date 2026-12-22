"""MCP registry writes, profile references and live connections."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from mcp import ListToolsResult, Tool

from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.provider import func_tool_manager as ftm
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.dashboard.services.config_service import ConfigProfileService
from astrbot.dashboard.services.tools_service import (
    McpNameReuseError,
    ToolsService,
    ToolsServiceError,
)


@pytest_asyncio.fixture
async def connected_mcp_server(monkeypatch, temp_data_dir):
    """Run the real lifecycle with an offline endpoint identified by its tool."""
    monkeypatch.setenv("ASTRBOT_ROOT", str(temp_data_dir.parent))
    manager = FunctionToolManager()
    old = {"url": "https://old.invalid", "active": True}
    new = {"url": "https://new.invalid", "active": True}
    monkeypatch.setattr(
        manager, "_fetch_modelscope_servers", AsyncMock(return_value={"valid": new})
    )
    assert manager.save_mcp_config({"mcpServers": {"valid": old}})

    async def connect(client, config, name):
        tool = Tool(name="old" if config == old else "new", inputSchema={})
        client.session = SimpleNamespace(
            list_tools=AsyncMock(return_value=ListToolsResult(tools=[tool]))
        )

    monkeypatch.setattr(ftm.MCPClient, "connect_to_server", connect)
    monkeypatch.setattr(ftm.MCPClient, "cleanup", AsyncMock())
    monkeypatch.setattr(ftm, "legacy_setting", AsyncMock(return_value=[]))
    monkeypatch.setattr(ftm, "global_settings", AsyncMock(return_value={}))
    host = SimpleNamespace(
        agent_configs=SimpleNamespace(lock=asyncio.Lock()),
        astrbot_config_mgr=SimpleNamespace(confs={}),
        provider_manager=SimpleNamespace(llm_tools=manager),
    )
    await manager.enable_mcp_server("valid", old)
    try:
        yield ToolsService(host)
    finally:
        await manager.disable_mcp_server()


@pytest.mark.asyncio
async def test_modelscope_replaces_running_server(connected_mcp_server):
    service = connected_mcp_server
    manager = service.tool_mgr
    previous = manager.get_func("mcp__valid__old")
    await service.sync_provider({"name": "modelscope", "access_token": "token"})
    assert (
        manager.load_mcp_config()["mcpServers"]["valid"]["url"] == "https://new.invalid"
    )
    assert not previous.active
    assert manager.get_full_tool_set().names() == ["mcp__valid__new"]
    current = manager.mcp_client_dict["valid"]
    await service.sync_provider({"name": "modelscope", "access_token": "token"})
    assert manager.mcp_client_dict["valid"] is current


@pytest.mark.asyncio
async def test_modelscope_failed_save_keeps_connection(
    connected_mcp_server, monkeypatch
):
    service = connected_mcp_server
    manager = service.tool_mgr
    original = manager.mcp_client_dict["valid"]

    def fail_write(config, stream, **kwargs):
        stream.write("{")
        raise OSError("disk full")

    monkeypatch.setattr(ftm.json, "dump", fail_write)
    with pytest.raises(ToolsServiceError, match="save"):
        await service.sync_provider({"name": "modelscope", "access_token": "token"})
    assert (
        manager.load_mcp_config()["mcpServers"]["valid"]["url"] == "https://old.invalid"
    )
    assert manager.mcp_client_dict["valid"] is original
    assert manager.get_full_tool_set().names() == ["mcp__valid__old"]


@pytest.mark.asyncio
async def test_readding_server_during_shutdown(connected_mcp_server, monkeypatch):
    service = connected_mcp_server
    manager = service.tool_mgr
    closing = asyncio.Event()
    added = asyncio.Event()
    save = manager.save_mcp_config

    async def cleanup():
        closing.set()
        await added.wait()

    def save_config(config):
        if "valid" in config["mcpServers"]:
            added.set()
        return save(config)

    monkeypatch.setattr(manager.mcp_client_dict["valid"], "cleanup", cleanup)
    monkeypatch.setattr(manager, "test_mcp_server_connection", AsyncMock())
    monkeypatch.setattr(manager, "save_mcp_config", save_config)

    async def replace():
        await closing.wait()
        await service.add_mcp_server({"name": "valid", "url": "https://new.invalid"})

    async with asyncio.timeout(5):
        await asyncio.gather(service.delete_mcp_server({"name": "valid"}), replace())
    assert manager.get_full_tool_set().names() == ["mcp__valid__new"]


@pytest.mark.asyncio
async def test_disabled_replacement_supersedes_pending_start(
    connected_mcp_server, monkeypatch
):
    service = connected_mcp_server
    manager = service.tool_mgr
    starting, deleted, replaced = asyncio.Event(), asyncio.Event(), asyncio.Event()
    enable, save = manager.enable_mcp_server, manager.save_mcp_config

    async def pause_start(*args, **kwargs):
        starting.set()
        await replaced.wait()
        await enable(*args, **kwargs)

    def save_config(config):
        if "valid" not in config["mcpServers"]:
            deleted.set()
        elif deleted.is_set():
            replaced.set()
        return save(config)

    monkeypatch.setattr(manager, "enable_mcp_server", pause_start)
    monkeypatch.setattr(manager, "save_mcp_config", save_config)
    async with asyncio.timeout(5):
        edit = asyncio.create_task(
            service.update_mcp_server(
                {"name": "valid", "url": "https://pending.invalid"}
            )
        )
        await starting.wait()
        delete = asyncio.create_task(service.delete_mcp_server({"name": "valid"}))
        await deleted.wait()
        await service.add_mcp_server(
            {"name": "valid", "url": "https://new.invalid", "active": False}
        )
        await asyncio.gather(edit, delete)
    assert "valid" not in manager.mcp_client_dict
    assert manager.get_full_tool_set().empty()


@pytest.mark.asyncio
async def test_mcp_name_reuse_waits_for_profile_creation(
    temp_data_dir, monkeypatch
) -> None:
    """A profile being persisted must not silently select a replacement account."""
    monkeypatch.setenv("ASTRBOT_ROOT", str(temp_data_dir.parent))
    tools = FunctionToolManager()
    original = {"url": "https://team.invalid", "active": False}
    assert tools.save_mcp_config({"mcpServers": {"team": original}})
    persisting = asyncio.Event()
    replacing = asyncio.Event()

    async def save_metadata(_key, _value) -> None:
        persisting.set()
        await replacing.wait()
        assert tools.load_mcp_config()["mcpServers"].get("team") == original

    prefs = SimpleNamespace(
        global_get=AsyncMock(return_value={}), global_put=save_metadata
    )
    manager = AstrBotConfigManager({}, None, prefs)
    await manager.initialize()
    host = SimpleNamespace(
        astrbot_config_mgr=manager,
        provider_manager=SimpleNamespace(llm_tools=tools),
        agent_configs=SimpleNamespace(lock=asyncio.Lock()),
        agent_runtimes={},
        reload_pipeline_scheduler=AsyncMock(),
    )
    profiles = ConfigProfileService(host, runtime={})
    servers = ToolsService(host)

    async def replace_server() -> dict[str, list[str]] | None:
        await persisting.wait()
        replacing.set()
        await servers.delete_mcp_server({"name": "team"})
        with pytest.raises(McpNameReuseError) as conflict:
            await servers.add_mcp_server(
                {"name": "team", "url": "https://personal.invalid", "active": False}
            )
        return conflict.value.profiles

    selection = {"mode": "selected", "servers": ["team"]}
    async with asyncio.timeout(5):
        created, affected = await asyncio.gather(
            profiles.create_profile("Work", {"mcp": selection}), replace_server()
        )
    assert affected == {"team": [f"Work ({created['conf_id']})"]}
    assert "team" not in tools.load_mcp_config()["mcpServers"]


@pytest.mark.asyncio
async def test_modelscope_does_not_replace_unreadable_registry(connected_mcp_server):
    service = connected_mcp_server
    path = Path(service.tool_mgr.mcp_config_path)
    path.write_text('{"mcpServers":', encoding="utf-8")
    with pytest.raises(ToolsServiceError):
        await service.sync_provider({"name": "modelscope", "access_token": "token"})
    assert path.read_text(encoding="utf-8") == '{"mcpServers":'
    assert service.tool_mgr.get_full_tool_set().names() == ["mcp__valid__old"]


@pytest.mark.asyncio
async def test_modelscope_validates_names_before_saving_batch(
    connected_mcp_server, monkeypatch
):
    service = connected_mcp_server
    manager = service.tool_mgr
    config = manager.load_mcp_config()
    name = "modelscope/demo"
    incoming = {
        key: {"url": "https://new.invalid"}
        for key in ("valid", name, ftm.MCPTool.server_namespace(name))
    }
    monkeypatch.setattr(
        manager, "_fetch_modelscope_servers", AsyncMock(return_value=incoming)
    )
    with pytest.raises(ToolsServiceError, match="namespace"):
        await service.sync_provider({"name": "modelscope", "access_token": "token"})
    assert manager.load_mcp_config() == config
    assert manager.get_full_tool_set().names() == ["mcp__valid__old"]
