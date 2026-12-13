from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from astrbot_sdk.assets import AssetRef
from astrbot_sdk.errors import RemotePluginError
from astrbot_sdk.events import MessageType
from astrbot_sdk.message_components import (
    At,
    AtAll,
    Image,
    Plain,
    Reply,
    UnknownSegment,
)
from astrbot_sdk.messages import MessageChain
from astrbot_sdk.results import Propagation, message_result

from astrbot.core.message import components as core_comp
from astrbot.core.message.message_event_result import (
    MessageChain as CoreMessageChain,
)
from astrbot.core.message.message_event_result import (
    MessageEventResult,
)
from astrbot.core.platform.message_type import MessageType as CoreMessageType
from astrbot.core.star.sdk_bridge import is_sdk_plugin_dir
from astrbot.core.star.sdk_bridge.convert import (
    SDK_EVENT_EXTRA_KEY,
    apply_sdk_result,
    to_core_chain,
    to_sdk_chain,
    to_sdk_event,
)
from astrbot.core.star.sdk_bridge.services.assets import AssetStore
from astrbot.core.star.star import PluginRuntimeKind, star_map, star_registry
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from tests.unit.sdk_runtime import SDKTestPlugin


class FakeCoreEvent:
    """Minimal AstrMessageEvent stand-in for bridge tests."""

    def __init__(self, text: str = "greet 2", components=None) -> None:
        self._components = components
        self.unified_msg_origin = "webchat:FriendMessage:user-1"
        # The real AstrMessageEvent carries the id on message_obj, not on itself.
        self.message_obj = SimpleNamespace(message_id="m-1")
        self.role = "member"
        self.is_wake = True
        self.is_at_or_wake_command = True
        self.plugins_name = None
        self.trace = MagicMock()
        self._text = text
        # The real AstrMessageEvent exposes the raw text as an attribute too
        # (CommandGroupFilter reads it directly).
        self.message_str = text
        self._extras: dict[str, Any] = {}
        self._result = None
        self._stopped = False
        self._has_send_oper = False

    def get_platform_name(self):
        return "webchat"

    def get_message_type(self):
        # Mirrors the real event: the message type lives in the UMO string.
        return CoreMessageType(self.unified_msg_origin.split(":", 2)[1])

    def get_messages(self):
        if self._components is not None:
            return self._components
        return [core_comp.Plain(self._text)]

    def get_message_str(self):
        return self._text

    def get_sender_id(self):
        return "user-1"

    def get_sender_name(self):
        return "Moon"

    def set_extra(self, key, value):
        self._extras[key] = value

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def set_result(self, result):
        self._result = result

    def get_result(self):
        return self._result

    def clear_result(self):
        self._result = None

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped


class FakeKVStore:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str, str], Any] = {}

    async def put_async(self, scope, plugin_id, key, value):
        self.data[(scope, plugin_id, key)] = value

    async def get_async(self, scope, plugin_id, key, default=None):
        return self.data.get((scope, plugin_id, key), default)

    async def remove_async(self, scope, plugin_id, key):
        self.data.pop((scope, plugin_id, key), None)


def test_is_sdk_plugin_dir(tmp_path: Path) -> None:
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "metadata.yaml").write_text("name: legacy\nauthor: a\n", "utf-8")
    assert not is_sdk_plugin_dir(legacy)

    sdk = tmp_path / "sdk"
    sdk.mkdir()
    (sdk / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "runtime": {"api": "sdk"},
            },
        ),
        "utf-8",
    )
    assert is_sdk_plugin_dir(sdk)
    (sdk / "metadata.yaml").rename(sdk / "metadata.yml")
    assert is_sdk_plugin_dir(sdk)

    assert not is_sdk_plugin_dir(tmp_path / "missing")


@pytest.mark.parametrize("core_text", ["greet 2", ""])
def test_to_sdk_event_converts_core_event(core_text: str) -> None:
    event = FakeCoreEvent(
        text=core_text,
        components=[
            core_comp.Plain("hello "),
            core_comp.At(qq="123", name="Moon"),
            core_comp.AtAll(),
        ],
    )
    sdk_event = to_sdk_event(
        event,
        command_path="greet",
        arguments={"times": 2},
    )
    assert sdk_event.umo.platform_id == "webchat"
    assert sdk_event.umo.session_id == "user-1"
    assert sdk_event.is_private
    assert sdk_event.platform_type == "webchat"
    assert sdk_event.sender.name == "Moon"
    assert sdk_event.get_sender_id() == event.get_sender_id()
    assert sdk_event.get_sender_name() == event.get_sender_name()
    assert sdk_event.role == event.role
    assert sdk_event.is_private_chat()
    assert sdk_event.get_message_type() is MessageType.PRIVATE
    assert sdk_event.get_platform_name() == event.get_platform_name()
    assert sdk_event.get_platform_id() == "webchat"
    assert sdk_event.unified_msg_origin == event.unified_msg_origin
    assert sdk_event.message_str == core_text
    assert sdk_event.get_message_str() == core_text
    assert sdk_event.text == "hello "
    assert sdk_event.command is not None
    assert sdk_event.command.path == "greet"
    assert sdk_event.command.arguments == {"times": 2}

    chain = sdk_event.message
    segments = sdk_event.get_messages()
    assert segments == list(chain)
    segments.clear()
    assert len(chain) == 3
    assert isinstance(chain[0], Plain) and chain[0].text == "hello "
    assert isinstance(chain[1], At) and chain[1].user_id == "123"
    assert isinstance(chain[2], AtAll)


@pytest.mark.asyncio
async def test_local_sdk_config_loads_and_applies_dashboard_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from astrbot.dashboard.services.config_service import ConfigFileService

    plugin_root = tmp_path / "sdk_config"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import Plugin, lifecycle, on

class TestPlugin(Plugin):
    previous = ""

    @lifecycle.config_changed
    async def config_changed(self, event):
        self.previous = event.previous["greeting"]

    @on.command("greet")
    async def greet(self, event):
        yield event.reply(f"{self.previous}:{self.config['greeting']}")
""",
    )
    (plugin_root / "_conf_schema.json").write_text(
        json.dumps({"greeting": {"type": "string", "default": "Hello"}}),
        encoding="utf-8",
    )
    config_dir = tmp_path / "config"
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.get_astrbot_config_path",
        lambda: str(config_dir),
    )
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    bridge = SDKTestPlugin(plugin_root, MagicMock())
    manager = bridge.manager
    service = ConfigFileService(SimpleNamespace(plugin_manager=manager))
    try:
        await bridge.start()
        metadata = star_map[bridge.module_path]
        assert metadata.config == {"greeting": "Hello"}
        assert service.get_plugin_metadata_by_name(metadata.name) is metadata
        handler = star_handlers_registry.star_handlers_map[
            f"{bridge.module_path}_greet"
        ]
        original = FakeCoreEvent("greet")
        async for _ in handler.handler(original):
            pass
        assert original.get_result().chain[0].text == ":Hello"

        await service.save_plugin_configs({"greeting": "你好"}, metadata.name)
        config_path = config_dir / "sdk_config_config.json"
        assert json.loads(config_path.read_text(encoding="utf-8-sig")) == {
            "greeting": "你好"
        }
        event = FakeCoreEvent("greet")
        async for _ in handler.handler(event):
            pass
        assert event.get_result().chain[0].text == "Hello:你好"
    finally:
        await bridge.stop()


def test_external_sdk_config_imports_inline_values_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema_path = tmp_path / "schemas" / "_conf_schema.json"
    schema_path.parent.mkdir()
    schema = {
        "greeting": {"type": "string", "default": "Hello"},
        "enabled": {"type": "bool", "default": False},
    }
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.get_astrbot_config_path",
        lambda: str(tmp_path),
    )
    from astrbot.core.star.runtime.base import PluginLoadCandidate
    from astrbot.core.star.star_manager import PluginManager

    manager = PluginManager(MagicMock(), {})
    candidate = PluginLoadCandidate(
        "",
        "sdk_bridge.external",
        "external",
        tmp_path / "external",
        False,
        runtime_kind=PluginRuntimeKind.SDK,
        external={
            "config_schema_path": "schemas/_conf_schema.json",
            "config": {"greeting": "Imported"},
        },
    )

    config, runner_values = manager._load_plugin_config(candidate)
    assert config.schema == schema
    assert runner_values == {"greeting": "Imported", "enabled": False}
    config.save_config({"greeting": "Saved"})

    _, runner_values = manager._load_plugin_config(candidate)
    assert runner_values == {"greeting": "Saved", "enabled": False}
    assert (
        json.loads((tmp_path / "external_config.json").read_text(encoding="utf-8-sig"))
        == runner_values
    )


def test_to_sdk_chain_registers_local_media(tmp_path: Path) -> None:
    store = AssetStore(tmp_path / "assets", "plugin.test")
    image_file = tmp_path / "pic.png"
    image_file.write_bytes(b"\x89png")

    chain = to_sdk_chain(
        [core_comp.Image.fromFileSystem(str(image_file))],
        asset_store=store,
    )
    segment = chain[0]
    assert isinstance(segment, Image)
    assert isinstance(segment.source, AssetRef)

    # The plugin can echo the AssetRef back; the bridge resolves it through
    # the same store into a local-file core component.
    components = to_core_chain(chain, resolve_asset=store.resolve)
    assert isinstance(components[0], core_comp.Image)
    # core's fromFileSystem wraps the resolved path in a file:// URL.
    assert components[0].file == f"file://{store.resolve(segment.source)}"

    # Without a store, local media still degrades to an inert segment.
    degraded = to_sdk_chain([core_comp.Image.fromFileSystem(str(image_file))])
    assert isinstance(degraded[0], UnknownSegment)

    # Unreadable paths degrade even with a store present.
    missing = to_sdk_chain(
        [core_comp.Image.fromFileSystem(str(tmp_path / "missing.png"))],
        asset_store=store,
    )
    assert isinstance(missing[0], UnknownSegment)


def test_to_core_chain_converts_outbound() -> None:
    chain = MessageChain(
        Plain("hi"),
        At(user_id="42", name="Moon"),
        AtAll(),
        Reply(id="m-9", sender_id="42", sender_name="Moon", text="quoted"),
    )
    components = to_core_chain(chain)
    assert isinstance(components[0], core_comp.Plain)
    assert components[0].text == "hi"
    assert isinstance(components[1], core_comp.At)
    assert str(components[1].qq) == "42"
    assert isinstance(components[2], core_comp.AtAll)
    assert isinstance(components[3], core_comp.Reply)
    assert str(components[3].id) == "m-9"


def test_apply_sdk_result_sets_result_and_stop() -> None:
    event = FakeCoreEvent()
    apply_sdk_result(event, message_result("hello", propagation=Propagation.STOP))
    result = event.get_result()
    assert isinstance(result, MessageEventResult)
    assert result.chain[0].text == "hello"
    assert event.is_stopped()


@pytest.mark.asyncio
async def test_bridge_message_handler_registration_and_invoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_root = tmp_path / "msg_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import MessageEvent, on, Plugin
from astrbot_sdk.events import MessageType

class TestPlugin(Plugin):
    @on.message(
        message_types={MessageType.GROUP},
        regex=r"^echo\\s+",
        priority=5,
    )
    async def echo(self, event: MessageEvent):
        yield event.reply(f"echo: {event.text.strip()[5:].strip()}")
""",
        capabilities=[{"id": "message.receive"}],
    )
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.storage.sp",
        FakeKVStore(),
    )

    context = MagicMock()
    bridge = SDKTestPlugin(plugin_root, context)
    full_name = f"sdk_bridge.{plugin_root.name}_echo"
    try:
        await bridge.start()
        handler = star_handlers_registry.star_handlers_map[full_name]
        assert handler.extras_configs["priority"] == 5

        # Regex + message type filters are compiled onto core filter objects.
        group_event = FakeCoreEvent("echo hello world")
        group_event.unified_msg_origin = "webchat:GroupMessage:group-1"
        assert all(f.filter(group_event, None) for f in handler.event_filters)

        private_event = FakeCoreEvent("echo hello")
        assert not all(f.filter(private_event, None) for f in handler.event_filters)

        non_match = FakeCoreEvent("hello")
        non_match.unified_msg_origin = "webchat:GroupMessage:group-1"
        assert not all(f.filter(non_match, None) for f in handler.event_filters)

        # The stub invokes the remote handler without command params.
        replies = []
        async for _ in handler.handler(group_event):
            if group_event.get_result():
                replies.append(group_event.get_result().chain[0].text)
            group_event.clear_result()
        assert replies == ["echo: hello world"]
    finally:
        await bridge.stop()

    assert full_name not in star_handlers_registry.star_handlers_map


@pytest.mark.asyncio
async def test_bridge_tool_registration_and_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_root = tmp_path / "tool_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from typing import Annotated

from astrbot_sdk import Plugin, on
from astrbot_sdk.tools import ToolCallContext

class TestPlugin(Plugin):
    @on.tool(name="get_weather", description="Get weather for a city")
    async def get_weather(
        self,
        call: ToolCallContext,
        city: Annotated[str, "City name"],
        days: int = 1,
    ) -> str:
        call.event.set_extra("weather_city", city)
        return f"{city}: sunny x{days} (call={bool(call.id)}, umo={call.umo is not None})"
""",
        capabilities=[{"id": "llm.tool.register"}],
    )
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.storage.sp",
        FakeKVStore(),
    )

    from astrbot.core.provider.register import llm_tools

    context = MagicMock()
    bridge = SDKTestPlugin(plugin_root, context)
    try:
        await bridge.start()

        tool = llm_tools.get_func("get_weather")
        assert tool is not None
        assert tool.description == "Get weather for a city"
        properties = tool.parameters["properties"]
        assert properties["city"]["type"] == "string"
        assert properties["city"]["description"] == "City name"
        assert properties["days"]["type"] == "number"

        # The tool is attributed to the bridge plugin so plugin-level
        # activation and per-plugin tool listing apply.
        assert tool.handler_module_path == bridge.module_path
        assert tool.active is True
        tool_handlers = [
            handler
            for handler in star_handlers_registry.get_handlers_by_module_name(
                bridge.module_path,
            )
            if handler.event_type == EventType.OnCallingFuncToolEvent
        ]
        assert len(tool_handlers) == 1
        assert tool_handlers[0].handler_name == "get_weather"
        assert tool_handlers[0].desc == "Get weather for a city"

        # The core tool executor invokes handler(event, **tool_args).
        event = FakeCoreEvent("weather?")
        result = await tool.handler(event, city="shanghai", days=3)
        assert result == "shanghai: sunny x3 (call=True, umo=True)"
        assert to_sdk_event(event).get_extra("weather_city") == "shanghai"
    finally:
        await bridge.stop()

    assert llm_tools.get_func("get_weather") is None
    assert not [
        handler
        for handler in star_handlers_registry.get_handlers_by_module_name(
            bridge.module_path,
        )
        if handler.event_type == EventType.OnCallingFuncToolEvent
    ]


@pytest.mark.asyncio
async def test_bridge_respects_persisted_inactivation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plugin disabled before a restart stays disabled, keeps its logo."""
    plugin_root = tmp_path / "disabled_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import Plugin, on

class TestPlugin(Plugin):
    @on.command("ping")
    async def ping(self, event):
        yield event.reply("pong")
""",
        capabilities=[{"id": "message.receive"}],
    )
    (plugin_root / "logo.png").write_bytes(b"png")
    module_path = f"sdk_bridge.{plugin_root.name}"
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.sp",
        SimpleNamespace(
            global_get=AsyncMock(
                side_effect=lambda key, default: (
                    [module_path] if key == "inactivated_plugins" else default
                )
            )
        ),
    )
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.legacy_setting", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.global_settings", AsyncMock(return_value={})
    )
    bridge = SDKTestPlugin(plugin_root, MagicMock())
    bridge.manager.plugin_config_path = str(tmp_path / "config")
    bridge.manager.reserved_plugin_path = str(tmp_path / "builtin")
    try:
        assert await bridge.manager.load(module_path) == (True, None)
        metadata = star_map[module_path]
        assert metadata.activated is False
        assert metadata.logo_path == str(plugin_root / "logo.png")

        assert module_path not in bridge.manager._runtimes
        assert not star_handlers_registry.get_handlers_by_module_name(module_path)
        visible = [
            handler
            for handler in star_handlers_registry.get_handlers_by_event_type(
                EventType.AdapterMessageEvent,
                only_activated=True,
            )
            if handler.handler_module_path == module_path
        ]
        assert visible == []
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_bridge_dynamic_tool_registration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_root = tmp_path / "dyn_tool_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from typing import Annotated

from astrbot_sdk import Plugin, lifecycle
from astrbot_sdk.tools import ToolDefinition

class TestPlugin(Plugin):
    @lifecycle.startup
    async def startup(self) -> None:
        async def server_time(zone: Annotated[str, "Timezone name"]) -> str:
            return f"noon in {zone}"

        self._tool_ref = await self.ctx.tools.register(
            ToolDefinition(
                name="server_time",
                description="Get the server time",
            ),
            server_time,
        )

    @lifecycle.shutdown
    async def shutdown(self, event) -> None:
        await self.ctx.tools.unregister(self._tool_ref)
""",
        capabilities=[{"id": "llm.tool.register"}],
    )
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.storage.sp",
        FakeKVStore(),
    )

    from astrbot.core.provider.register import llm_tools

    context = MagicMock()
    bridge = SDKTestPlugin(plugin_root, context)
    try:
        await bridge.start()

        # Registered during Runner startup with the derived string param.
        tool = llm_tools.get_func("server_time")
        assert tool is not None
        assert tool.parameters["properties"]["zone"]["type"] == "string"
        assert tool.parameters["properties"]["zone"]["description"] == "Timezone name"

        event = FakeCoreEvent("time?")
        assert await tool.handler(event, zone="UTC") == "noon in UTC"

        # A replacement Runner must own a new reference with the same activation.
        from tests.unit.test_sdk_bridge_supervisor import wait_for_client

        tool.active = False
        client = bridge.runtime.host.client()
        client.kill_process()
        await wait_for_client(bridge.runtime._supervisor, old_client=client)
        replacement = llm_tools.get_func("server_time")
        assert replacement is not None and replacement is not tool
        assert not replacement.active
        replacement.active = True
        assert await replacement.handler(event, zone="UTC") == "noon in UTC"

        # Shutdown unregisters the tool from the core registry.
        await bridge.stop()
        assert llm_tools.get_func("server_time") is None
    finally:
        await bridge.stop()


def test_in_process_loader_skips_sdk_plugin_dirs(tmp_path: Path) -> None:
    from astrbot.core.star.star_manager import PluginManager

    legacy = tmp_path / "legacy_plugin"
    legacy.mkdir()
    (legacy / "main.py").write_text("# in-process", "utf-8")
    (legacy / "metadata.yaml").write_text("runtime:\n  isolated: true\n", "utf-8")
    sdk = tmp_path / "sdk_plugin"
    sdk.mkdir()
    (sdk / "main.py").write_text("# sdk", "utf-8")
    (sdk / "metadata.yaml").write_text(
        yaml.safe_dump({"schema_version": 2, "runtime": {"api": "sdk"}}),
        "utf-8",
    )

    modules = PluginManager._get_modules(str(tmp_path))
    assert [m["pname"] for m in modules] == ["legacy_plugin"]
    assert modules[0]["runtime_kind"] is PluginRuntimeKind.IN_PROCESS


def write_sdk_plugin(plugin_root: Path, source: str, *, capabilities=None) -> None:
    plugin_root.mkdir()
    (plugin_root / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "name": f"plugin_{plugin_root.name}",
                "desc": "bridge test plugin",
                "author": "AstrBot",
                "version": "1.0.0",
                "runtime": {
                    "api": "sdk",
                    "entrypoint": "main:TestPlugin",
                    "sdk_version": ">=0.1,<0.2",
                },
                "capabilities": {"required": capabilities or []},
            },
        ),
        "utf-8",
    )
    (plugin_root / "main.py").write_text(source, "utf-8")


def test_sdk_dependency_orders_native_consumer(tmp_path):
    from astrbot.core.star.star_manager import PluginManager

    write_sdk_plugin(tmp_path / "provider", "")
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    (consumer / "metadata.yaml").write_text(
        "name: plugin_consumer\nauthor: AstrBot\nversion: 1.0.0\ndesc: consumer\n"
        "dependencies:\n  astrbot/plugin_provider: '>=1,<2'\n",
        encoding="utf-8",
    )
    manager = PluginManager(MagicMock(), {})
    manager.plugin_store_path = str(tmp_path)
    plan = manager._plan_plugin_loads(
        [
            {"pname": "consumer", "module": "main"},
            {"pname": "provider", "module": "", "runtime_kind": PluginRuntimeKind.SDK},
        ],
        None,
        None,
        lambda path, plugin_id: False,
    )
    assert all(item.error is None for item in plan), plan
    assert [item.runtime_kind for item in plan] == [
        PluginRuntimeKind.SDK,
        PluginRuntimeKind.IN_PROCESS,
    ]
    assert [item.module_path for item in plan] == [
        "sdk_bridge.provider",
        "data.plugins.consumer.main",
    ]


@pytest.mark.asyncio
async def test_reload_requires_host_grant_for_caller_and_target(tmp_path, monkeypatch):
    from astrbot_sdk.errors import CapabilityDenied

    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.get_astrbot_config_path",
        lambda: str(tmp_path),
    )
    root = tmp_path / "caller"
    write_sdk_plugin(
        root,
        """
from astrbot_sdk import MessageEvent, Plugin, on

class TestPlugin(Plugin):
    @on.command("restart")
    async def restart(self, event: MessageEvent):
        ok, error = await self.ctx.plugins.reload("acme/search")
        return event.reply("ok" if ok else error)
""",
    )
    path = root / "metadata.yaml"
    metadata = yaml.safe_load(path.read_text("utf-8"))
    metadata["capabilities"]["optional"] = [{"id": "plugin.reload"}]
    path.write_text(yaml.safe_dump(metadata), encoding="utf-8")
    ctx = MagicMock()
    for installation in (None, "wrong", "caller"):
        if installation:
            (tmp_path / "sdk_bridge_grants.json").write_text(
                json.dumps(
                    {
                        "astrbot/plugin_caller": {
                            "installation": installation,
                            "plugin.reload": ["acme/search", "astrbot/plugin_caller"],
                        }
                    }
                ),
                encoding="utf-8",
            )
        bridge = SDKTestPlugin(root, ctx)
        manager = bridge.manager
        manager.reload = AsyncMock(return_value=(True, None))
        try:
            await bridge.start()
            service = bridge.runtime.host.services["plugin.reload"]
            if installation != "caller":
                assert not bridge.runtime.host.grants.has("plugin.reload")
                with pytest.raises(CapabilityDenied):
                    await service.handle("reload", {"plugin_id": "acme/search"})
                continue
            for target in (bridge.plugin_id, "acme/other"):
                with pytest.raises(CapabilityDenied):
                    await service.handle("reload", {"plugin_id": target})
            async with manager._pm_lock:
                with pytest.raises(CapabilityDenied):
                    await service.handle("reload", {"plugin_id": "acme/search"})
            event = FakeCoreEvent("restart")
            handler = star_handlers_registry.star_handlers_map[
                f"{bridge.module_path}_restart"
            ]
            async for _ in handler.handler(event):
                pass
            assert event.get_result().chain[0].text == "ok"
        finally:
            await bridge.stop()
    manager.reload.assert_awaited_once_with(authorized_plugin_id="acme/search")


@pytest.mark.asyncio
async def test_service_codec_and_provider_lifetime(tmp_path, monkeypatch):
    from typing import Protocol

    from astrbot.core.star.plugin_service import (
        PluginServiceRegistry,
        ServiceUnavailableError,
    )
    from astrbot.core.star.service_contract import service_contract
    from astrbot.core.star.star import StarMetadata
    from astrbot.core.utils.plugin_scope import plugin_scope

    @service_contract("echo")
    class Echo(Protocol):
        async def echo(self, value): ...

    class Native:
        async def echo(self, value):
            assert isinstance(value, MessageChain), type(value)
            return value

    ctx = MagicMock()
    registry = ctx.service = PluginServiceRegistry()
    native = StarMetadata(name="native", author="test")
    with plugin_scope(native.plugin_id), registry._lifecycle(native):
        registry.provide((Echo, Native()))
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    write_sdk_plugin(
        tmp_path / "provider",
        """
from typing import Protocol
from astrbot_sdk import Plugin, lifecycle, service_contract, UMO

@service_contract("echo")
class Echo(Protocol):
    async def echo(self, value, *, origin): ...

class TestPlugin(Plugin):
    @lifecycle.startup
    async def start(self):
        self.ctx.service.provide((Echo, self))

    async def echo(self, value, *, origin):
        assert isinstance(origin, UMO), type(origin)
        return {"value": value, "origin": origin}
""",
        capabilities=[{"id": "service.provide"}],
    )
    write_sdk_plugin(
        tmp_path / "consumer",
        """
from astrbot_sdk import Plugin, on, lifecycle, MessageEvent, ServiceRequirement, requires_services, ServiceUnavailableError

@requires_services([ServiceRequirement("remote", "astrbot/plugin_provider", "echo")])
class TestPlugin(Plugin):
    @lifecycle.startup
    async def start(self):
        self.ctx.service.attach(self)
        self.count = 0

    async def on_services_ready(self):
        self.count += 1

    async def on_services_lost(self):
        self.count -= 1

    @on.command("call")
    async def call(self, event: MessageEvent):
        assert self.count == 1 and self.ctx.astrbot_version, (self.count, self.ctx.astrbot_version)
        assert await self.ctx.service.probe("test/native", "echo")
        local = await self.ctx.service.require("test/native", "echo")
        value = await local.echo(event.message)
        if hasattr(self, "old"):
            try:
                await self.old.echo(value, origin=event.umo)
            except ServiceUnavailableError:
                pass
            else:
                raise AssertionError("old handle still active")
        self.old = self.remote
        result = await self.remote.echo(value, origin=event.umo)
        assert result["origin"] == event.umo, result
        return event.reply(result["value"].text)
""",
        capabilities=[{"id": "service.call"}],
    )
    consumer = SDKTestPlugin(tmp_path / "consumer", ctx)
    provider = SDKTestPlugin(tmp_path / "provider", ctx)
    try:
        await consumer.start()
        for _ in range(2):
            await provider.start()
            await asyncio.gather(
                *(
                    component.task
                    for component in registry._components.values()
                    if component.task
                )
            )
            event = FakeCoreEvent("hello")
            handler = star_handlers_registry.star_handlers_map[
                f"{consumer.module_path}_call"
            ]
            async for _item in handler.handler(event):
                pass
            assert event.get_result().chain[0].text == "hello"
            remote = await registry.require(provider.plugin_id, "echo", timeout=0)
            umo = to_sdk_event(event).umo
            assert (await remote.echo(b"bytes", origin=umo))["value"] == b"bytes"
            await provider.stop()
            with pytest.raises(ServiceUnavailableError):
                await remote.echo(None, origin=umo)
    finally:
        await consumer.stop()
        await provider.stop()


@pytest.mark.asyncio
async def test_proactive_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    write_sdk_plugin(
        tmp_path / "streamer",
        """
from astrbot_sdk import Plugin, on, MessageEvent

class TestPlugin(Plugin):
    @on.command("live")
    async def live(self, event: MessageEvent):
        async def chunks():
            yield "one"
            yield "two"
        await self.ctx.messages.send_streaming(chunks())
""",
        capabilities=[{"id": "message.send"}],
    )
    bridge = SDKTestPlugin(tmp_path / "streamer", MagicMock())
    sent = []

    async def capture(stream, fallback):
        async for chain in stream:
            sent.append(chain.chain[0].text)

    event = FakeCoreEvent()
    event.send_streaming = capture
    try:
        await bridge.start()
        handlers = star_handlers_registry.star_handlers_map
        async for _ in handlers[f"{bridge.module_path}_live"].handler(event):
            pass
        assert sent == ["one", "two"]
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_event_extras_reach_later_handlers_after_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer_root = tmp_path / "extra_writer"
    write_sdk_plugin(
        writer_root,
        """
from astrbot_sdk import MessageEvent, Plugin, on

class TestPlugin(Plugin):
    @on.command("write")
    async def write(self, event: MessageEvent):
        assert event.get_extra("agent_metadata") == {"trigger": "test"}
        assert event.get_extra("agent_stop_requested") is None
        event.set_extra("style", "short")
        yield event.reply(event.get_extra("style"))
        event.set_extra("agent_stop_requested", "plugin value")

    @on.command("fail")
    async def fail(self, event: MessageEvent):
        event.set_extra("style", "discard")
        yield event.reply("before failure")
        raise ValueError("failed after yield")

    @on.command("stop")
    async def stop(self, event: MessageEvent):
        event.set_extra("style", "stopped")
        yield event.stop()
""",
    )
    reader_root = tmp_path / "extra_reader"
    write_sdk_plugin(
        reader_root,
        """
from astrbot_sdk import MessageEvent, Plugin, on

class TestPlugin(Plugin):
    @on.command("read")
    async def read(self, event: MessageEvent):
        return event.reply(event.get_extra("style", "unset"))
""",
    )
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root",
        lambda: tmp_path / "assets",
    )
    writer = SDKTestPlugin(writer_root, MagicMock())
    reader = SDKTestPlugin(reader_root, MagicMock())
    try:
        await writer.start()
        await reader.start()
        handlers = star_handlers_registry.star_handlers_map
        event = FakeCoreEvent("extras")
        event.set_extra("agent_metadata", {"trigger": "test"})
        event.set_extra("agent_stop_requested", False)

        write = handlers[f"{writer.module_path}_write"].handler
        async for _ in write(event):
            assert event.get_result().chain[0].text == "short"
            assert event.get_extra(SDK_EVENT_EXTRA_KEY) is None
        assert event.get_extra("agent_stop_requested") is False
        assert to_sdk_event(event).get_extra("agent_stop_requested") == "plugin value"

        fail = handlers[f"{writer.module_path}_fail"].handler
        with pytest.raises(RemotePluginError, match="failed after yield"):
            async for _ in fail(event):
                pass

        read = handlers[f"{reader.module_path}_read"].handler
        async for _ in read(event):
            pass
        assert event.get_result().chain[0].text == "short"
        unrelated = FakeCoreEvent("another message")
        async for _ in read(unrelated):
            pass
        assert unrelated.get_result().chain[0].text == "unset"

        stop = handlers[f"{writer.module_path}_stop"].handler
        async for _ in stop(event):
            pass
        assert event.is_stopped()
        assert to_sdk_event(event).get_extra("style") == "stopped"
    finally:
        await reader.stop()
        await writer.stop()


@pytest.mark.asyncio
async def test_bridge_rejects_non_python_language(tmp_path: Path) -> None:
    """Plugins declaring a language without a runner fail with a clear error."""
    plugin_root = tmp_path / "go_plugin"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import Plugin


class TestPlugin(Plugin):
    pass
""",
    )
    import yaml as _yaml

    metadata_path = plugin_root / "metadata.yaml"
    metadata = _yaml.safe_load(metadata_path.read_text("utf-8"))
    metadata["runtime"]["language"] = "go"
    metadata_path.write_text(_yaml.safe_dump(metadata), "utf-8")

    bridge = SDKTestPlugin(plugin_root, MagicMock())
    with pytest.raises(RuntimeError, match="runtime.language=go"):
        await bridge.start()


@pytest.mark.asyncio
async def test_bridge_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plugin_root = tmp_path / "bridge_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import MessageEvent, Plugin, on

class TestPlugin(Plugin):
    @on.command("greet")
    async def greet(self, event: MessageEvent, times: int, prefix: str = "hi"):
        count = await self.ctx.storage.get("count", 0) + 1
        await self.ctx.storage.set("count", count)
        for index in range(times):
            yield event.reply(f"{prefix} {event.sender.name} #{count}.{index}")
        await self.ctx.messages.send(event.umo, "done")
""",
        capabilities=[{"id": "message.send"}],
    )

    kv = FakeKVStore()
    monkeypatch.setattr("astrbot.core.star.sdk_bridge.services.storage.sp", kv)

    context = MagicMock()
    context.send_message = AsyncMock(return_value=True)

    bridge = SDKTestPlugin(plugin_root, context)
    full_name = f"sdk_bridge.{plugin_root.name}_greet"
    try:
        await bridge.start()

        # 注册到管线
        handler = star_handlers_registry.star_handlers_map[full_name]
        assert f"sdk_bridge.{plugin_root.name}" in star_map
        assert any(m.name == f"plugin_{plugin_root.name}" for m in star_registry)

        # 模拟 waking_check：指令匹配与参数解析
        event = FakeCoreEvent("greet 2")
        command_filter = handler.event_filters[0]
        assert command_filter.filter(event, {})
        parsed = event.get_extra("parsed_params")
        assert parsed == {"times": 2, "prefix": "hi"}

        # 模拟 star_request：驱动桥接 stub，验证 yield/ack 洋葱语义
        outputs = []
        async for _ in handler.handler(event, **parsed):
            result = event.get_result()
            outputs.append(result.chain[0].text if result else None)
            event.clear_result()
        assert outputs == ["hi Moon #1.0", "hi Moon #1.1"]

        # ctx.storage 经由 Host KV 持久化（插件命名空间）
        assert kv.data[("plugin", bridge.plugin_id, "count")] == 1

        # ctx.messages.send 经由 Context.send_message 主动发送
        context.send_message.assert_awaited_once()
        # A proactive send is independent of the command event.
        assert event._has_send_oper is False
        session, chain = context.send_message.await_args.args
        assert session.platform_id == "webchat"
        assert session.message_type is CoreMessageType.FRIEND_MESSAGE
        assert session.session_id == "user-1"
        # Context.send_message requires a MessageChain with a .chain list.
        assert isinstance(chain, CoreMessageChain)
        assert chain.chain[0].text == "done"
    finally:
        await bridge.stop()

    assert full_name not in star_handlers_registry.star_handlers_map
    assert f"sdk_bridge.{plugin_root.name}" not in star_map


@pytest.mark.asyncio
async def test_bridge_rejects_mismatched_alias(tmp_path: Path) -> None:
    plugin_root = tmp_path / "bad_alias"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import Plugin, on

class TestPlugin(Plugin):
    @on.command("math add", aliases=("calc plus",))
    async def add(self, a: int, b: int):
        return str(a + b)
""",
    )
    context = MagicMock()
    bridge = SDKTestPlugin(plugin_root, context)
    with pytest.raises(Exception, match="parent path"):
        await bridge.start()
    await bridge.stop()
