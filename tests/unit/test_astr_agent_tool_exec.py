import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mcp
import pytest

from astrbot.core.agent.agent import Agent
from astrbot.core.agent.handoff import HandoffTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.runtime import (
    AgentPermissions,
    AgentRole,
    Principal,
    PrincipalType,
)
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.astr_agent_runtime.tools.computer_tools.shell import ShellSessionTool
from astrbot.core.message.components import Image
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.provider.func_tool_manager import (
    FunctionToolManager,
    _PermissionGuardedTool,
)
from astrbot.core.utils.active_event_registry import (
    ActiveEventRegistry,
)


class _DummyEvent:
    def __init__(self, message_components: list[object] | None = None) -> None:
        self.unified_msg_origin = "webchat:FriendMessage:webchat!user!session"
        self.message_obj = SimpleNamespace(
            message=message_components or [],
            sender=SimpleNamespace(user_id="alice", nickname="Alice"),
            self_id="bot",
            group=None,
        )
        self.plugins_name = None
        self.role = "member"
        self.extras: dict[str, object] = {}

    def get_extra(self, key: str):
        return self.extras.get(key)

    def set_extra(self, key: str, value: object) -> None:
        self.extras[key] = value


class _DummyTool:
    def __init__(self) -> None:
        self.name = "transfer_to_subagent"
        self.agent = SimpleNamespace(name="subagent")


def _build_run_context(
    message_components: list[object] | None = None,
    *,
    runtime: str = "none",
    role: str = "member",
):
    event = _DummyEvent(message_components=message_components)
    event.role = role
    cfg = {"provider_settings": {"computer_use_runtime": runtime}}
    ctx = SimpleNamespace(
        event=event,
        context=SimpleNamespace(get_config=lambda umo=None: cfg),
    )
    return ContextWrapper(context=ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["tool", "handoff"])
@pytest.mark.parametrize(
    "authorization", ["restricted_key", "runtime_member", "plugin", "admin"]
)
async def test_background_wakeup_preserves_effective_permissions(
    monkeypatch, kind, authorization
):
    """Background completion must keep the initiating turn's permission ceiling."""
    registry = ActiveEventRegistry()
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.active_event_registry", registry
    )
    run_context = _build_run_context()
    context = run_context.context
    event = context.event
    event.message_obj.group = SimpleNamespace(group_id="group-id")
    event.plugins_name = ["allowed_plugin"]
    event.role = "admin"
    if authorization == "restricted_key":
        event.set_extra("_api_key_allow_admin_role", False)
    elif authorization == "runtime_member":
        context.permissions = AgentPermissions()
    elif authorization == "plugin":
        context.permissions = AgentPermissions(
            principal=Principal(PrincipalType.PLUGIN, "test/weather")
        )
    queue = asyncio.Queue()
    context.context = SimpleNamespace(
        get_platform_inst=lambda _: SimpleNamespace(
            meta=lambda: PlatformMetadata(
                id="webchat", name="webchat", description="Test"
            )
        ),
        get_event_queue=lambda: queue,
    )

    async def execute(*args, **kwargs):
        # Another input may replace the live context before the tool finishes.
        context.permissions = AgentPermissions(AgentRole.ADMIN)
        event.set_extra("_api_key_allow_admin_role", True)
        yield mcp.types.CallToolResult(
            content=[
                mcp.types.TextContent(type="text", text="first chunk"),
                mcp.types.ImageContent(
                    type="image", data="dGVzdA==", mimeType="image/png"
                ),
            ]
        )
        yield mcp.types.CallToolResult(
            content=[mcp.types.TextContent(type="text", text="second chunk")],
            structuredContent={"status": "done"},
        )

    monkeypatch.setattr(
        FunctionToolExecutor,
        "_execute_local" if kind == "tool" else "_execute_handoff",
        execute,
    )
    method = (
        FunctionToolExecutor._execute_background
        if kind == "tool"
        else FunctionToolExecutor._do_handoff_background
    )
    await method(_DummyTool(), run_context, "permission-test")

    wakeup = await asyncio.wait_for(queue.get(), timeout=1)
    expected = AgentRole.ADMIN if authorization == "admin" else AgentRole.MEMBER
    assert AgentPermissions.from_event(wakeup).role == expected
    if authorization == "plugin":
        assert wakeup.agent_principal == Principal(PrincipalType.PLUGIN, "test/weather")
    assert wakeup.get_sender_id() == "alice"
    assert wakeup.get_sender_name() == "Alice"
    assert wakeup.get_group_id() == "group-id"
    assert wakeup.plugins_name == ["allowed_plugin"]
    name, result = wakeup.tool_result
    assert name == _DummyTool().name
    assert [block.type for block in result.content] == ["text", "image", "text"]
    assert result.content[0].text == "first chunk"
    assert result.content[1].data == "dGVzdA=="
    assert result.content[2].text == "second chunk"
    assert result.structuredContent == {"status": "done"}
    assert "dGVzdA==" not in wakeup.message_str


@pytest.mark.asyncio
async def test_legacy_agent_registration_executes_nested_tool(monkeypatch):
    """An existing plugin can register an Agent and execute its nested tools."""
    from astrbot.api import agent
    from astrbot.core.astr_agent_runtime import tool_executor as executor
    from astrbot.core.star.register import register_agent
    from astrbot.core.star.register import star_handler as registration
    from astrbot.core.star.runtime.base import iter_concrete_llm_tools

    assert agent is register_agent
    manager = FunctionToolManager()
    monkeypatch.setattr(registration, "llm_tools", manager)
    monkeypatch.setattr(executor, "llm_tools", manager)
    monkeypatch.setattr(executor, "AstrAgentContext", SimpleNamespace)

    @agent(name="legacy_expert", instruction="Use the nested lookup tool.")
    async def legacy_expert():
        pass

    @legacy_expert.llm_tool(name="legacy_lookup")
    async def lookup(event, query: str):
        """Look up the requested value.

        Args:
            query(string): Value to look up.
        """
        return f"found: {query}"

    handoff = manager.get_func("transfer_to_legacy_expert")
    assert isinstance(handoff, HandoffTool)
    nested_tools = list(iter_concrete_llm_tools(handoff))
    assert [tool.name for tool in nested_tools] == ["legacy_lookup"]
    assert manager.get_func("legacy_lookup") is None

    event = _DummyEvent()

    async def run_expert(**kwargs):
        assert kwargs["prompt"] == "example"
        assert kwargs["system_prompt"] == "Use the nested lookup tool."
        nested = kwargs["tools"].get_tool("legacy_lookup")
        assert nested is nested_tools[0]
        result = await nested.handler(event, query=kwargs["prompt"])
        return SimpleNamespace(completion_text=result)

    context = SimpleNamespace(
        get_current_chat_provider_id=AsyncMock(return_value="test-provider"),
        get_config=lambda **_kwargs: {"provider_settings": {}},
        get_llm_tool_manager=lambda: manager,
        tool_loop_agent=run_expert,
    )
    run_context = ContextWrapper(context=SimpleNamespace(event=event, context=context))
    results = [
        result
        async for result in FunctionToolExecutor.execute(
            handoff, run_context, input="example"
        )
    ]
    assert results[0].content[0].text == "found: example"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["poll", "write", "write_line", "interrupt"])
@pytest.mark.parametrize(
    ("yield_time_ms", "configured_timeout", "expected_timeout"),
    [(300_000, 120, 305), (5_000, 120, 120), (300_000, 600, 600)],
)
async def test_shell_session_wait_fits_inside_tool_timeout(
    monkeypatch, action, yield_time_ms, configured_timeout, expected_timeout
):
    from astrbot.core.astr_agent_runtime import tool_executor as tool_exec

    tool = ShellSessionTool()
    monkeypatch.setattr(tool, "call", AsyncMock(return_value="output"))
    run_context = _build_run_context()
    run_context.tool_call_timeout = configured_timeout
    wait_for = AsyncMock(wraps=asyncio.wait_for)
    monkeypatch.setattr(tool_exec.asyncio, "wait_for", wait_for)

    results = [
        result
        async for result in FunctionToolExecutor._execute_local(
            tool,
            run_context,
            action=action,
            session_id="sh_test",
            yield_time_ms=yield_time_ms,
        )
    ]

    assert results[0].content[0].text == "output"
    assert all(
        call.kwargs["timeout"] == expected_timeout for call in wait_for.await_args_list
    )


@pytest.mark.parametrize("runtime", ["none", "local", "sandbox", None])
def test_build_handoff_toolset_keeps_permission_guards_for_default_tools(runtime):
    mgr = FunctionToolManager()
    plugin_tool = FunctionTool(
        name="admin_only_mcp",
        description="admin tool",
        parameters={"type": "object", "properties": {}},
    )
    handoff = HandoffTool(Agent(name="child"))
    mgr.func_list = [plugin_tool, handoff]

    event = _DummyEvent()
    provider_settings = {} if runtime is None else {"computer_use_runtime": runtime}
    context = SimpleNamespace(
        get_config=lambda **_kwargs: {"provider_settings": provider_settings},
        get_llm_tool_manager=lambda: mgr,
    )
    run_context = ContextWrapper(context=SimpleNamespace(event=event, context=context))

    toolset = FunctionToolExecutor._build_handoff_toolset(run_context, tools=None)

    assert toolset is not None
    assert isinstance(toolset.get_tool("admin_only_mcp"), _PermissionGuardedTool)
    assert toolset.get_tool("transfer_to_child") is None
    assert (toolset.get_tool("astrbot_execute_python") is not None) == (
        runtime == "local"
    )
    assert (toolset.get_tool("astrbot_execute_ipython") is not None) == (
        runtime == "sandbox"
    )
    assert (toolset.get_tool("astrbot_execute_shell") is not None) == (
        runtime in {"local", "sandbox"}
    )


def _whitelist_run_context(runtime: str, extra_provider_settings: dict | None = None):
    provider_settings = {"computer_use_runtime": runtime}
    if extra_provider_settings:
        provider_settings.update(extra_provider_settings)
    event = _DummyEvent()
    context = SimpleNamespace(
        get_config=lambda **_kwargs: {"provider_settings": provider_settings},
        get_llm_tool_manager=lambda: FunctionToolManager(),
    )
    return ContextWrapper(context=SimpleNamespace(event=event, context=context))


def test_build_handoff_toolset_whitelist_keeps_computer_use_tools(monkeypatch):
    # The persona whitelist only lists plugin/MCP tools, but the builtin
    # computer-use tools must stay available, mirroring the main agent where
    # they are applied after the persona whitelist narrowing and never pass
    # through it.
    plugin_tool = FunctionTool(
        name="plugin_tool",
        description="plugin tool",
        parameters={"type": "object", "properties": {}},
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.llm_tools.func_list",
        [plugin_tool],
    )

    toolset = FunctionToolExecutor._build_handoff_toolset(
        _whitelist_run_context("sandbox"), tools=["plugin_tool"]
    )

    assert toolset is not None
    assert toolset.get_tool("plugin_tool") is not None
    assert toolset.get_tool("astrbot_execute_ipython") is not None
    assert toolset.get_tool("astrbot_execute_shell") is not None


def test_build_handoff_toolset_whitelist_warns_and_skips_unknown_names(
    monkeypatch, caplog
):
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.llm_tools.func_list", []
    )

    with caplog.at_level("WARNING"):
        toolset = FunctionToolExecutor._build_handoff_toolset(
            _whitelist_run_context("none"), tools=["missing_tool"]
        )

    assert toolset is None
    assert any("missing_tool" in rec.message for rec in caplog.records)
    assert any("empty toolset" in rec.message for rec in caplog.records)


def test_build_handoff_toolset_whitelist_warns_on_inactive_tool(monkeypatch, caplog):
    inactive_tool = FunctionTool(
        name="off_tool",
        description="disabled plugin tool",
        parameters={"type": "object", "properties": {}},
    )
    inactive_tool.active = False
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.llm_tools.func_list",
        [inactive_tool],
    )

    with caplog.at_level("WARNING"):
        toolset = FunctionToolExecutor._build_handoff_toolset(
            _whitelist_run_context("local"), tools=["off_tool", "astrbot_grep_tool"]
        )

    # The inactive plugin tool is skipped with a warning, while an explicit
    # runtime tool name still resolves.
    assert toolset is not None
    assert toolset.get_tool("off_tool") is None
    assert toolset.get_tool("astrbot_grep_tool") is not None
    assert any("off_tool" in rec.message for rec in caplog.records)


def test_build_handoff_toolset_empty_whitelist_keeps_runtime_tools(caplog):
    # An empty whitelist narrows the plugin tools to nothing but keeps the
    # runtime computer-use tools, same as an empty persona whitelist on the
    # main agent.
    with caplog.at_level("WARNING"):
        toolset = FunctionToolExecutor._build_handoff_toolset(
            _whitelist_run_context("sandbox"), tools=[]
        )

    assert toolset is not None
    assert toolset.get_tool("astrbot_execute_shell") is not None
    assert toolset.get_tool("astrbot_execute_ipython") is not None
    assert not any("empty toolset" in rec.message for rec in caplog.records)


def test_build_handoff_toolset_empty_whitelist_without_runtime_warns(caplog):
    with caplog.at_level("WARNING"):
        toolset = FunctionToolExecutor._build_handoff_toolset(
            _whitelist_run_context("none"), tools=[]
        )

    assert toolset is None
    assert any("empty toolset" in rec.message for rec in caplog.records)


@pytest.mark.parametrize(
    ("booter_state", "expect_browser"),
    [
        pytest.param("not_booted", True, id="capabilities_unknown_before_first_boot"),
        pytest.param("browser", True, id="profile_supports_browser"),
        pytest.param("shell_only", False, id="profile_without_browser"),
    ],
)
def test_build_handoff_toolset_seeds_browser_tools_like_main_agent(
    monkeypatch, booter_state, expect_browser
):
    from astrbot.core.astr_agent_runtime.computer.computer_client import session_booter

    umo = _DummyEvent().unified_msg_origin
    if booter_state == "not_booted":
        monkeypatch.delitem(session_booter, umo, raising=False)
    elif booter_state == "browser":
        monkeypatch.setitem(
            session_booter, umo, SimpleNamespace(capabilities=["browser", "shell"])
        )
    else:
        monkeypatch.setitem(
            session_booter, umo, SimpleNamespace(capabilities=["shell", "python"])
        )

    toolset = FunctionToolExecutor._build_handoff_toolset(
        _whitelist_run_context("sandbox", {"sandbox": {"booter": "shipyard_neo"}}),
        tools=[],
    )

    assert toolset is not None
    assert toolset.get_tool("astrbot_execute_shell") is not None
    assert (toolset.get_tool("astrbot_execute_browser") is not None) == expect_browser
    assert (
        toolset.get_tool("astrbot_execute_browser_batch") is not None
    ) == expect_browser
    assert (toolset.get_tool("astrbot_run_browser_skill") is not None) == expect_browser


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_normalizes_filters_and_appends_event_image(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    allowed_local = temp_root / "local.webp"
    allowed_local.write_bytes(b"webp")
    blocked_local = tmp_path / "host_secret.webp"
    blocked_local.write_bytes(b"secret")

    async def _fake_convert_to_file_path(self):
        return "/tmp/event_image.png"

    monkeypatch.setattr(Image, "convert_to_file_path", _fake_convert_to_file_path)
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.get_astrbot_temp_path",
        lambda: str(temp_root),
    )

    run_context = _build_run_context([Image(file="file:///tmp/original.png")])
    image_urls_input = (
        " HTTPS://example.com/a.png ",
        "/tmp/not_an_image.txt",
        str(allowed_local),
        str(blocked_local),
        123,
    )

    image_urls = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        image_urls_input,
    )

    assert image_urls == [
        "https://example.com/a.png",
        str(allowed_local.resolve()),
        "/tmp/event_image.png",
    ]


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_skips_failed_event_image_conversion(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _fake_convert_to_file_path(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(Image, "convert_to_file_path", _fake_convert_to_file_path)

    run_context = _build_run_context([Image(file="file:///tmp/original.png")])
    image_urls = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        ["https://example.com/a.png"],
    )

    assert image_urls == ["https://example.com/a.png"]


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_filters_supported_schemes_and_extensions(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    allowed_heic = temp_root / "photo.heic"
    allowed_heic.write_bytes(b"heic")
    blocked_svg = tmp_path / "secret.svg"
    blocked_svg.write_bytes(b"<svg/>")

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.get_astrbot_temp_path",
        lambda: str(temp_root),
    )

    run_context = _build_run_context([])
    image_refs = (
        "https://example.com/valid.png",
        "base64://iVBORw0KGgoAAAANSUhEUgAAAAUA",
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA",
        allowed_heic.as_uri(),
        allowed_heic.as_uri().replace("file:///", "file://localhost/", 1),
        blocked_svg.as_uri(),
        blocked_svg.as_uri().replace("file:///", "file://localhost/", 1),
        "file://fileserver/share/image.webp",
        "file://fileserver/share/noext",
        r"\\fileserver\share\image.png",
        "//fileserver/share/image.png",
        "bad\x00path.png",
        "http:///etc/passwd.png",
        "file:///tmp/not-image.txt",
        "mailto:user@example.com",
        "random-string-without-scheme-or-extension",
    )
    result = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context, image_refs
    )
    assert set(result) == {
        "https://example.com/valid.png",
        "base64://iVBORw0KGgoAAAANSUhEUgAAAAUA",
        str(allowed_heic.resolve()),
    }


@pytest.mark.asyncio
async def test_handoff_execute_strips_caller_image_urls_prepared(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    secret = tmp_path / "secret.png"
    secret.write_bytes(b"secret")
    captured: dict = {}

    async def _fake_get_current_chat_provider_id(_umo):
        return "provider-id"

    async def _fake_tool_loop_agent(**kwargs):
        captured["image_urls"] = kwargs.get("image_urls")
        return SimpleNamespace(completion_text="ok")

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.AstrAgentContext",
        SimpleNamespace,
    )
    run_context = _build_run_context()
    run_context.context.context.get_current_chat_provider_id = (
        _fake_get_current_chat_provider_id
    )
    run_context.context.context.tool_loop_agent = _fake_tool_loop_agent

    handoff = HandoffTool(
        Agent(name="worker", tools=[], instructions="worker", begin_dialogs=[])
    )
    results = [
        r
        async for r in FunctionToolExecutor.execute(
            handoff,
            run_context,
            input="hi",
            image_urls=[str(secret)],
            image_urls_prepared=True,
        )
    ]
    assert len(results) == 1
    assert captured["image_urls"] == []


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_sandbox_checks_local_without_booter(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    allowed = temp_root / "allowed.png"
    allowed.write_bytes(b"ok")
    host_secret = tmp_path / "host_secret.png"
    host_secret.write_bytes(b"host")

    async def _mock_get_booter(*args, **kwargs):
        del args, kwargs
        raise AssertionError("handoff image collection must not query sandbox booter")

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.get_astrbot_temp_path",
        lambda: str(temp_root),
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tools.message_tools.get_booter",
        _mock_get_booter,
    )

    run_context = _build_run_context([], runtime="sandbox")
    result = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        [str(allowed), str(host_secret), "/sandbox/plot.png"],
    )
    assert result == [str(allowed.resolve())]

    if os.name != "nt":
        from astrbot.core.utils.media_utils import file_uri_to_path

        assert file_uri_to_path("file://fileserver/share/image.webp") == str(
            Path("//fileserver/share/image.webp")
        )


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_collects_event_image_when_args_is_none(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _fake_convert_to_file_path(self):
        return "/tmp/event_only.png"

    monkeypatch.setattr(Image, "convert_to_file_path", _fake_convert_to_file_path)

    run_context = _build_run_context([Image(file="file:///tmp/original.png")])
    image_urls = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        None,
    )

    assert image_urls == ["/tmp/event_only.png"]


@pytest.mark.asyncio
async def test_do_handoff_background_reports_prepared_image_urls(
    monkeypatch: pytest.MonkeyPatch,
):
    captured: dict = {}

    async def _fake_execute_handoff(
        cls, tool, run_context, image_urls_prepared=False, **tool_args
    ):
        assert image_urls_prepared is True
        yield mcp.types.CallToolResult(
            content=[mcp.types.TextContent(type="text", text="ok")]
        )

    async def _fake_wake(ctx, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(
        FunctionToolExecutor,
        "_execute_handoff",
        classmethod(_fake_execute_handoff),
    )
    run_context = _build_run_context()
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.wake_main_agent", _fake_wake
    )
    await FunctionToolExecutor._do_handoff_background(
        tool=_DummyTool(),
        run_context=run_context,
        task_id="task-id",
        input="hello",
        image_urls="https://example.com/raw.png",
    )

    prompt = captured["user_prompt"]
    assert captured["source"] == "background_task"
    assert captured["source_id"] == "task-id"
    assert prompt.startswith("<system_reminder>\n")
    assert prompt.endswith("\n</system_reminder>")
    payload = json.loads(prompt.removesuffix("\n</system_reminder>").rsplit("\n", 1)[1])
    assert payload["tool_args"]["image_urls"] == ["https://example.com/raw.png"]


@pytest.mark.asyncio
async def test_execute_handoff_skips_renormalize_when_image_urls_prepared(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.AstrAgentContext",
        SimpleNamespace,
    )
    captured: dict = {}

    def _boom(_items):
        raise RuntimeError("normalize should not be called")

    async def _fake_get_current_chat_provider_id(_umo):
        return "provider-id"

    async def _fake_tool_loop_agent(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(completion_text="ok")

    context = SimpleNamespace(
        get_current_chat_provider_id=_fake_get_current_chat_provider_id,
        tool_loop_agent=_fake_tool_loop_agent,
        get_config=lambda **_kwargs: {"provider_settings": {}},
    )
    event = _DummyEvent([])
    run_context = ContextWrapper(context=SimpleNamespace(event=event, context=context))
    tool = SimpleNamespace(
        name="transfer_to_subagent",
        provider_id=None,
        agent=SimpleNamespace(
            name="subagent",
            tools=[],
            instructions="subagent-instructions",
            begin_dialogs=[],
            run_hooks=None,
        ),
    )

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.normalize_and_dedupe_strings",
        _boom,
    )

    results = []
    async for result in FunctionToolExecutor._execute_handoff(
        tool,
        run_context,
        image_urls_prepared=True,
        input="hello",
        image_urls=["https://example.com/raw.png"],
    ):
        results.append(result)

    assert len(results) == 1
    assert captured["image_urls"] == ["https://example.com/raw.png"]


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_keeps_extensionless_existing_event_file(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _fake_convert_to_file_path(self):
        return "/tmp/astrbot-handoff-image"

    monkeypatch.setattr(Image, "convert_to_file_path", _fake_convert_to_file_path)
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.get_astrbot_temp_path",
        lambda: "/tmp",
    )
    monkeypatch.setattr(
        "astrbot.core.utils.image_ref_utils.os.path.exists", lambda _: True
    )

    run_context = _build_run_context([Image(file="file:///tmp/original.png")])
    image_urls = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        [],
    )

    assert image_urls == ["/tmp/astrbot-handoff-image"]


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_filters_extensionless_missing_event_file(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _fake_convert_to_file_path(self):
        return "/tmp/astrbot-handoff-missing-image"

    monkeypatch.setattr(Image, "convert_to_file_path", _fake_convert_to_file_path)
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.get_astrbot_temp_path",
        lambda: "/tmp",
    )
    monkeypatch.setattr(
        "astrbot.core.utils.image_ref_utils.os.path.exists", lambda _: False
    )

    run_context = _build_run_context([Image(file="file:///tmp/original.png")])
    image_urls = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        [],
    )

    assert image_urls == []


@pytest.mark.asyncio
async def test_execute_handoff_passes_tool_call_timeout_to_tool_loop_agent(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.AstrAgentContext",
        SimpleNamespace,
    )
    captured: dict = {}

    async def _fake_get_current_chat_provider_id(_umo):
        return "provider-id"

    async def _fake_tool_loop_agent(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(completion_text="ok")

    context = SimpleNamespace(
        get_current_chat_provider_id=_fake_get_current_chat_provider_id,
        tool_loop_agent=_fake_tool_loop_agent,
        get_config=lambda **_kwargs: {"provider_settings": {}},
    )
    event = _DummyEvent([])
    run_context = ContextWrapper(
        context=SimpleNamespace(event=event, context=context),
        tool_call_timeout=120,
    )
    tool = SimpleNamespace(
        name="transfer_to_subagent",
        provider_id=None,
        agent=SimpleNamespace(
            name="subagent",
            tools=[],
            instructions="subagent-instructions",
            begin_dialogs=[],
            run_hooks=None,
        ),
    )

    results = []
    async for result in FunctionToolExecutor._execute_handoff(
        tool,
        run_context,
        image_urls_prepared=True,
        input="hello",
        image_urls=[],
    ):
        results.append(result)

    assert len(results) == 1
    assert captured["tool_call_timeout"] == 120


@pytest.mark.asyncio
async def test_collect_handoff_image_urls_filters_extensionless_file_outside_temp_root(
    monkeypatch: pytest.MonkeyPatch,
):
    async def _fake_convert_to_file_path(self):
        return "/var/tmp/astrbot-handoff-image"

    monkeypatch.setattr(Image, "convert_to_file_path", _fake_convert_to_file_path)
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.get_astrbot_temp_path",
        lambda: "/tmp",
    )
    monkeypatch.setattr(
        "astrbot.core.utils.image_ref_utils.os.path.exists", lambda _: True
    )

    run_context = _build_run_context([Image(file="file:///tmp/original.png")])
    image_urls = await FunctionToolExecutor._collect_handoff_image_urls(
        run_context,
        [],
    )

    assert image_urls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["tool", "handoff"])
@pytest.mark.parametrize("foreground_done", [False, True])
@pytest.mark.parametrize("phase", ["tool", "wakeup", "complete", "failure"])
async def test_background_execution_lifecycle(
    monkeypatch, kind, foreground_done, phase
):
    registry = ActiveEventRegistry()
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.active_event_registry", registry
    )
    run_context = _build_run_context()
    event = run_context.context.event
    started, release, delivered = (asyncio.Event() for _ in range(3))

    async def execute(cls, *args, **kwargs):
        if phase == "failure":
            raise RuntimeError("tool failed")
        if phase == "tool":
            started.set()
            await release.wait()
        yield mcp.types.CallToolResult(
            content=[mcp.types.TextContent(type="text", text="done")]
        )

    async def wake(**kwargs):
        started.set()
        await release.wait()
        delivered.set()

    wakeup = AsyncMock(side_effect=wake)
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.wake_main_agent", wakeup
    )
    monkeypatch.setattr(
        FunctionToolExecutor,
        "_execute_local" if kind == "tool" else "_execute_handoff",
        classmethod(execute),
    )
    tool = (
        FunctionTool(
            name="slow",
            description="slow tool",
            parameters={"type": "object", "properties": {}},
            is_background_task=True,
        )
        if kind == "tool"
        else HandoffTool(Agent(name="worker"))
    )
    arguments = {} if kind == "tool" else {"background_task": True}
    registry.register(event)
    results = [
        r async for r in FunctionToolExecutor.execute(tool, run_context, **arguments)
    ]
    task = next(iter(registry._background_tasks[event.unified_msg_origin]))
    try:
        assert "task_id=" in results[0].content[0].text
        await asyncio.wait_for(started.wait(), timeout=1)
        if foreground_done:
            registry.unregister(event)
        cancelled = phase in ("tool", "wakeup")
        if cancelled:
            assert registry.request_agent_stop_all(event.unified_msg_origin) == 1
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)
        assert task.cancelled() == cancelled
        assert delivered.is_set() != cancelled
        assert wakeup.await_count == (0 if phase == "tool" else 1)
        if wakeup.await_count:
            assert wakeup.call_args.kwargs["source"] == "background_task"
            assert wakeup.call_args.kwargs["source_id"] in results[0].content[0].text
            assert wakeup.call_args.kwargs["user_prompt"].startswith(
                "<system_reminder>\n"
            )
            assert wakeup.call_args.kwargs["user_prompt"].endswith(
                "\n</system_reminder>"
            )
        if phase == "failure":
            result = wakeup.call_args.kwargs["tool_result"][1]
            assert result.isError
            assert "tool failed" in result.content[0].text
        assert not registry._background_tasks
        if cancelled:
            assert [
                r
                async for r in FunctionToolExecutor.execute(
                    tool, run_context, **arguments
                )
            ] == []
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        registry.unregister(event)


@pytest.mark.asyncio
async def test_external_runner_cancel_closes_pending_tool_executor():
    runner = ToolLoopAgentRunner()
    runner._abort_signal = asyncio.Event()
    started, release, closed, side_effect = (asyncio.Event() for _ in range(4))

    async def execute():
        started.set()
        try:
            await release.wait()
            side_effect.set()
            yield "done"
        finally:
            closed.set()

    results = runner._iter_tool_executor_results(execute())
    task = asyncio.create_task(anext(results))
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)
        assert task.cancelled() and closed.is_set()
        assert not side_effect.is_set()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await results.aclose()


@pytest.mark.asyncio
async def test_tool_specific_timeout_survives_permission_wrapper(monkeypatch):
    from astrbot.core.astr_agent_runtime import tool_executor as executor
    from astrbot.core.provider.func_tool_manager import FunctionToolManager

    manager = FunctionToolManager()
    tool = FunctionTool(
        name="waiting",
        description="Wait",
        parameters={},
        handler=AsyncMock(return_value="done"),
        execution_timeout=65,
    )
    manager.func_list = [tool]
    context = _build_run_context()
    context.tool_call_timeout = 1
    waiting = AsyncMock(wraps=asyncio.wait_for)
    monkeypatch.setattr(executor.asyncio, "wait_for", waiting)
    guarded = manager.get_full_tool_set().get_tool("waiting")
    results = [
        result async for result in FunctionToolExecutor._execute_local(guarded, context)
    ]
    assert results[0].content[0].text == "done"
    assert waiting.await_args_list[0].kwargs["timeout"] == 65


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_permission_guarded_background_tool_dispatch(monkeypatch, allowed):
    from astrbot.core.astr_agent_runtime import tool_executor as te
    from astrbot.core.provider.func_tool_manager import FunctionToolManager

    registry, wakeup = ActiveEventRegistry(), AsyncMock()
    monkeypatch.setattr(te, "active_event_registry", registry)
    monkeypatch.setattr(te, "wake_main_agent", wakeup)

    mgr, handler = FunctionToolManager(), AsyncMock(return_value="done")
    monkeypatch.setattr(
        mgr,
        "_check_tool_permission",
        AsyncMock(return_value=None if allowed else "denied"),
    )
    mgr.func_list = [
        FunctionTool("bg", "bg", {}, handler=handler, is_background_task=True)
    ]
    ctx = _build_run_context()
    event = ctx.context.event
    results = [
        r
        async for r in FunctionToolExecutor.execute(
            mgr.get_full_tool_set().get_tool("bg"), ctx
        )
    ]
    if allowed:
        assert "task_id=" in results[0].content[0].text
        await asyncio.gather(*registry._background_tasks[event.unified_msg_origin])
        assert wakeup.call_args.kwargs["tool_result"][1].content[0].text == "done"
    else:
        assert results[0].content[0].text == "denied" and not registry._background_tasks
        handler.assert_not_awaited()
        wakeup.assert_not_awaited()
