from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from astrbot_plugin.assets import AssetRef
from astrbot_plugin.errors import RemotePluginError
from astrbot_plugin.message_components import File, Image, Record, Reply, UnknownSegment
from astrbot_plugin.messages import MessageChain

from astrbot.core.message import components as core_comp
from astrbot.core.message.message_event_result import (
    MessageChain as CoreMessageChain,
)
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.platform.message_type import MessageType as CoreMessageType
from astrbot.core.star.sdk_bridge.convert import (
    SDK_EVENT_EXTRA_KEY,
    to_core_chain,
    to_sdk_chain,
    to_sdk_event,
)
from astrbot.core.star.sdk_bridge.services.assets import AssetStore
from astrbot.core.star.star import PluginRuntimeKind, star_map
from astrbot.core.star.star_handler import star_handlers_registry
from astrbot.core.utils.pip_installer import PipInstaller
from astrbot.core.utils.plugin_scope import plugin_scope
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import (
    SDKTestPlugin,
    core_event,
    write_sdk_plugin,
)


@pytest.fixture(autouse=True)
def isolated_host(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    monkeypatch.setattr(
        "astrbot.core.star.star_manager.get_astrbot_config_path", lambda: str(tmp_path)
    )


@pytest.mark.asyncio
async def test_local_sdk_config_loads_and_applies_dashboard_changes(
    tmp_path: Path,
) -> None:
    from astrbot.dashboard.services.config_service import ConfigFileService

    plugin_root = tmp_path / "sdk_config"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_plugin import Star, lifecycle, on

class TestPlugin(Star):
    previous = ""

    @lifecycle.config_changed
    async def config_changed(self, event):
        self.previous = event.previous["greeting"]

    @on.command("greet")
    async def greet(self, event):
        yield event.plain_result(f"{self.previous}:{self.config['greeting']}")
""",
    )
    (plugin_root / "_conf_schema.json").write_text(
        json.dumps({"greeting": {"type": "string", "default": "Hello"}}),
        encoding="utf-8",
    )
    bridge = SDKTestPlugin(plugin_root, MagicMock())
    manager = bridge.manager
    service = ConfigFileService(SimpleNamespace(plugin_manager=manager))
    try:
        await bridge.start()
        metadata = star_map[bridge.module_path]
        assert metadata.config == {"greeting": "Hello"}
        await service.save_plugin_configs({"greeting": "你好"}, metadata.name)
        config_path = tmp_path / "sdk_config_config.json"
        assert json.loads(config_path.read_text(encoding="utf-8-sig")) == {
            "greeting": "你好"
        }
        event = core_event("greet")
        await bridge.invoke("greet", event)
        assert event.get_result().chain[0].text == "Hello:你好"
    finally:
        await bridge.stop()


def test_external_sdk_config_imports_inline_values_once(tmp_path: Path) -> None:
    schema_path = tmp_path / "schemas" / "_conf_schema.json"
    schema_path.parent.mkdir()
    schema = {
        "greeting": {"type": "string", "default": "Hello"},
        "enabled": {"type": "bool", "default": False},
    }
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    from astrbot.core.star.runtime.base import PluginLoadCandidate
    from astrbot.core.star.star_manager import PluginManager

    manager = PluginManager(MagicMock(), {}, PipInstaller(""))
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
    config.save_config({"greeting": "Saved"})

    _, runner_values = manager._load_plugin_config(candidate)
    assert runner_values == {"greeting": "Saved", "enabled": False}


@pytest.mark.asyncio
async def test_local_media_is_exchanged_only_as_asset_refs(tmp_path):
    store = AssetStore(tmp_path / "assets", "plugin/test")
    image = tmp_path / "pic.png"
    image.write_bytes(b"png")
    # Preprocessing updates file and path, but keeps the original recording URL.
    audio = tmp_path / "recording.wav"
    audio.write_bytes(b"wav")
    record = core_comp.Record(
        file=str(audio), path=str(audio), url="https://example.org/recording.mp3"
    )
    parts = [core_comp.Image.fromFileSystem(str(image)), record]
    assert isinstance(to_sdk_chain(parts)[0], UnknownSegment)
    event = core_event()
    with event_context(event):
        chain = to_sdk_chain(parts, asset_store=store, media_event=event)
        assert isinstance(chain[0].source, AssetRef)
        assert store.resolve(chain[1].source) == audio.resolve()
        result = await to_core_chain(chain, resolve_asset=store.resolve_input)
        assert result[0].file == image.resolve().as_uri()


@pytest.mark.asyncio
async def test_reply_preserves_quoted_media_without_resending_it(tmp_path):
    store = AssetStore(tmp_path / "assets", "plugin/test")
    quote = core_comp.Reply(
        id="original",
        chain=[
            core_comp.Image.fromBytes(b"png"),
            core_comp.Record.fromURL("https://example.org/audio.mp3"),
            core_comp.File(name="a.txt", url="https://example.org/a.txt"),
        ],
    )
    quote.chain.append(quote)
    event = core_event()
    with event_context(event):
        reply = to_sdk_chain([quote], asset_store=store, media_event=event)[0]
        assert isinstance(reply, Reply)
        image, record, file = reply.chain
        assert isinstance(image, Image) and isinstance(image.source, AssetRef)
        assert isinstance(record, Record) and isinstance(record.source, AssetRef)
        assert isinstance(file, File) and isinstance(file.source, AssetRef)
        assert file.filename == "a.txt"
        chain = await to_core_chain(
            MessageChain(reply, image), resolve_asset=store.resolve_input
        )
        assert store.resolve(image.source).read_bytes() == b"png"
        assert chain[1].file == store.resolve(image.source).as_uri()
        assert event._media.references[record.source.id].path is None
        assert event._media.references[file.source.id].path is None
    outbound = chain[0]
    assert outbound.id == "original"
    assert not outbound.chain


@pytest.mark.asyncio
async def test_tool_and_hook_reply_only_to_the_active_event(tmp_path):
    from astrbot_plugin.errors import InvalidRequest
    from astrbot_plugin.message_components import Plain

    from astrbot.core.pipeline.context_utils import call_event_hook
    from astrbot.core.provider.register import llm_tools
    from astrbot.core.star.star_handler import EventType

    root = tmp_path / "active_reply"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, hooks, on
from astrbot_plugin.message_components import Image
from astrbot_plugin.tools import ToolCallContext

class TestPlugin(Star):
    @on.tool(name="sdk_reply_check", description="Send a preview")
    async def preview(self, call: ToolCallContext) -> str:
        await call.event.reply(Image.from_bytes(b"preview", media_type="image/png"))
        call.event.set_extra("preview", {"$type": "bytes", "value": "b2s="})
        return "ok"

    @hooks.after_message_send()
    async def sent(self, event: MessageEvent):
        event.set_extra("confirmed", event.get_extra("preview"))
        await event.reply("sent")
""",
        capabilities=[
            {"id": "llm.tool.register"},
            {"id": "message.observe"},
            {"id": "message.send"},
        ],
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        event = core_event("preview")
        assert await llm_tools.get_func("sdk_reply_check").handler(event) == "ok"
        await call_event_hook(event, EventType.OnAfterMessageSentEvent)
        # Extra values remain ordinary JSON even when they resemble SDK envelopes.
        metadata = {"$type": "bytes", "value": "b2s="}
        assert event.get_extra(SDK_EVENT_EXTRA_KEY) == {
            "preview": metadata,
            "confirmed": metadata,
        }
        preview, sent = event.send.await_args_list
        assert isinstance(preview.args[0].chain[0], core_comp.Image)
        assert sent.args[0].chain[0].text == "sent"
        assert event.get_result() is None

        host = bridge.runtime.host
        with host.event_scope(event, to_sdk_event(event)) as source:
            token = source._source_token
        with pytest.raises(InvalidRequest, match="active source event"):
            await host.dispatch(
                host.grants["message.send"],
                "reply",
                {"source_token": token, "message": MessageChain(Plain("late"))},
            )
        assert event.send.await_count == 2
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_tool_ownership_across_runner_restart(tmp_path):
    from astrbot_plugin.errors import HostUnavailable, NotFound
    from astrbot_plugin.tools import ToolDefinition

    from astrbot.core.provider.register import llm_tools
    from tests.unit.test_sdk_bridge_supervisor import wait_for_client

    root = tmp_path / "tools"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import Star, lifecycle, on
from astrbot_plugin.tools import ToolCallContext, ToolDefinition

class TestPlugin(Star):
    @on.tool(name="get_weather", description="Get weather")
    async def weather(self, call: ToolCallContext, city: str) -> str:
        call.event.set_extra("city", city)
        return city

    @lifecycle.startup
    async def startup(self):
        async def server_time(zone: str) -> str:
            return f"noon in {zone}"
        await self.context.tools.register(
            ToolDefinition(name="server_time", description="Server time"), server_time
        )
""",
        capabilities=[{"id": "llm.tool.register"}],
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        event = core_event("weather")
        tool = llm_tools.get_func("get_weather")
        assert tool.handler_module_path == bridge.module_path
        assert await tool.handler(event, city="shanghai") == "shanghai"
        assert to_sdk_event(event).get_extra("city") == "shanghai"

        dynamic = llm_tools.get_func("server_time")
        dynamic.active = False
        client = bridge.runtime.host.client()
        session = bridge.runtime.session
        await session.supervisor.runner.abort()
        await wait_for_client(session, old_client=client)
        with pytest.raises(HostUnavailable):
            await client.capability_handler(
                bridge.runtime.host.grants["llm.tool.register"],
                "register",
                {
                    "definition": ToolDefinition(name="late", description="Late"),
                    "handler_id": "old",
                },
            )
        assert await tool.handler(event, city="beijing") == "beijing"
        replacement = llm_tools.get_func("server_time")
        assert replacement is not dynamic and not replacement.active
        with pytest.raises(NotFound):
            await dynamic.handler(event, zone="UTC")
        replacement.active = True
        assert await replacement.handler(event, zone="UTC") == "noon in UTC"
    finally:
        await bridge.stop()
    assert llm_tools.get_func("server_time") is None
    assert llm_tools.get_func("get_weather") is None


def test_sdk_upgrade_preview_matches_effective_grants(tmp_path):
    from astrbot_plugin.runtime.metadata import parse_metadata, read_metadata

    from astrbot.core.star.sdk_bridge.policy import preview_capabilities, resolve_grants
    from astrbot.core.star.star import StarMetadata

    root = tmp_path / "caller"
    write_sdk_plugin(root, "raise RuntimeError('must not import during preview')")
    plugin = StarMetadata(
        name="plugin_caller", author="AstrBot", root_dir_name="caller"
    )
    old = read_metadata(root)
    old["capabilities"] = {
        "optional": [
            {"id": "message.send"},
            {"id": "plugin.reload", "scope": {"targets": ["acme/old"]}},
        ]
    }
    current = {
        **old,
        "capabilities": {
            "required": [{"id": "message.send"}, {"id": "future.required"}],
            "optional": [
                {"id": "future.optional"},
                {
                    "id": "plugin.reload",
                    "scope": {"targets": ["acme/new", "acme/other"]},
                },
            ],
        },
    }
    policy = {
        plugin.plugin_id: {
            "installation": "caller",
            "plugin.reload": ["acme/old", "acme/new"],
        }
    }
    (tmp_path / "sdk_bridge_grants.json").write_text(
        json.dumps(policy), encoding="utf-8"
    )
    preview = {
        item["id"]: item
        for item in preview_capabilities(plugin, current, tmp_path, old)
    }
    grants = resolve_grants(plugin, parse_metadata(current), None, tmp_path)
    assert (
        {key for key, item in preview.items() if item["granted"]}
        == set(grants)
        == {
            "storage.kv",
            "assets.transfer",
            "session.locale",
            "models.inspect",
            "message.send",
            "plugin.reload",
        }
    )
    assert preview["plugin.reload"]["type"] == "special"
    assert preview["plugin.reload"]["targets"] == ["acme/new"]
    assert grants["plugin.reload"].scope["targets"] == ("acme/new",)
    assert preview["plugin.reload"]["added"]
    assert preview["message.send"]["added"]
    assert not preview["storage.kv"]["added"]
    assert not preview["session.locale"]["added"]
    assert not preview["models.inspect"]["added"]
    assert preview["future.required"]["required"]
    assert not preview["future.optional"]["required"]


@pytest.mark.asyncio
async def test_reload_requires_host_grant_for_caller_and_target(tmp_path):
    from astrbot_plugin.capabilities import CapabilityGrant
    from astrbot_plugin.errors import CapabilityDenied

    root = tmp_path / "caller"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("restart")
    async def restart(self, event: MessageEvent):
        ok, error = await self.context.plugins.reload("acme/search")
        return event.plain_result("ok" if ok else error)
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
                    await bridge.runtime.host.dispatch(
                        CapabilityGrant("plugin.inspect"), "list", {}
                    )
                with pytest.raises(CapabilityDenied):
                    await service.handle("reload", {"plugin_id": "acme/search"})
                continue
            for target in (bridge.plugin_id, "acme/other"):
                with pytest.raises(CapabilityDenied):
                    await service.handle("reload", {"plugin_id": target})
            async with manager._pm_lock:
                with pytest.raises(CapabilityDenied):
                    await service.handle("reload", {"plugin_id": "acme/search"})
            event = core_event("restart")
            await bridge.invoke("restart", event)
            assert event.get_result().chain[0].text == "ok"
        finally:
            await bridge.stop()
    manager.reload.assert_awaited_once_with(authorized_plugin_id="acme/search")


@pytest.mark.asyncio
async def test_service_codec_and_provider_lifetime(tmp_path):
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
    write_sdk_plugin(
        tmp_path / "provider",
        """
from typing import Protocol
from astrbot_plugin import Star, lifecycle, service_contract, UMO

@service_contract("echo")
class Echo(Protocol):
    async def echo(self, value, *, origin): ...

class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        self.context.service.provide((Echo, self))

    async def echo(self, value, *, origin):
        assert isinstance(origin, UMO), type(origin)
        return {"value": value, "origin": origin}
""",
        capabilities=[{"id": "service.provide"}],
    )
    write_sdk_plugin(
        tmp_path / "consumer",
        """
from astrbot_plugin import Star, on, lifecycle, MessageEvent, ServiceRequirement, requires_services, ServiceUnavailableError

@requires_services([ServiceRequirement("remote", "astrbot/plugin_provider", "echo")])
class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        self.context.service.attach(self)
        self.count = 0

    async def on_services_ready(self):
        self.count += 1

    async def on_services_lost(self):
        self.count -= 1

    @on.command("call")
    async def call(self, event: MessageEvent):
        assert self.count == 1 and self.context.astrbot_version, (self.count, self.context.astrbot_version)
        assert await self.context.service.probe("test/native", "echo")
        local = await self.context.service.require("test/native", "echo")
        value = await local.echo(event.message.chain)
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
        return event.plain_result(result["value"].text)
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
            event = core_event("hello")
            await consumer.invoke("call", event)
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
async def test_event_extras_reach_later_handlers_after_success(tmp_path: Path) -> None:
    writer_root = tmp_path / "extra_writer"
    write_sdk_plugin(
        writer_root,
        """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.protocol import MAX_FRAME_BYTES

class TestPlugin(Star):
    @on.command("write")
    async def write(self, event: MessageEvent):
        assert event.get_extra("agent_metadata") == {"trigger": "test"}
        assert event.get_extra("agent_stop_requested") is None
        event.set_extra("style", "short")
        yield event.plain_result(event.get_extra("style"))
        event.set_extra("agent_stop_requested", "plugin value")

    @on.command("fail")
    async def fail(self, event: MessageEvent):
        event.set_extra("style", "discard")
        yield event.plain_result("before failure")
        raise ValueError("failed after yield")

    @on.command("stop")
    async def stop(self, event: MessageEvent):
        event.set_extra("style", "stopped")
        yield event.stop()

    @on.command("oversized")
    async def oversized(self, event: MessageEvent):
        event.set_extra("style", "x" * MAX_FRAME_BYTES)
        return event.stop()
""",
    )
    reader_root = tmp_path / "extra_reader"
    write_sdk_plugin(
        reader_root,
        """
from astrbot_plugin import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("read")
    async def read(self, event: MessageEvent):
        return event.plain_result(event.get_extra("style", "unset"))
""",
    )
    writer = SDKTestPlugin(writer_root, MagicMock())
    reader = SDKTestPlugin(reader_root, MagicMock())
    try:
        await writer.start()
        await reader.start()
        handlers = star_handlers_registry.star_handlers_map
        event = core_event("extras")
        event.set_extra("agent_metadata", {"trigger": "test"})
        event.set_extra("agent_stop_requested", False)

        write = handlers[f"{writer.module_path}_write"].handler
        async for _ in write(event):
            assert event.get_result().chain[0].text == "short"
            assert event.get_extra(SDK_EVENT_EXTRA_KEY) is None
        assert event.get_extra("agent_stop_requested") is False
        assert to_sdk_event(event).get_extra("agent_stop_requested") == "plugin value"

        with pytest.raises(RemotePluginError, match="failed after yield"):
            await writer.invoke("fail", event)
        with pytest.raises(RemotePluginError, match="size limit"):
            await writer.invoke("oversized", event)
        assert not event.is_stopped()
        await reader.invoke("read", event)
        assert event.get_result().chain[0].text == "short"
        await writer.invoke("stop", event)
        assert event.is_stopped()
        assert to_sdk_event(event).get_extra("style") == "stopped"
    finally:
        await reader.stop()
        await writer.stop()


@pytest.mark.asyncio
async def test_storage_shared_with_native_plugin_and_scoped_by_owner(
    tmp_path, mock_context, resource_preferences
):
    """Use the same KV namespace across runtimes without clearing another owner's data."""
    plugin_root = tmp_path / "storage"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_plugin import Star, lifecycle

class TestPlugin(Star):
    @lifecycle.startup
    async def start(self):
        storage = self.context.storage
        assert await storage.has("z") and await storage.get("z", 42) is None
        sizes = []
        async for key, value in storage.iter_items():
            sizes.append((key, len(value)))
            if len(sizes) == 3:
                break
        assert sizes == [(str(i), 3 * 1024 * 1024) for i in range(3)]
        for key, _ in sizes:
            await storage.delete(key)
        await storage.set("a", {"enabled": True})
        assert await storage.keys() == ["a", "z"]
        assert [item async for item in storage.iter_items()] == [
            ("a", {"enabled": True}), ("z", None)
        ]
        await storage.delete("a")
        assert not await storage.has("a") and await storage.count() == 1
        await storage.clear()
        assert await storage.count() == 0
        await storage.set("saved", [1, 2])
""",
    )
    with plugin_scope("astrbot/plugin_storage"):
        native = mock_context.storage
        await native.set("z", None)
        # Each value fits in an SDK frame, but the full set exceeds 8 MiB.
        for i in range(3):
            await native.set(str(i), "x" * (3 * 1024 * 1024))
    with plugin_scope("other/plugin_storage"):
        other = mock_context.storage
        await other.set("z", "preserved")

    bridge = SDKTestPlugin(plugin_root, mock_context)
    try:
        await bridge.start()
        assert [item async for item in native.iter_items()] == [("saved", [1, 2])]
        assert [item async for item in other.iter_items()] == [("z", "preserved")]
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_bridge_end_to_end(tmp_path, resource_preferences):
    plugin_root = tmp_path / "bridge_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_plugin import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("greet")
    async def greet(self, event: MessageEvent, times: int, prefix: str = "hi"):
        assert event.message.id == "m-1"
        assert event.message.timestamp.timestamp() == 1735689600
        assert event.message.type == "private"
        assert event.message.role == "admin"
        assert event.platform.id == event.platform.type == "webchat"
        assert event.message.chain.text == "greet 2"
        assert event.is_wake
        await event.reply("working", quote=True)
        count = await self.context.storage.get("count", 0) + 1
        await self.context.storage.set("count", count)
        for index in range(times):
            yield event.plain_result(f"{prefix} {event.message.sender.name} #{count}.{index}", quote=True)
        await self.context.messages.send(event.umo, "done")
""",
        capabilities=[{"id": "message.send"}],
    )

    context = MagicMock()
    context.send_message = AsyncMock(return_value=True)

    bridge = SDKTestPlugin(plugin_root, context)
    full_name = f"sdk_bridge.{plugin_root.name}_greet"
    try:
        await bridge.start()

        handler = star_handlers_registry.star_handlers_map[full_name]
        event = core_event("greet 2")
        event.message_obj.timestamp = 1735689600
        event.role = "admin"
        event.is_wake = True
        event.is_at_or_wake_command = True
        command_filter = handler.event_filters[0]
        assert command_filter.filter(event, {})
        parsed = event.get_extra("parsed_params")
        assert parsed == {"times": 2, "prefix": "hi"}

        outputs = []
        async for _ in handler.handler(event, **parsed):
            result = event.get_result()
            assert result.chain[0].id == "m-1"
            outputs.append(result.chain[1].text)
            event.clear_result()
        assert outputs == ["hi Moon #1.0", "hi Moon #1.1"]
        event.send.assert_awaited_once()
        quote, text = event.send.await_args.args[0].chain
        assert isinstance(quote, core_comp.Reply) and quote.id == "m-1"
        assert text.text == "working"

        assert (
            await resource_preferences.get_async("plugin", bridge.plugin_id, "count")
            == 1
        )

        context.send_message.assert_awaited_once()
        session, chain = context.send_message.await_args.args
        assert session.platform_id == "webchat"
        assert session.message_type is CoreMessageType.FRIEND_MESSAGE
        assert session.session_id == "user-1"
        assert isinstance(chain, CoreMessageChain)
        assert chain.chain[0].text == "done"
    finally:
        await bridge.stop()

    assert full_name not in star_handlers_registry.star_handlers_map
    assert f"sdk_bridge.{plugin_root.name}" not in star_map
