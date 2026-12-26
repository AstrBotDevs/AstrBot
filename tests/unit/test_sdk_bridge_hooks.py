from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from astrbot_plugin.capabilities import CapabilitySet
from astrbot_plugin.conversations import ImagePart, Message
from astrbot_plugin.errors import CapabilityDenied, InvalidRequest, NotFound

from astrbot.core.agent.message import TextPart
from astrbot.core.astr_agent_runtime.llm_stream import LLMStreamObservers
from astrbot.core.message.components import Image as CoreImage
from astrbot.core.message.components import Plain as CorePlain
from astrbot.core.message.message_event_result import MessageEventResult
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.provider.entities import LLMChunk, ProviderRequest
from astrbot.core.provider.provider import Provider
from astrbot.core.star.sdk_bridge.convert import to_sdk_event
from astrbot.core.star.sdk_bridge.hooks import apply_hook_result
from astrbot.core.star.sdk_bridge.host import PluginHost
from astrbot.core.star.sdk_bridge.services.assets import AssetStore
from astrbot.core.star.sdk_bridge.services.llm_request import LLMRequestService
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import EventType
from astrbot.core.utils.plugin_scope import plugin_scope
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import (
    SDKTestPlugin,
    core_event,
    write_sdk_plugin,
)


@pytest.fixture
def request_service(tmp_path):
    host = PluginHost(
        plugin_id="author/plugin",
        module_path="sdk_bridge.plugin",
        context=MagicMock(),
        grants=CapabilitySet.from_ids("llm.observe", "llm.modify"),
        assets=AssetStore(tmp_path, "author/plugin"),
        client=MagicMock(),
        logger=MagicMock(),
        reload_plugin=MagicMock(),
    )
    return LLMRequestService(host)


@pytest.mark.asyncio
async def test_before_tool_call_ignores_runner_writes_even_with_modify_grant():
    args = {"query": "original"}
    await apply_hook_result(
        "tool_call",
        core_event(),
        (None, args),
        {"writes": [{"field": "args", "op": "set", "value": {"query": "changed"}}]},
        authorize=lambda _: None,
        store=None,
        logger=MagicMock(),
    )
    assert args == {"query": "original"}


@pytest.mark.asyncio
@pytest.mark.parametrize("modify", [True, False])
async def test_hook_changes_require_modify_grant(tmp_path, modify):
    root = tmp_path / "hook_e2e"
    grants = [{"id": "llm.observe"}, {"id": "message.observe"}]
    if modify:
        grants.extend([{"id": "llm.modify"}, {"id": "message.modify"}])
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, hooks
from astrbot_plugin.errors import CapabilityDenied
from astrbot_plugin.hooks import LLMRequest, MessageResult
from astrbot_plugin.message_components import Plain

class TestPlugin(Star):
    @hooks.llm_request()
    async def catify(self, event: MessageEvent | None, request: LLMRequest) -> None:
        assert request.input.content == "hi"
        assert await request.get_system_prompt() == "Base."
        try:
            request.set_prompt("Answer like a cat.")
        except CapabilityDenied:
            assert not self.context.capabilities.has("llm.modify")
        event.set_extra("hook_provider_id", request.provider_id)

    @hooks.before_message_send()
    async def sign(self, event: MessageEvent | None, result: MessageResult) -> None:
        result.chain.append(Plain(" [signed]"))
""",
        capabilities=grants,
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        event = core_event("hi")
        req = ProviderRequest(prompt="hi", system_prompt="Base.")
        req.provider_id = "image-provider"
        await call_event_hook(event, EventType.OnLLMRequestEvent, req)
        assert to_sdk_event(event).get_extra("hook_provider_id") == "image-provider"
        assert req.system_prompt == "Base."
        assert req.prompt == ("Answer like a cat." if modify else "hi")
        event.set_result(MessageEventResult(chain=[CorePlain("hello")]))
        await call_event_hook(event, EventType.OnDecoratingResultEvent)
        text = "".join(c.text for c in event.get_result().chain)
        assert text == ("hello [signed]" if modify else "hello")
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_sdk_system_section_edits_preserve_other_owners_and_legacy_text(tmp_path):
    root = tmp_path / "style"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import Star, hooks

class TestPlugin(Star):
    @hooks.llm_request(priority=10)
    async def declare(self, event, request):
        request.set_system_section("style", "initial")
        request.set_system_section("more", "ending")

    @hooks.llm_request()
    async def update(self, event, request):
        request.set_system_section("style", "replacement")
        event.set_extra("updated", await request.get_system_prompt())
        request.remove_system_section("more")
        event.set_extra("removed", await request.get_system_prompt())
""",
        capabilities=[{"id": "llm.observe"}, {"id": "llm.modify"}],
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        req = ProviderRequest(system_prompt="base")
        with plugin_scope("other/plugin"):
            req.set_system_section("style", "other")
        req.system_prompt += " legacy"
        event = core_event("hi")
        await call_event_hook(event, EventType.OnLLMRequestEvent, req)
        assert req.system_prompt == "base\n\nother legacy\n\nreplacement"
        assert (
            to_sdk_event(event).get_extra("updated") == req.system_prompt + "\n\nending"
        )
        assert to_sdk_event(event).get_extra("removed") == req.system_prompt
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_system_section_authorization_and_atomic_mixed_edits(request_service):
    service = request_service
    request = ProviderRequest(prompt="hi", system_prompt="base")
    section = {"op": "set_system_section", "name": "style", "value": "new"}
    user = {"op": "set_prompt", "value": "changed"}
    service.host.grants = CapabilitySet.from_ids("llm.observe")
    with service.scope(core_event("hi"), request) as payload:
        assert await service.handle("get_system_prompt", payload) == "base"
        with pytest.raises(CapabilityDenied, match="llm.modify"):
            await service.handle("get_system_prompt", {**payload, "sections": True})
    with pytest.raises(CapabilityDenied, match="llm.modify"):
        await service.apply(request, [section])
    assert request.system_prompt == "base"
    assert request.system_sections == ()
    service.host.grants = CapabilitySet.from_ids("llm.observe", "llm.modify")
    for invalid in (
        {"owner": "other"},
        {"strategy": "replace"},
        {"order": 1},
        {"name": "core.persona"},
        {"value": "x" * 65537},
    ):
        with pytest.raises(InvalidRequest):
            await service.apply(request, [user, section, {**section, **invalid}])
        assert (request.prompt, request.system_prompt) == ("hi", "base")
    with plugin_scope("other/plugin"):
        await service.apply(request, [user, section])
    assert (request.prompt, request.system_prompt) == ("changed", "base\n\nnew")
    assert request.system_sections[0].owner == "author/plugin"


@pytest.mark.asyncio
async def test_llm_chunk_hook_shares_one_read_only_event_snapshot(
    tmp_path, resource_preferences
):
    root = tmp_path / "chunk_observer"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import Star, hooks
from astrbot_plugin.llm import ChatChunk

class TestPlugin(Star):
    async def record(self, key, event, chunk):
        seen = event.get_extra("seen", [])
        seen.append([chunk.delta, chunk.reasoning_delta])
        event.set_extra("seen", seen)
        if chunk.delta.endswith("!"):
            await self.context.storage.set(key, seen)

    @hooks.llm_chunk(batching="light")
    async def light(self, event, chunk: ChatChunk):
        await self.record("light", event, chunk)

    @hooks.llm_chunk()
    async def default(self, event, chunk: ChatChunk):
        await self.record("default", event, chunk)

    @hooks.llm_chunk(batching="heavy")
    async def heavy(self, event, chunk: ChatChunk):
        await self.record("heavy", event, chunk)
""",
        capabilities=[{"id": "llm.observe"}],
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        event = core_event()
        observers = LLMStreamObservers(event)
        await observers.publish("plan", reasoning=True)
        for text in "0123456789!":
            await observers.publish(text)
        await asyncio.wait_for(observers.finish(), 5)
        for key, parts in {
            "light": ["0", "123", "456", "789", "!"],
            "default": ["0", "123456789", "!"],
            "heavy": ["0", "123456789!"],
        }.items():
            seen = await resource_preferences.get_async("plugin", bridge.plugin_id, key)
            assert seen == [["", "plan"], *[[part, None] for part in parts]]
        assert to_sdk_event(event).get_extra("seen") is None
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_model_stream_handle_is_single_use_and_revokes_pending_read(
    request_service,
):
    service = request_service
    waiting = asyncio.Event()

    async def chunks():
        waiting.set()
        await asyncio.Event().wait()
        yield LLMChunk("late")

    async def read():
        stream = await service.handle("stream_chunks", payload)
        await anext(stream)

    async with service.stream_scope(chunks()) as payload:
        reader = asyncio.create_task(read())
        await asyncio.wait_for(waiting.wait(), 2)
        with pytest.raises(NotFound):
            await service.handle("stream_chunks", payload)
    assert reader.cancelled()


@pytest.mark.asyncio
async def test_request_hook_streams_only_requested_history_and_media(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    root = tmp_path / "request_hook"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import Star, hooks
from astrbot_plugin.assets import AssetRef
from astrbot_plugin.conversations import Message, TextPart, ImagePart, AudioPart

class TestPlugin(Star):
    @hooks.llm_request()
    async def inspect_request(self, event, request):
        text, extra, image, audio = request.input.content
        assert (text.text, extra.text) == ("hi", "hint")
        assert isinstance(image, ImagePart) and isinstance(audio, AudioPart)
        assert isinstance(image.source, AssetRef) and isinstance(audio.source, AssetRef)
        assert event.message.chain[0].source == image.source
        assert request.context_count == 3
        large, previous = await request.get_contexts(limit=2)
        assert large.content == "大" * 3_000_000
        old_image, old_audio = previous.content
        assert old_image.source == image.source and isinstance(old_audio.source, AssetRef)
        path = await self.context.assets.download(old_audio.source)
        try:
            assert path.read_bytes() == b"voice"
        finally:
            path.unlink()
        request.set_provider("new")
        assert request.model is None
        request.set_model("new-model")
        request.set_prompt("updated")
        request.append_user_content("another hint")
        request.append_context(Message("assistant", "pending"))
        assert (await request.get_contexts(limit=1))[0].content == "pending"
        assert request.input.content[2] == TextPart("another hint")
""",
        capabilities=[
            {"id": cap} for cap in ("llm.observe", "llm.modify", "assets.transfer")
        ],
    )
    context = MagicMock()
    provider = MagicMock(spec=Provider)
    provider.provider_config = {"id": "new", "modalities": ["image", "audio"]}
    context.get_provider_by_id.return_value = provider
    bridge = SDKTestPlugin(root, context)
    # Each field alone exceeds the frame budget. Neither should be read eagerly.
    image = "base64://" + "A" * 9_000_000
    event = core_event("hi", CoreImage(file=image))
    request = ProviderRequest(
        prompt="hi",
        model="old",
        image_urls=[image],
        audio_urls=["https://example.invalid/clip"],
        extra_user_content_parts=[TextPart(text="hint")],
        contexts=[
            {"role": "user", "content": object()},
            {"role": "assistant", "content": "大" * 3_000_000},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image}},
                    {
                        "type": "audio_url",
                        "audio_url": {"url": "data:audio/wav;base64,dm9pY2U="},
                    },
                ],
            },
        ],
    )
    request.provider_id = "old"
    try:
        await bridge.start()
        await call_event_hook(event, EventType.OnLLMRequestEvent, request)
        assert request.provider_id == request._provider_id_override == "new"
        assert (request.prompt, request.model) == ("updated", "new-model")
        assert [part.text for part in request.extra_user_content_parts] == [
            "hint",
            "another hint",
        ]
        assert request.contexts[-1] == {"role": "assistant", "content": "pending"}
        assert not list((tmp_path / "assets").rglob("*.bin"))
    finally:
        event.cleanup_temporary_local_files()
        await bridge.stop()
    assert not list((tmp_path / "assets").rglob("*.bin"))


@pytest.mark.asyncio
async def test_request_handle_expires_and_forged_edits_are_atomic(request_service):
    service = request_service
    request = ProviderRequest(
        prompt="hi",
        system_prompt="system",
        contexts=[{"role": "user", "content": "old"}],
    )
    with service.scope(core_event(), request) as payload:
        assert "contexts" not in payload and "system_prompt" not in payload
        stream = await service.handle(
            "get_contexts", {**payload, "start": 0, "limit": 1}
        )
    with pytest.raises(NotFound):
        await service.handle("get_system_prompt", payload)
    with pytest.raises(NotFound):
        await anext(stream)
    for edit in (
        {"op": "clear", "field": "contexts"},
        {"op": "set", "field": "system_prompt", "value": "changed"},
        {"op": "append_context", "value": Message("system", "forged")},
        {"op": "append_user_content", "value": ImagePart("/etc/secret")},
        {"op": "set_provider", "provider_id": "unknown"},
    ):
        with pytest.raises(InvalidRequest):
            await service.apply(
                request, [{"op": "set_prompt", "value": "changed"}, edit]
            )
        assert (request.prompt, request.system_prompt) == ("hi", "system")
        assert request.contexts == [{"role": "user", "content": "old"}]


@pytest.mark.asyncio
async def test_request_media_notices_and_reusing_an_input_asset(request_service):
    service = request_service
    image = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aL7sAAAAASUVORK5CYII="
    event = core_event("hi\n[image] /private/input.png")
    request = ProviderRequest(
        prompt=event.message_str,
        image_urls=[image],
        extra_user_content_parts=[
            TextPart(text="[Image 1: original path /private/input.png]")
        ],
    )
    try:
        with service.scope(event, request) as payload:
            text, notice, part = payload["input"].content
            assert text.text == "hi\n[image]"
            assert notice.text == "[Image 1]"
            assert isinstance(part, ImagePart)
        with AssetStore.call_scope(event):
            await service.apply(
                request, [{"op": "append_context", "value": Message("user", (part,))}]
            )
    finally:
        event.cleanup_temporary_local_files()
    assert (
        request.contexts[0]["content"][0]["image_url"]["url"]
        == f"data:image/png;base64,{image}"
    )


@pytest.mark.asyncio
async def test_lifecycle_and_error_hooks(tmp_path, resource_preferences):
    plugin_root = tmp_path / "lifecycle_hook_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_plugin import MessageEvent, Star, hooks
from astrbot_plugin.context import PluginInfo
from astrbot_plugin.hooks import PluginError

class TestPlugin(Star):
    @hooks.plugin_error()
    async def on_error(self, event: MessageEvent | None, error: PluginError) -> None:
        await self.context.storage.set("error_plugin", error.plugin_name)

    @hooks.plugin_loaded()
    async def on_loaded(self, info: PluginInfo) -> None:
        assert self.context.plugin.runtime_kind.name == "SDK"
        await self.context.storage.set("loaded_kind", info.runtime_kind.name)

    @hooks.plugin_unloaded()
    async def on_unloaded(self, info: PluginInfo) -> None:
        await self.context.storage.set("unloaded_kind", info.runtime_kind.name)
""",
        capabilities=[{"id": "plugin.inspect"}, {"id": "llm.observe"}],
    )
    bridge = SDKTestPlugin(plugin_root, MagicMock())
    kv = resource_preferences
    try:
        await bridge.start()
        assert await kv.get_async("plugin", bridge.plugin_id, "loaded_kind") == "SDK"
        await call_event_hook(
            core_event("hi"),
            EventType.OnPluginErrorEvent,
            "some_plugin",
            "some_handler",
            ValueError("boom"),
            "traceback...",
        )
        assert (
            await kv.get_async("plugin", bridge.plugin_id, "error_plugin")
            == "some_plugin"
        )
        # Keep the observer alive while reporting unloads from both runtimes.
        for metadata, expected in (
            (StarMetadata(name="local", author="test"), "IN_PROCESS"),
            (bridge.runtime.metadata, "SDK"),
        ):
            await bridge.manager._notify_lifecycle(
                EventType.OnPluginUnloadedEvent, metadata
            )
            assert (
                await kv.get_async("plugin", bridge.plugin_id, "unloaded_kind")
                == expected
            )
    finally:
        await bridge.stop()
