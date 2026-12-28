from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot_plugin.capabilities import CapabilitySet
from astrbot_plugin.errors import CapabilityDenied, InvalidRequest, NotFound
from astrbot_plugin.protocol import PROTOCOL_VERSION
from astrbot_plugin.registration import HandlerKind
from astrbot_plugin.runtime.client import HandlerDescriptor, PluginHandshake
from astrbot_plugin.tools import ToolDefinition

from astrbot.core.provider.register import llm_tools
from astrbot.core.star.sdk_bridge.bindings import PluginBindings
from astrbot.core.star.sdk_bridge.handlers import build_handler
from astrbot.core.star.sdk_bridge.host import PluginHost
from astrbot.core.star.sdk_bridge.services.web import WebRouteService
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import star_handlers_registry


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(llm_tools, "func_list", [])
    return PluginHost(
        plugin_id="test/test",
        module_path="sdk_bridge.binding_tests",
        context=SimpleNamespace(registered_web_apis=[]),
        grants=CapabilitySet.from_ids("llm.tool.register", "web.route"),
        client=Mock(),
        assets=Mock(),
        logger=Mock(),
        reload_plugin=AsyncMock(),
    )


@pytest.fixture
def static_handshake():
    return PluginHandshake(
        protocol_version=PROTOCOL_VERSION,
        sdk_version="0.0.1a1",
        plugin_id="test/test",
        name="test",
        version="1",
        schema_version=2,
        handlers=(
            HandlerDescriptor(
                "tool", HandlerKind.TOOL, "", 0, {"name": "sdk_test_tool"}
            ),
        ),
        capabilities=("llm.tool.register",),
    )


@pytest.mark.asyncio
async def test_tool_refs_expire_on_unregister_and_runner_exit(host, static_handshake):
    bindings = PluginBindings(host)
    other = PluginBindings(host)
    name = "sdk_test_weather"
    definition = ToolDefinition(name=name, description="Weather")
    first = {"name": name, "handler_id": "first"}
    second = {"name": name, "handler_id": "second"}
    try:
        await bindings.tools.handle("register", {**first, "definition": definition})
        assert llm_tools.get_func(name) is None
        plugin = StarMetadata(name="test", author="test", module_path=host.module_path)
        bindings.publish(static_handshake, plugin, [name, "sdk_test_tool"])
        bindings.activate_dynamic()
        expired = llm_tools.get_func(name).handler
        assert not llm_tools.get_func(name).active
        assert not llm_tools.get_func("sdk_test_tool").active
        await bindings.tools.handle("unregister", first)
        await bindings.tools.handle("register", {**second, "definition": definition})
        current = llm_tools.get_func(name)

        with pytest.raises(NotFound):
            await bindings.tools.handle("unregister", first)
        with pytest.raises(NotFound):
            await other.tools.handle("unregister", second)
        with pytest.raises(InvalidRequest):
            await other.tools.handle("register", {**first, "definition": definition})
        assert llm_tools.get_func(name) is current

        bindings.clear_dynamic()
        assert llm_tools.get_func(name) is None
        await bindings.tools.handle("register", {**first, "definition": definition})
        assert llm_tools.get_func(name) is None
        bindings.activate_dynamic()
        # Reusing a handler ID cannot revive an agent's cached callable.
        with pytest.raises(NotFound):
            await expired(None)
        with pytest.raises(NotFound):
            await bindings.tools.handle("unregister", second)
        assert llm_tools.get_func(name) is not None
    finally:
        bindings.close()
        other.close()
    assert llm_tools.get_func(name) is None


def test_web_route_owner_cannot_displace_or_remove_another_registration(host):
    routes = host.context.registered_web_apis
    service = WebRouteService(routes, host.client)
    service.register_route("/items", ["GET", "POST"], "")
    other = WebRouteService(routes, host.client)
    with pytest.raises(InvalidRequest):
        other.register_route("/items", ["post"], "")
    assert len(routes) == 1

    # Native code can replace a tuple in-place. A late unload must leave it alone.
    replacement = ("/items", host.client, ["GET", "POST"], "replacement")
    routes[0] = replacement
    service.unregister_all()
    service.unregister_all()
    assert routes == [replacement]


def test_denied_handshake_rolls_back_handlers_routes_and_tools(host, static_handshake):
    bindings = PluginBindings(host)
    plugin = StarMetadata(name="test", author="test", module_path=host.module_path)
    handshake = replace(
        static_handshake,
        handlers=(
            *static_handshake.handlers,
            HandlerDescriptor("observe", HandlerKind.MESSAGE, "", 0),
        ),
        capabilities=("web.route", "llm.tool.register", "message.receive"),
        web_routes=({"route": "/items", "methods": ["GET"]},),
    )
    try:
        with pytest.raises(CapabilityDenied, match="message.receive"):
            bindings.publish(handshake, plugin, [])
        assert host.context.registered_web_apis == []
        assert llm_tools.get_func("sdk_test_tool") is None
        assert not star_handlers_registry.get_handlers_by_module_name(host.module_path)
    finally:
        bindings.close()


def test_late_unload_preserves_replacement_handler_and_tool(host, static_handshake):
    bindings = PluginBindings(host)
    plugin = StarMetadata(name="test", author="test", module_path=host.module_path)
    name = "sdk_test_tool"
    bindings.publish(static_handshake, plugin, [])
    (key,) = plugin.star_handler_full_names
    replacement = replace(star_handlers_registry.get_handler_by_full_name(key))
    star_handlers_registry.append(replacement)
    try:
        llm_tools.add_func(name, [], "Replacement", replacement.handler)
        current = llm_tools.get_func(name)
        bindings.close()
        assert llm_tools.get_func(name) is current
        assert star_handlers_registry.get_handler_by_full_name(key) is replacement
        (remaining,) = star_handlers_registry.get_handlers_by_module_name(
            host.module_path
        )
        assert remaining is replacement
    finally:
        bindings.close()
        star_handlers_registry.remove(replacement)


def test_message_scope_allows_any_declared_platform_and_role(host):
    from tests.unit.sdk_runtime import core_event

    handler = build_handler(
        host,
        HandlerDescriptor(
            "hello",
            HandlerKind.MESSAGE,
            "",
            0,
            {
                "platforms": ["custom", "webchat"],
                "roles": ["admin", "member"],
                "message_types": ["private", "group"],
                "regex": "^hello$",
            },
        ),
    )
    event = core_event("hello")
    for name, role, expected in (
        ("custom", "member", True),
        ("webchat", "admin", True),
        ("telegram", "member", False),
    ):
        event.platform_meta.name, event.role = name, role
        assert all(f.filter(event, {}) for f in handler.event_filters) is expected
