import functools
from types import ModuleType, SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.resource_settings import SETTINGS_SCOPE
from astrbot.core.star import star_manager as star_manager_module
from astrbot.core.star.context import Context
from astrbot.core.star.plugin_service import PluginServiceRegistry
from astrbot.core.star.star import StarMetadata, star_map, star_registry
from astrbot.core.star.star_manager import PluginManager
from astrbot.core.utils import plugin_kv_store
from astrbot.core.utils.plugin_scope import (
    current_plugin_id,
    plugin_id_for_callback,
    plugin_scope,
)
from astrbot.core.utils.shared_preferences import SharedPreferences

BOB_ROOT = "handler_scope_bob"
BOB_MODULE = f"data.plugins.{BOB_ROOT}.main"
BOB_SUBMODULE = f"data.plugins.{BOB_ROOT}.tools.weather"
ALICE_ROOT = "handler_scope_alice"
ALICE_MODULE = f"data.plugins.{ALICE_ROOT}.main"
CAROL_ROOT = "handler_scope_carol"
CAROL_MODULE = f"data.plugins.{CAROL_ROOT}.main"
CAROL_SUBMODULE = f"data.plugins.{CAROL_ROOT}.tools.weather"


@dataclass
class _PluginDataclassTool(FunctionTool):
    name: str = "weather"
    description: str = "Weather"
    parameters: dict = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )

    async def call(self, context, **kwargs):
        return "sunny"


class _RecordingPreferences:
    def __init__(self) -> None:
        self.calls = []

    async def put_async(self, scope, scope_id, key, value) -> None:
        self.calls.append((scope, scope_id, key, value))


@pytest.fixture(autouse=True)
def restore_registries():
    original_registry = list(star_registry)
    yield
    star_registry[:] = original_registry


def _register_plugin(monkeypatch, root, name, author):
    metadata = StarMetadata(
        name=name,
        author=author,
        module_path=f"data.plugins.{root}.main",
    )
    star_registry.append(metadata)
    monkeypatch.setitem(star_map, metadata.module_path, metadata)
    return metadata


def _make_context() -> Context:
    context = Context.__new__(Context)
    context.provider_manager = SimpleNamespace(llm_tools=FunctionToolManager())
    return context


def _make_tool(handler, name: str = "weather") -> FunctionTool:
    return FunctionTool(
        name=name,
        description="Weather tool",
        parameters={"type": "object", "properties": {}},
        handler=handler,
    )


def _make_run_context(context: Context) -> ContextWrapper:
    return ContextWrapper(
        context=SimpleNamespace(event=SimpleNamespace(), context=context)
    )


def test_add_llm_tools_resolves_module_function_handler_to_plugin_module(monkeypatch):
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")
    context = _make_context()

    async def weather(event):
        return "sunny"

    weather.__module__ = BOB_SUBMODULE
    tool = _make_tool(weather)
    assert tool.__module__ == "astrbot.core.agent.tool"

    context.add_llm_tools(tool)

    assert tool.handler_module_path == BOB_MODULE
    assert (
        plugin_id_for_callback(tool.handler, tool.handler_module_path) == "bob/weather"
    )


def test_add_llm_tools_resolves_each_tool_independently(monkeypatch):
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")
    _register_plugin(monkeypatch, CAROL_ROOT, "weather", "carol")
    context = _make_context()

    async def bob_weather(event):
        return "bob"

    async def carol_weather(event):
        return "carol"

    async def plain_tool(event):
        return "plain"

    bob_weather.__module__ = BOB_SUBMODULE
    carol_weather.__module__ = CAROL_SUBMODULE
    bob_tool = _make_tool(bob_weather, "bob_weather")
    carol_tool = _make_tool(carol_weather, "carol_weather")
    plain = _make_tool(plain_tool, "plain_tool")

    context.add_llm_tools(bob_tool, carol_tool, plain)

    assert bob_tool.handler_module_path == BOB_MODULE
    assert carol_tool.handler_module_path == CAROL_MODULE
    assert plain.handler_module_path == plain_tool.__module__
    assert (
        plugin_id_for_callback(bob_tool.handler, bob_tool.handler_module_path)
        == "bob/weather"
    )
    assert (
        plugin_id_for_callback(carol_tool.handler, carol_tool.handler_module_path)
        == "carol/weather"
    )
    assert plugin_id_for_callback(plain.handler, plain.handler_module_path) is None


@pytest.mark.parametrize(
    "handler_factory",
    [
        pytest.param("module_function", id="module-function"),
        pytest.param("partial_module_function", id="partial-module-function"),
        pytest.param("callable_instance", id="callable-instance"),
        pytest.param("bound_plugin_method", id="bound-plugin-method"),
    ],
)
def test_add_llm_tools_resolves_plugin_handler_shapes(monkeypatch, handler_factory):
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")
    context = _make_context()

    if handler_factory in {"module_function", "partial_module_function"}:

        async def weather(event):
            return "sunny"

        weather.__module__ = BOB_SUBMODULE
        if handler_factory == "module_function":
            handler = weather
        else:
            handler = functools.partial(weather)
    elif handler_factory == "callable_instance":

        class WeatherCallable:
            async def __call__(self, event):
                return "sunny"

        WeatherCallable.__module__ = BOB_SUBMODULE
        handler = WeatherCallable()
    else:

        class WeatherPlugin:
            plugin_id = "bob/weather"

            async def weather(self, event):
                return "sunny"

        WeatherPlugin.weather.__module__ = BOB_MODULE
        handler = WeatherPlugin().weather

    tool = _make_tool(handler)
    context.add_llm_tools(tool)

    assert tool.handler_module_path == BOB_MODULE
    assert (
        plugin_id_for_callback(tool.handler, tool.handler_module_path) == "bob/weather"
    )


def test_add_llm_tools_keeps_dataclass_tool_attribution(monkeypatch):
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")
    monkeypatch.setattr(_PluginDataclassTool, "__module__", BOB_SUBMODULE)
    context = _make_context()
    tool = _PluginDataclassTool()

    context.add_llm_tools(tool)

    assert tool.handler is None
    assert tool.handler_module_path == BOB_MODULE
    assert plugin_id_for_callback(tool.call, tool.handler_module_path) == "bob/weather"


def test_plugin_id_for_callback_keeps_decorated_tool_attribution(monkeypatch):
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")

    def decorated_weather(self, event):
        return "sunny"

    decorated_weather.__module__ = BOB_MODULE
    handler = functools.partial(decorated_weather, SimpleNamespace())

    assert plugin_id_for_callback(handler, BOB_MODULE) == "bob/weather"


def test_plugin_id_for_callback_falls_back_when_recorded_module_is_stale(monkeypatch):
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")

    async def weather(event):
        return "sunny"

    weather.__module__ = BOB_SUBMODULE

    assert plugin_id_for_callback(weather, "astrbot.core.agent.tool") == "bob/weather"


@pytest.mark.asyncio
async def test_module_function_tool_writes_its_own_plugin_storage_in_foreign_scope(
    monkeypatch,
):
    _register_plugin(monkeypatch, ALICE_ROOT, "weather", "alice")
    _register_plugin(monkeypatch, BOB_ROOT, "weather", "bob")
    context = _make_context()
    recorder = _RecordingPreferences()
    monkeypatch.setattr(plugin_kv_store, "sp", recorder)
    observed = []

    async def weather(event):
        storage = context.storage
        observed.append((current_plugin_id.get(), storage._plugin_id))
        await storage.set("last_weather", {"city": "Hangzhou"})
        return "stored"

    weather.__module__ = BOB_SUBMODULE
    tool = _make_tool(weather)
    context.add_llm_tools(tool)
    assert tool.handler_module_path == BOB_MODULE

    with plugin_scope("alice/weather"):
        results = [
            result
            async for result in FunctionToolExecutor._execute_local(
                tool, _make_run_context(context)
            )
        ]
        assert current_plugin_id.get() == "alice/weather"

    assert observed == [("bob/weather", "bob/weather")]
    assert recorder.calls == [
        ("plugin", "bob/weather", "last_weather", {"city": "Hangzhou"})
    ]
    assert results[0].content[0].text == "stored"


@pytest.mark.asyncio
async def test_non_plugin_tool_storage_still_requires_plugin_scope(monkeypatch):
    context = _make_context()
    observed = []

    async def plain_tool(event):
        observed.append(current_plugin_id.get())
        with pytest.raises(RuntimeError, match="plugin callback"):
            _ = context.storage
        return "ok"

    tool = _make_tool(plain_tool)
    context.add_llm_tools(tool)
    assert tool.handler_module_path == plain_tool.__module__
    assert plugin_id_for_callback(tool.handler, tool.handler_module_path) is None

    assert current_plugin_id.get() is None
    results = [
        result
        async for result in FunctionToolExecutor._execute_local(
            tool, _make_run_context(context)
        )
    ]

    assert observed == [None]
    assert results[0].content[0].text == "ok"


@pytest.fixture
def plugin_manager_pm(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "astrbot_root" / "data" / "plugins"
    plugin_dir.mkdir(parents=True, exist_ok=True)

    class MockContext:
        def __init__(self):
            self.stars = []
            self.service = PluginServiceRegistry()

        def get_all_stars(self):
            return self.stars

        def get_registered_star(self, name):
            for star in self.stars:
                if star.root_dir_name == name or star.name == name:
                    return star
            return None

    pm = PluginManager(cast(Any, MockContext()), cast(Any, {}))
    monkeypatch.setattr(pm, "plugin_store_path", str(plugin_dir))
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.get_astrbot_plugin_path",
        lambda: str(plugin_dir),
    )
    monkeypatch.setattr(
        star_manager_module,
        "get_astrbot_system_tmp_path",
        lambda: str(tmp_path / "system_temp"),
    )
    return pm


@pytest_asyncio.fixture
async def resource_preferences(tmp_path, monkeypatch):
    database = SQLiteDatabase(str(tmp_path / "preferences.db"))
    await database.initialize()
    preferences = SharedPreferences(database, str(tmp_path / "old.json"))
    monkeypatch.setattr(star_manager_module, "sp", preferences)
    try:
        yield preferences
    finally:
        await preferences.close()
        await database.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled", [False, True])
async def test_load_preserves_manual_partial_tool_handler(
    plugin_manager_pm, resource_preferences, monkeypatch, disabled
):
    plugin_name = "demo_partial_plugin"
    module_path = f"data.plugins.{plugin_name}.main"
    source_module = f"data.plugins.{plugin_name}.tools"

    class DemoPlugin:
        def __init__(self, context):
            self.context = context
            self.initialize_count = 0

        async def initialize(self):
            self.initialize_count += 1

    preset = {"prefix": "saved"}

    async def manual_tool(preset_arg, query):
        return preset_arg, query

    manual_tool.__module__ = source_module
    plugin_tool = FunctionTool(
        name="manual_search",
        description="manual search",
        parameters={"type": "object", "properties": {}},
        handler=functools.partial(manual_tool, preset),
        handler_module_path=module_path,
    )
    llm_tools = cast(Any, star_manager_module.llm_tools)
    monkeypatch.setattr(llm_tools, "func_list", [plugin_tool])

    metadata = StarMetadata(
        name=plugin_name,
        author="AstrBot Team",
        root_dir_name=plugin_name,
        module_path=module_path,
        star_cls_type=cast(Any, DemoPlugin),
        activated=not disabled,
    )
    star_registry.append(metadata)
    monkeypatch.setitem(star_map, module_path, metadata)
    cast(Any, plugin_manager_pm.context).stars.append(metadata)

    if disabled:
        await resource_preferences.put_async(
            SETTINGS_SCOPE,
            "legacy",
            "inactivated_plugins",
            [module_path],
        )

    async def mock_sync_command_configs():
        return None

    monkeypatch.setattr(
        plugin_manager_pm,
        "_get_plugin_modules",
        lambda: [{"pname": plugin_name, "module": "main"}],
    )
    monkeypatch.setattr(
        plugin_manager_pm,
        "_import_plugin_with_dependency_recovery",
        AsyncMock(return_value=ModuleType(module_path)),
    )
    monkeypatch.setattr(plugin_manager_pm, "_load_plugin_metadata", lambda **_: None)
    monkeypatch.setattr(
        star_manager_module,
        "sync_command_configs",
        mock_sync_command_configs,
    )

    success, error = await plugin_manager_pm.load(specified_module_path=module_path)

    assert success is True
    assert error is None
    assert isinstance(plugin_tool.handler, functools.partial)
    assert plugin_tool.handler.func is manual_tool
    assert plugin_tool.handler.args == (preset,)
    if disabled:
        assert metadata.star_cls is None
        assert plugin_tool.active is False
    else:
        assert isinstance(metadata.star_cls, DemoPlugin)
        assert plugin_tool.handler.args[0] is not metadata.star_cls
        assert plugin_tool.active is True
    assert plugin_tool.handler_module_path == module_path
    assert (
        plugin_id_for_callback(plugin_tool.handler, plugin_tool.handler_module_path)
        == metadata.plugin_id
    )
    assert await plugin_tool.handler("query") == (preset, "query")
