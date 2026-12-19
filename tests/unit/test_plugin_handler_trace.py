import functools
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.agent.agent import Agent
from astrbot.core.agent.handoff import HandoffTool
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.pipeline import context_utils
from astrbot.core.pipeline.process_stage.method import star_request
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.command_group import CommandGroupFilter
from astrbot.core.star.filter.regex import RegexFilter
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from astrbot.dashboard.services.plugin_service import PluginService


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_filter", "category"),
    [
        (CommandFilter("test"), "command"),
        (CommandGroupFilter("test"), "command"),
        (RegexFilter("test"), "command"),
        (None, "listener"),
    ],
)
async def test_message_handler_trace_category(monkeypatch, event_filter, category):
    handler = SimpleNamespace(
        handler=AsyncMock(return_value=None),
        handler_name="test_handler",
        handler_full_name="test_plugin.test_handler",
        handler_module_path="test_plugin",
        event_type=EventType.AdapterMessageEvent,
        event_filters=[event_filter] if event_filter else [],
        extras_configs={},
    )
    monkeypatch.setitem(
        star_request.star_map,
        "test_plugin",
        SimpleNamespace(
            name="test_plugin",
            display_name="Test Plugin",
            plugin_id="author/test_plugin",
        ),
    )
    extras = {"activated_handlers": [handler], "handlers_parsed_params": {}}
    event = MagicMock()
    event._extras = extras
    event.get_extra.side_effect = extras.get
    event.set_extra.side_effect = extras.__setitem__
    event.is_stopped.return_value = False

    async for _ in star_request.StarRequestSubStage().process(event):
        pass

    records = event.trace.record.call_args_list
    assert [record.args[0] for record in records] == ["handler_start", "handler_end"]
    for record in records:
        assert record.kwargs["handler_category"] == category
        assert record.kwargs["handler_type"] == "AdapterMessageEvent"
        assert record.kwargs["plugin_display_name"] == "Test Plugin"
        assert "module" not in record.kwargs
    assert extras == {"activated_handlers": [handler], "handlers_parsed_params": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hook_type", "category"),
    [
        (EventType.OnLLMRequestEvent, "hook"),
        (EventType.OnCallingFuncToolEvent, "llm_tool"),
    ],
)
@pytest.mark.parametrize("fails", [False, True])
async def test_event_hook_trace_category(monkeypatch, hook_type, category, fails):
    handler = SimpleNamespace(
        handler=AsyncMock(side_effect=ValueError("test failure") if fails else None),
        handler_name="test_hook",
        handler_full_name="test_plugin.test_hook",
        handler_module_path="test_plugin",
        event_type=hook_type,
    )
    monkeypatch.setattr(
        context_utils.star_handlers_registry,
        "get_handlers_by_event_type",
        MagicMock(return_value=[handler]),
    )
    monkeypatch.setitem(
        context_utils.star_map,
        "test_plugin",
        SimpleNamespace(
            name="test_plugin",
            display_name="Test Plugin",
            plugin_id="author/test_plugin",
        ),
    )
    extras = {}
    event = MagicMock()
    event._extras = extras
    event.get_extra.side_effect = extras.get
    event.set_extra.side_effect = extras.__setitem__
    event.is_stopped.return_value = False

    assert await context_utils.call_event_hook(event, hook_type) is False

    records = event.trace.record.call_args_list
    assert [record.args[0] for record in records] == ["handler_start", "handler_end"]
    for record in records:
        assert record.kwargs["handler_category"] == category
        assert record.kwargs["handler_type"] == hook_type.name
        assert "module" not in record.kwargs
    assert records[-1].kwargs["status"] == ("error" if fails else "success")
    assert extras == {}


@pytest.mark.asyncio
async def test_nested_command_details_preserve_handler_identity(monkeypatch):
    handlers = {}
    group = CommandGroupFilter("admin")
    for command in ("first", "second"):
        event_filter = CommandFilter(command, parent_command_names=["admin"])
        handler = SimpleNamespace(
            handler_name=f"handle_{command}",
            handler_full_name=f"test_plugin.handle_{command}",
            event_type=EventType.AdapterMessageEvent,
            event_filters=[event_filter],
            desc=f"Description for {command}",
        )
        event_filter.handler_md = handler
        handlers[handler.handler_full_name] = handler
        group.add_sub_command_filter(event_filter)
    monkeypatch.setattr(
        context_utils.star_handlers_registry, "star_handlers_map", handlers
    )
    service = PluginService(MagicMock(), MagicMock())
    components = await service.get_plugin_handler_components(list(handlers))

    assert len(components) == 1
    assert components[0]["name"] == "admin"
    for command, child in zip(("first", "second"), components[0]["subcommands"]):
        assert child["handler_full_name"] == f"test_plugin.handle_{command}"
        assert child["handler_name"] == f"handle_{command}"
        assert child["description"] == f"Description for {command}"

    group_component = service._build_command_group_component(group)
    for command, child in zip(("first", "second"), group_component["subcommands"]):
        assert child["handler_full_name"] == f"test_plugin.handle_{command}"
        assert child["description"] == f"Description for {command}"


@pytest.mark.asyncio
async def test_plugin_components_include_tools_registered_via_add_llm_tools(
    monkeypatch,
):
    module_path = "data.plugins.demo_plugin.main"

    async def decorated_handler(event, **kwargs):
        return None

    handler_full_name = f"{module_path}_decorated_handler"
    handler = SimpleNamespace(
        event_type=EventType.OnCallingFuncToolEvent,
        handler_full_name=handler_full_name,
        handler_name="decorated_handler",
        desc="Decorator-registered tool",
        handler=functools.partial(decorated_handler, object()),
    )
    monkeypatch.setattr(
        star_handlers_registry,
        "star_handlers_map",
        {handler_full_name: handler},
    )

    decorator_tool = FunctionTool(
        name="decorator_alias",
        description="Decorator-registered tool",
        parameters={"type": "object", "properties": {}},
        handler=functools.partial(decorated_handler, object()),
        handler_module_path=module_path,
    )
    manual_tool = FunctionTool(
        name="manual_tool",
        description="Registered with add_llm_tools",
        parameters={"type": "object", "properties": {}},
        handler_module_path=module_path,
    )
    other_plugin_tool = FunctionTool(
        name="other_plugin_tool",
        description="Owned by another plugin",
        parameters={"type": "object", "properties": {}},
        handler_module_path="data.plugins.other_plugin.main",
    )
    service = PluginService(
        SimpleNamespace(
            provider_manager=SimpleNamespace(
                llm_tools=SimpleNamespace(
                    func_list=[decorator_tool, manual_tool, other_plugin_tool]
                )
            )
        ),
        MagicMock(),
    )
    monkeypatch.setattr(service, "get_plugin_skill_components", lambda _plugin: [])
    plugin = SimpleNamespace(
        module_path=module_path,
        star_handler_full_names=[handler_full_name],
    )

    components = await service.get_plugin_components_info(
        plugin,
        AsyncMock(return_value=[]),
    )

    llm_tools = [c for c in components if c["type"] == "llm_tool"]
    assert [(c["name"], c["description"]) for c in llm_tools] == [
        ("decorated_handler", "Decorator-registered tool"),
        ("manual_tool", "Registered with add_llm_tools"),
    ]


def test_plugin_llm_tool_components_keep_same_named_handoff_tools():
    module_path = "data.plugins.demo_plugin.main"

    def tool(description: str) -> FunctionTool:
        return FunctionTool(
            name="shared_tool",
            description=description,
            parameters={"type": "object", "properties": {}},
            handler_module_path=module_path,
        )

    first_handoff = HandoffTool(
        agent=Agent(name="first", instructions="", tools=[tool("agent-a")])
    )
    second_handoff = HandoffTool(
        agent=Agent(name="second", instructions="", tools=[tool("agent-b")])
    )
    service = PluginService(
        SimpleNamespace(
            provider_manager=SimpleNamespace(
                llm_tools=SimpleNamespace(func_list=[first_handoff, second_handoff])
            )
        ),
        MagicMock(),
    )
    plugin = SimpleNamespace(module_path=module_path, star_handler_full_names=[])

    components = service.get_plugin_llm_tool_components(plugin)

    assert [(c["name"], c["description"]) for c in components] == [
        ("shared_tool", "agent-a"),
        ("shared_tool", "agent-b"),
    ]


def test_plugin_llm_tool_components_match_runtime_duplicate_resolution():
    module_path = "data.plugins.demo_plugin.main"

    def tool(description: str, *, active: bool = True) -> FunctionTool:
        return FunctionTool(
            name="duplicate_tool",
            description=description,
            parameters={"type": "object", "properties": {}},
            handler_module_path=module_path,
            active=active,
        )

    manager = FunctionToolManager()
    service = PluginService(
        SimpleNamespace(provider_manager=SimpleNamespace(llm_tools=manager)),
        MagicMock(),
    )
    plugin = SimpleNamespace(module_path=module_path, star_handler_full_names=[])

    manager.func_list = [tool("first"), tool("second")]
    components = service.get_plugin_llm_tool_components(plugin)
    assert [c["description"] for c in components] == ["second"]
    assert manager.get_func("duplicate_tool").description == "second"

    manager.func_list = [tool("active"), tool("inactive", active=False)]
    components = service.get_plugin_llm_tool_components(plugin)
    assert [c["description"] for c in components] == ["active"]
    assert manager.get_func("duplicate_tool").description == "active"
