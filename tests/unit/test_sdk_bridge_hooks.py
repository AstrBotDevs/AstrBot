from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from astrbot.core.message.components import Plain as CorePlain
from astrbot.core.message.message_event_result import MessageEventResult
from astrbot.core.pipeline.context_utils import call_event_hook
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.sdk_bridge.convert import to_sdk_event
from astrbot.core.star.star import StarMetadata
from astrbot.core.star.star_handler import EventType
from tests.test_plugin_manager import resource_preferences as resource_preferences
from tests.unit.sdk_runtime import (
    SDKTestPlugin,
    core_event,
    write_sdk_plugin,
)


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
from astrbot_sdk import MessageEvent, Star, hooks
from astrbot_sdk.hooks import LLMRequest, MessageResult
from astrbot_sdk.message_components import Plain

class TestPlugin(Star):
    @hooks.llm_request()
    async def catify(self, event: MessageEvent | None, request: LLMRequest) -> None:
        if event is not None:
            event.set_extra("hook_provider_id", request.provider_id)
        request.system_prompt += " Answer like a cat."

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
        assert req.system_prompt == ("Base. Answer like a cat." if modify else "Base.")
        event.set_result(MessageEventResult(chain=[CorePlain("hello")]))
        await call_event_hook(event, EventType.OnDecoratingResultEvent)
        text = "".join(c.text for c in event.get_result().chain)
        assert text == ("hello [signed]" if modify else "hello")
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_lifecycle_and_error_hooks(tmp_path, monkeypatch, resource_preferences):
    plugin_root = tmp_path / "lifecycle_hook_e2e"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_sdk import MessageEvent, Star, hooks
from astrbot_sdk.context import PluginInfo
from astrbot_sdk.hooks import PluginError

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
    monkeypatch.setattr("astrbot.core.star.sdk_bridge.services.storage.sp", kv)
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
