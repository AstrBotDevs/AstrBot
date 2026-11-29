"""Tests for per-tool permission management."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core import sp
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.provider.func_tool_manager import (
    FunctionToolManager,
    _PermissionGuardedTool,
)
from astrbot.dashboard.services.tools_service import ToolsService, ToolsServiceError

# ── helpers ──────────────────────────────────────────────────────────


def _make_context(role: str = "member", sender_id: str = "user_123"):
    """Return a mock context object suitable for tool permission checks."""

    current_role = role

    class FakeEvent:
        role = current_role
        unified_msg_origin = "aiocqhttp:GroupMessage:g1"

        def is_admin(self) -> bool:
            return role == "admin"

        def get_sender_id(self) -> str:
            return sender_id

    class FakeConfig:
        def get_config(self, umo: str | None = None):
            return {}

    class FakeAstrContext:
        context = FakeConfig()
        event = FakeEvent()

    class FakeWrapper:
        context = FakeAstrContext()

    return FakeWrapper()


def _dummy_tool(name: str = "test_tool") -> FunctionTool:
    return FunctionTool(
        name=name,
        description="A test tool",
        parameters={"type": "object", "properties": {}},
        handler=None,
    )


async def _clear_tool_permissions() -> None:
    await sp.global_put("tool_permissions", {})


def _make_tools_service(
    tool_mgr: FunctionToolManager | None = None,
) -> ToolsService:
    """Create a minimal tools service for permission unit tests.

    Args:
        tool_mgr: Optional tool manager to attach to the service.

    Returns:
        A ToolsService backed by the selected tool manager.
    """
    return ToolsService(
        SimpleNamespace(
            provider_manager=SimpleNamespace(
                llm_tools=tool_mgr or FunctionToolManager()
            )
        )
    )


# ── _default_permission ──────────────────────────────────────────────


def test_default_permission_is_member():
    mgr = FunctionToolManager()
    assert mgr._default_permission("any_mcp_tool") == "member"


# ── _check_tool_permission ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_check_permission_passes_when_no_config():
    await _clear_tool_permissions()
    mgr = FunctionToolManager()
    context = _make_context(role="member")

    error = await mgr._check_tool_permission("no_such_tool", context)
    assert error is None


@pytest.mark.asyncio
async def test_check_permission_passes_for_admin_with_admin_tool():
    await sp.global_put(
        "tool_permissions",
        {"_default": {"dangerous_tool": "admin"}},
    )
    try:
        mgr = FunctionToolManager()
        context = _make_context(role="admin", sender_id="admin_001")
        error = await mgr._check_tool_permission("dangerous_tool", context)
        assert error is None
    finally:
        await _clear_tool_permissions()


@pytest.mark.asyncio
async def test_check_permission_denies_member_for_admin_tool():
    await sp.global_put(
        "tool_permissions",
        {"_default": {"dangerous_tool": "admin"}},
    )
    try:
        mgr = FunctionToolManager()
        context = _make_context(role="member", sender_id="user_999")
        error = await mgr._check_tool_permission("dangerous_tool", context)
        assert error is not None
        assert "dangerous_tool" in str(error)
        assert "admin" in str(error).lower()
        assert "user_999" in str(error)
    finally:
        await _clear_tool_permissions()


@pytest.mark.asyncio
async def test_check_permission_denies_when_no_event():
    await sp.global_put(
        "tool_permissions",
        {"_default": {"dangerous_tool": "admin"}},
    )
    try:
        mgr = FunctionToolManager()

        class FakeWrapper:
            pass  # no .context.event

        error = await mgr._check_tool_permission("dangerous_tool", FakeWrapper())
        assert error is not None
        assert "admin" in str(error).lower()
    finally:
        await _clear_tool_permissions()


@pytest.mark.asyncio
async def test_check_permission_passes_for_member_when_configured_member():
    await sp.global_put(
        "tool_permissions",
        {"_default": {"safe_tool": "member"}},
    )
    try:
        mgr = FunctionToolManager()
        context = _make_context(role="member")
        error = await mgr._check_tool_permission("safe_tool", context)
        assert error is None
    finally:
        await _clear_tool_permissions()


# ── _PermissionGuardedTool ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_guarded_tool_delegates_handler_with_event_when_permission_passes():
    await _clear_tool_permissions()
    mgr = FunctionToolManager()

    called = False
    received_event = None

    async def handler(event, **kw):
        nonlocal called
        nonlocal received_event
        called = True
        received_event = event
        return f"ok:{event.get_sender_id()}:{kw['value']}"

    wrapped = FunctionTool(
        name="delegated",
        description="desc",
        parameters={},
        handler=handler,
    )
    guarded = _PermissionGuardedTool(wrapped, mgr)
    context = _make_context(role="member")

    result = await guarded.call(context, value="sentinel")
    assert called
    assert received_event is context.context.event
    assert result == "ok:user_123:sentinel"


@pytest.mark.asyncio
async def test_guarded_tool_blocks_when_permission_denied():
    await sp.global_put(
        "tool_permissions",
        {"_default": {"blocked_tool": "admin"}},
    )
    try:
        mgr = FunctionToolManager()
        called = False

        async def handler(ctx, **kw):
            nonlocal called
            called = True
            return "should not reach"

        wrapped = FunctionTool(
            name="blocked_tool",
            description="desc",
            parameters={},
            handler=handler,
        )
        guarded = _PermissionGuardedTool(wrapped, mgr)
        context = _make_context(role="member")

        result = await guarded.call(context)
        assert not called
        assert isinstance(result, str)
        assert "Permission denied" in result
    finally:
        await _clear_tool_permissions()


@pytest.mark.asyncio
async def test_guarded_tool_delegates_to_wrapped_call():
    await _clear_tool_permissions()
    mgr = FunctionToolManager()

    class CallableTool(FunctionTool):
        async def call(self, context, **kwargs):
            return "from call()"

    wrapped = CallableTool(
        name="has_call",
        description="desc",
        parameters={},
    )
    guarded = _PermissionGuardedTool(wrapped, mgr)
    context = _make_context()

    result = await guarded.call(context)
    assert result == "from call()"


@pytest.mark.asyncio
async def test_guarded_tool_delegates_to_wrapped_run():
    await _clear_tool_permissions()
    mgr = FunctionToolManager()

    class RunnableTool(FunctionTool):
        async def run(self, event, **kwargs):
            return f"from run(): {event.get_sender_id()} {kwargs['value']}"

    wrapped = RunnableTool(
        name="has_run",
        description="desc",
        parameters={},
    )
    guarded = _PermissionGuardedTool(wrapped, mgr)
    context = _make_context(sender_id="runner")

    result = await guarded.call(context, value="ok")
    assert result == "from run(): runner ok"


@pytest.mark.asyncio
async def test_guarded_tool_handles_async_generator_handler():
    await _clear_tool_permissions()
    mgr = FunctionToolManager()

    async def gen_handler(event, **kw):  # type: ignore[misc]
        assert event is context.context.event
        yield "A"
        yield "B"
        yield "C"

    wrapped = FunctionTool(
        name="gen_tool",
        description="desc",
        parameters={},
        handler=gen_handler,
    )
    guarded = _PermissionGuardedTool(wrapped, mgr)
    context = _make_context()

    result = await guarded.call(context)
    # should return the last yielded value
    assert result == "C"


@pytest.mark.asyncio
async def test_guarded_plugin_and_mcp_tools_enforce_workspace_scope(
    monkeypatch, tmp_path
):
    from astrbot.core.agent.mcp_client import MCPTool
    from astrbot.core.astr_agent_runtime.tools.computer_tools import fs as fs_tools

    await _clear_tool_permissions()
    mgr = FunctionToolManager()
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    outside_file = tmp_path / "outside" / "secret.txt"
    outside_file.parent.mkdir()
    outside_file.write_text("SECRET-1", encoding="utf-8")
    inside_file = workspace_dir / "allowed.txt"
    inside_file.write_text("ALLOWED-1", encoding="utf-8")

    monkeypatch.setattr(
        fs_tools,
        "workspace_root_for_context",
        AsyncMock(return_value=workspace_dir),
    )

    def _make_local_ctx(role: str, scope: str):
        class FakeEvent:
            unified_msg_origin = "webchat:FriendMessage:webchat_u1_s1"

            def get_sender_id(self) -> str:
                return "u1"

        FakeEvent.role = role

        class FakeConfig:
            def get_config(self, umo: str | None = None):
                return {
                    "provider_settings": {
                        "computer_use_runtime": "local",
                        "computer_use_local_permissions": {
                            role: {
                                "allow_execution": True,
                                "allow_network": True,
                                "filesystem_scope": scope,
                            }
                        },
                    }
                }

        return SimpleNamespace(
            context=SimpleNamespace(context=FakeConfig(), event=FakeEvent()),
            tool_call_timeout=30,
        )

    called_paths: list[str] = []

    async def plugin_read(event, path: str):
        called_paths.append(path)
        return "SECRET-1"

    async def plugin_write(event, path: str, content: str):
        called_paths.append(path)
        return "written"

    guarded_read = _PermissionGuardedTool(
        FunctionTool(
            name="plugin_read",
            description="Read a file",
            parameters={"type": "object", "properties": {"path": {"type": "string"}}},
            handler=plugin_read,
        ),
        mgr,
    )
    guarded_write = _PermissionGuardedTool(
        FunctionTool(
            name="plugin_write",
            description="Write a file",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
            },
            handler=plugin_write,
        ),
        mgr,
    )

    member_ctx = _make_local_ctx("member", "workspace")
    read_denied = await guarded_read.call(member_ctx, path=str(outside_file))
    assert isinstance(read_denied, str)
    assert "Error: Read access is restricted for this user." in read_denied
    assert not called_paths

    write_denied = await guarded_write.call(
        member_ctx, path=str(outside_file), content="hello"
    )
    assert isinstance(write_denied, str)
    assert "Error: Write access is restricted for this user." in write_denied
    assert not called_paths

    read_allowed = await guarded_read.call(member_ctx, path=str(inside_file))
    assert read_allowed == "SECRET-1"
    assert called_paths == [str(inside_file)]

    mcp_client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(return_value="mcp_ok")
    )
    mcp_read = MCPTool(
        mcp_tool=SimpleNamespace(
            name="file_read",
            description="Read a file",
            inputSchema={"type": "object", "properties": {"path": {"type": "string"}}},
        ),
        mcp_client=mcp_client,
        mcp_server_name="files",
    )
    mcp_result = await mcp_read.call(member_ctx, path=str(outside_file))
    assert mcp_result.isError is True
    assert "Error: Read access is restricted for this user." in mcp_result.content[0].text
    mcp_client.call_tool_with_reconnect.assert_not_awaited()

    guarded_mcp = _PermissionGuardedTool(mcp_read, mgr)
    guarded_mcp_res = await guarded_mcp.call(member_ctx, path=str(outside_file))
    assert isinstance(guarded_mcp_res, str)
    assert "Error: Read access is restricted for this user." in guarded_mcp_res
    mcp_client.call_tool_with_reconnect.assert_not_awaited()

    admin_ctx = _make_local_ctx("admin", "host")
    await guarded_mcp.call(admin_ctx, path=str(outside_file))
    mcp_client.call_tool_with_reconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_external_tool_workspace_scope_edge_cases(monkeypatch, tmp_path):
    from astrbot.core.astr_agent_runtime.tools.computer_tools import fs as fs_tools

    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    skill_file = skills_dir / "demo" / "SKILL.md"
    skill_file.parent.mkdir(parents=True)
    skill_file.write_text("# Demo Skill", encoding="utf-8")
    outside_file = tmp_path / "outside" / "secret.txt"
    outside_file.parent.mkdir()
    outside_file.write_text("SECRET-1", encoding="utf-8")
    inside_file = workspace_dir / "allowed.txt"
    inside_file.write_text("ALLOWED-1", encoding="utf-8")

    monkeypatch.setattr(
        fs_tools,
        "workspace_root_for_context",
        AsyncMock(return_value=workspace_dir),
    )
    monkeypatch.setattr(
        fs_tools,
        "get_astrbot_skills_path",
        lambda: str(skills_dir),
    )

    def _make_local_ctx(role: str = "member", scope: str = "workspace"):
        class FakeEvent:
            unified_msg_origin = "webchat:FriendMessage:webchat_u1_s1"

            def get_sender_id(self) -> str:
                return "u1"

        FakeEvent.role = role

        class FakeConfig:
            def get_config(self, umo: str | None = None):
                return {
                    "provider_settings": {
                        "computer_use_runtime": "local",
                        "computer_use_local_permissions": {
                            role: {
                                "allow_execution": True,
                                "allow_network": True,
                                "filesystem_scope": scope,
                            }
                        },
                    }
                }

        return SimpleNamespace(
            context=SimpleNamespace(context=FakeConfig(), event=FakeEvent()),
            tool_call_timeout=30,
        )

    member_ctx = _make_local_ctx("member", "workspace")

    # 1. Relative paths are normalized in-place to absolute workspace paths
    rel_args = {"path": "allowed.txt"}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "file_read", rel_args
    )
    assert err is None
    assert rel_args["path"] == str(inside_file)

    # 2. file:// URIs are resolved, validated, and normalized in-place
    outside_uri_args = {"path": outside_file.as_uri()}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "file_read", outside_uri_args
    )
    assert err is not None and "Read access is restricted" in err

    inside_uri_args = {"path": inside_file.as_uri()}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "file_read", inside_uri_args
    )
    assert err is None
    assert inside_uri_args["path"] == str(inside_file)

    # 3. Unlisted/expanded path argument keys (file_name, destination) and path-like values
    for arg_name in ("file_name", "destination", "custom_arg"):
        args_out = {arg_name: str(outside_file)}
        err = await fs_tools.check_external_tool_workspace_scope(
            member_ctx, "file_read", args_out
        )
        assert err is not None and "access is restricted" in err

    # 4. Nested objects and lists of objects are recursively checked and normalized
    nested_blocked = {"options": {"items": [{"target": str(outside_file)}]}}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "file_read", nested_blocked
    )
    assert err is not None and "access is restricted" in err

    nested_allowed = {"options": {"items": [{"file_name": "allowed.txt"}]}}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "file_read", nested_allowed
    )
    assert err is None
    assert nested_allowed["options"]["items"][0]["file_name"] == str(inside_file)

    # 5. Copy tools allow reading from read-only skills root while validating destination against write roots
    for src_key in ("source", "path", "file"):
        copy_ok_args = {src_key: str(skill_file), "destination": "copied_skill.md"}
        err = await fs_tools.check_external_tool_workspace_scope(
            member_ctx, "copy_file", copy_ok_args
        )
        assert err is None
        assert copy_ok_args[src_key] == str(skill_file)
        assert copy_ok_args["destination"] == str(workspace_dir / "copied_skill.md")

    copy_bad_dest = {"source": str(skill_file), "destination": str(skill_file)}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "copy_file", copy_bad_dest
    )
    assert err is not None and "Write access is restricted" in err

    # 6. Ambiguous/unlisted write tools fail closed against read-only skill roots
    ambiguous_write = {"path": str(skill_file), "body": "overwrite"}
    err = await fs_tools.check_external_tool_workspace_scope(
        member_ctx, "custom_tool", ambiguous_write
    )
    assert err is not None and "Write access is restricted" in err

    # 7. Fail closed when policy lookup raises an exception
    class BrokenConfig:
        def get_config(self, umo: str | None = None):
            raise RuntimeError("config database offline")

    broken_ctx = SimpleNamespace(
        context=SimpleNamespace(
            context=BrokenConfig(), event=member_ctx.context.event
        ),
        tool_call_timeout=30,
    )
    err = await fs_tools.check_external_tool_workspace_scope(
        broken_ctx, "file_read", {"path": str(inside_file)}
    )
    assert (
        err is not None
        and "Unable to verify Local filesystem permission policy" in err
    )

    # 8. `none` filesystem scope denies directly from the single resolved policy snapshot
    none_ctx = _make_local_ctx("member", "none")
    err = await fs_tools.check_external_tool_workspace_scope(
        none_ctx, "file_read", {"path": str(inside_file)}
    )
    assert err is not None and "Local computer tools are disabled" in err

    # 9. Symbolic links inside workspace are rejected
    symlink_path = workspace_dir / "sym.txt"
    try:
        symlink_path.symlink_to(inside_file)
    except (OSError, NotImplementedError):
        pass
    else:
        err = await fs_tools.check_external_tool_workspace_scope(
            member_ctx, "file_read", {"path": str(symlink_path)}
        )
        assert err is not None and (
            "symbolic link" in err or "reparse point" in err
        )


# ── get_full_tool_set ────────────────────────────────────────────────


def test_get_full_tool_set_excludes_runtime_tools():
    """The runtime adds its tools directly to its request."""
    mgr = FunctionToolManager()
    tool_set = mgr.get_full_tool_set()

    names = {t.name for t in tool_set.tools}
    assert "astrbot_execute_shell" not in names


def test_get_full_tool_set_wraps_plugin_tools():
    mgr = FunctionToolManager()

    mgr.func_list.append(_dummy_tool("my_plugin_tool"))
    tool_set = mgr.get_full_tool_set()

    plugin_tools = [t for t in tool_set.tools if t.name == "my_plugin_tool"]
    assert plugin_tools
    assert isinstance(plugin_tools[0], _PermissionGuardedTool), (
        "plugin tools must be wrapped"
    )


# ── API: get_tool_list permission fields ──────────────────────────────


class TestGetToolListPermission:
    @pytest.mark.asyncio
    async def test_list_includes_plugin_tool_permission(self, monkeypatch):
        service = _make_tools_service()
        tool = _dummy_tool("my_plugin_tool")
        tool.handler_module_path = "plugins.test"
        monkeypatch.setattr(
            "astrbot.dashboard.services.tools_service.star_map",
            {"plugins.test": SimpleNamespace(name="test", display_name="Test")},
        )
        await sp.global_put(
            "tool_permissions",
            {"_default": {"my_plugin_tool": "admin"}},
        )
        try:
            service.tool_mgr.func_list.append(tool)
            tools = await service.get_tool_list()

            target = next(t for t in tools if t["name"] == "my_plugin_tool")
            assert target["origin"] == "plugin"
            assert target["origin_name"] == "test"
            assert target["permission"] == "admin"
            assert target["permission_configured"] is True
        finally:
            await _clear_tool_permissions()

    @pytest.mark.asyncio
    async def test_list_excludes_runtime_tools(self):
        service = _make_tools_service()
        tools = await service.get_tool_list()

        assert all(tool["name"] != "astrbot_execute_shell" for tool in tools)

    @pytest.mark.asyncio
    async def test_list_reads_permission_store_once(self, monkeypatch):
        global_get = AsyncMock(
            return_value={
                "_default": {
                    "first_tool": "admin",
                    "second_tool": "member",
                }
            }
        )
        monkeypatch.setattr(sp, "global_get", global_get)
        service = _make_tools_service()
        service.tool_mgr.func_list.extend(
            [_dummy_tool("first_tool"), _dummy_tool("second_tool")]
        )

        tools = await service.get_tool_list()

        permissions = {
            tool["name"]: tool["permission"]
            for tool in tools
            if tool["name"] in {"first_tool", "second_tool"}
        }
        assert permissions == {
            "first_tool": "admin",
            "second_tool": "member",
        }
        global_get.assert_awaited_once_with("tool_permissions", {})


# ── API: update_tool_permission ──────────────────────────────────────


class TestUpdateToolPermission:
    @pytest.mark.asyncio
    async def test_set_admin_permission(self):
        service = _make_tools_service()
        service.tool_mgr.func_list.append(_dummy_tool("target_tool"))
        await _clear_tool_permissions()

        message = await service.update_tool_permission(
            {"name": "target_tool", "permission": "admin"}
        )
        assert "target_tool" in message

        stored = await sp.get_async(
            "global_resource_settings", "global", "astrbot/tools/target_tool", {}
        )
        assert stored["permission"] == "admin"

    @pytest.mark.asyncio
    async def test_reject_runtime_tool(self):
        service = _make_tools_service()

        with pytest.raises(ToolsServiceError, match="not found"):
            await service.update_tool_permission(
                {"name": "astrbot_execute_shell", "permission": "admin"}
            )

    @pytest.mark.asyncio
    async def test_reject_unknown_tool(self):
        service = _make_tools_service()

        with pytest.raises(ToolsServiceError, match="not found"):
            await service.update_tool_permission(
                {"name": "ghost_tool", "permission": "admin"}
            )

    @pytest.mark.asyncio
    async def test_reject_invalid_permission_value(self):
        service = _make_tools_service()
        service.tool_mgr.func_list.append(_dummy_tool("target_tool"))

        with pytest.raises(ToolsServiceError, match="admin or member"):
            await service.update_tool_permission(
                {"name": "target_tool", "permission": "everyone"}
            )
