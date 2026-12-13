from dataclasses import replace
from types import SimpleNamespace

import pytest
from astrbot_sdk.capabilities import CapabilitySet
from astrbot_sdk.errors import CapabilityDenied, InvalidRequest, NotFound
from astrbot_sdk.registration import HandlerKind
from astrbot_sdk.runtime.stdio_client import HandlerDescriptor, PluginHandshake
from astrbot_sdk.tools import ToolDefinition

from astrbot.core.provider.register import llm_tools
from astrbot.core.star.sdk_bridge.bindings import PluginBindings
from astrbot.core.star.sdk_bridge.handlers import build_handler
from astrbot.core.star.sdk_bridge.services.web import WebRouteService
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import star_handlers_registry


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(llm_tools, "func_list", [])
    return SimpleNamespace(
        module_path="sdk_bridge.binding_tests",
        context=SimpleNamespace(registered_web_apis=[]),
        grants=CapabilitySet.from_ids("llm.tool.register", "web.route"),
        client=lambda: None,
    )


@pytest.fixture
def static_handshake():
    return PluginHandshake(
        protocol_version=1,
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
@pytest.mark.parametrize(
    ("activated", "inactive", "expected"),
    [
        (True, [], True),
        (False, [], False),
        (True, ["sdk_test_tool", "dynamic"], False),
    ],
)
async def test_static_and_dynamic_tools_obey_activation_on_restart(
    host, static_handshake, activated, inactive, expected
):
    bindings = PluginBindings(host)
    plugin = StarMetadata(
        name="test", author="test", module_path=host.module_path, activated=activated
    )
    definition = ToolDefinition(name="dynamic", description="A startup tool")
    try:
        for generation in ("first", "restart"):
            await bindings.tools.handle(
                "register", {"definition": definition, "handler_id": generation}
            )
            if generation == "first":
                bindings.publish(static_handshake, plugin, inactive)
            assert llm_tools.get_func("dynamic") is None
            bindings.activate_dynamic()
            assert llm_tools.get_func("dynamic").active is expected
            static = llm_tools.get_func("sdk_test_tool")
            assert static.active is expected
            bindings.clear_dynamic()
            assert llm_tools.get_func("dynamic") is None
            assert llm_tools.get_func("sdk_test_tool") is static
    finally:
        bindings.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
async def test_restart_keeps_latest_dynamic_tool_setting_after_failed_retry(
    host, static_handshake, active
):
    bindings = PluginBindings(host)
    plugin = StarMetadata(name="test", author="test", module_path=host.module_path)
    definition = ToolDefinition(name="dynamic", description="A startup tool")
    try:
        await bindings.tools.handle(
            "register", {"definition": definition, "handler_id": "first"}
        )
        bindings.publish(static_handshake, plugin, ["dynamic"] if active else [])
        bindings.activate_dynamic()
        tool = llm_tools.get_func("dynamic")
        assert tool.active is not active
        tool.active = active
        bindings.clear_dynamic()

        await bindings.tools.handle(
            "register", {"definition": definition, "handler_id": "failed"}
        )
        bindings.clear_dynamic()

        await bindings.tools.handle(
            "register", {"definition": definition, "handler_id": "retry"}
        )
        bindings.activate_dynamic()
        assert llm_tools.get_func("dynamic").active is active
    finally:
        bindings.close()


@pytest.mark.asyncio
async def test_tool_refs_expire_on_unregister_and_runner_exit(host):
    bindings = PluginBindings(host)
    other = PluginBindings(host)
    name = "sdk_test_weather"
    definition = ToolDefinition(name=name, description="Weather")
    first = {"name": name, "handler_id": "first"}
    second = {"name": name, "handler_id": "second"}
    try:
        await bindings.tools.handle("register", {**first, "definition": definition})
        assert llm_tools.get_func(name) is None
        bindings.activate_dynamic()
        assert llm_tools.get_func(name) is not None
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


@pytest.mark.parametrize(
    "details",
    [
        {"params": [{"name": "event", "type": "int"}]},
        {"params": [{"name": "handler_id", "type": "str"}]},
        {"params": [{"name": "x", "type": "int"}] * 2},
        {"params": [{"name": "x", "type": "unknown"}]},
        {"params": [{"name": "x", "type": "int", "required": False, "default": True}]},
        {
            "params": [
                {"name": "x", "type": "int", "required": False, "default": 0},
                {"name": "y", "type": "str"},
            ]
        },
        {"aliases": ["other test"]},
        {"platforms": "webchat"},
        {"message_types": ["unsupported"]},
        {"roles": ["admin", "unknown"]},
    ],
)
def test_invalid_command_declaration_rolls_back_previous_handlers(
    host, static_handshake, details
):
    bindings = PluginBindings(host)
    owner = StarMetadata(name="test", author="test", module_path=host.module_path)
    handshake = replace(
        static_handshake,
        handlers=(
            HandlerDescriptor("valid", HandlerKind.COMMAND, "", 0, {"path": "ping"}),
            HandlerDescriptor(
                "invalid", HandlerKind.COMMAND, "", 0, {"path": "test", **details}
            ),
        ),
    )
    with pytest.raises(InvalidRequest):
        bindings.publish(handshake, owner, [])
    assert not star_handlers_registry.get_handlers_by_module_name(host.module_path)


def test_message_scope_allows_any_declared_platform_and_role(host):
    from tests.unit.test_sdk_bridge_native_apis import core_event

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
