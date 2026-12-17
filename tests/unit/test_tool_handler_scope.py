import functools
from types import SimpleNamespace

import pytest
from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.provider.func_tool_manager import FunctionToolManager
from astrbot.core.star.context import Context
from astrbot.core.star.star import StarMetadata, star_map, star_registry
from astrbot.core.utils import plugin_kv_store
from astrbot.core.utils.plugin_scope import (
    current_plugin_id,
    plugin_id_for_callback,
    plugin_scope,
)

BOB_ROOT = "handler_scope_bob"
BOB_MODULE = f"data.plugins.{BOB_ROOT}.main"
BOB_SUBMODULE = f"data.plugins.{BOB_ROOT}.tools.weather"
ALICE_ROOT = "handler_scope_alice"
ALICE_MODULE = f"data.plugins.{ALICE_ROOT}.main"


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


def _make_tool(handler) -> FunctionTool:
    return FunctionTool(
        name="weather",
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
