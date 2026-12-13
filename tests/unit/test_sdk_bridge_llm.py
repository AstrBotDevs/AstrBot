from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from astrbot_sdk.errors import NotFound
from astrbot_sdk.llm import ProviderKind

from astrbot.core.agent.tool import FunctionTool
from astrbot.core.provider.entities import LLMResponse, ProviderMeta, ProviderType
from astrbot.core.star.sdk_bridge import SDKPluginBridge
from astrbot.core.star.sdk_bridge.services.llm import LLMGenerateService
from astrbot.core.star.star_handler import star_handlers_registry
from tests.unit.test_sdk_bridge import FakeCoreEvent, FakeKVStore


def make_provider(provider_id="p1", model="gpt-x", chunks=()):
    meta = ProviderMeta(
        id=provider_id,
        model=model,
        type="openai",
        provider_type=ProviderType.CHAT_COMPLETION,
    )
    provider = MagicMock()
    provider.meta.return_value = meta
    provider.text_chat = AsyncMock(
        return_value=LLMResponse(role="assistant", completion_text="one-shot"),
    )

    async def stream(**kwargs):
        for piece in chunks:
            yield LLMResponse(role="assistant", completion_text=piece)

    provider.text_chat_stream = stream
    return provider


def make_context(provider=None, chunks=()):
    provider = provider or make_provider(chunks=chunks)
    context = MagicMock()
    context.provider_manager.provider_insts = [provider]
    context.provider_manager.get_provider_by_id = AsyncMock(return_value=provider)
    context.provider_manager.get_using_provider_async = AsyncMock(
        return_value=provider,
    )
    context._test_provider = provider
    return context


@pytest.mark.asyncio
async def test_llm_service_provider_queries() -> None:
    context = make_context()
    service = LLMGenerateService(context)

    result = await service.handle("current_provider", {})
    assert result["provider"].id == "p1"
    assert result["provider"].kind is ProviderKind.CHAT
    assert result["provider"].model == "gpt-x"

    result = await service.handle("list_providers", {"kind": "chat"})
    assert [p.id for p in result["providers"]] == ["p1"]

    missing_context = make_context()
    missing_context.provider_manager.get_provider_by_id = AsyncMock(
        return_value=None,
    )
    with pytest.raises(NotFound):
        await LLMGenerateService(missing_context).handle(
            "current_provider",
            {"provider_id": "missing"},
        )


@pytest.mark.asyncio
async def test_llm_service_generate_and_stream(monkeypatch) -> None:
    context = make_context(chunks=("hel", "lo"))
    service = LLMGenerateService(context)

    result = await service.handle(
        "generate",
        {"prompt": "hi", "system_prompt": "be brief"},
    )
    assert result["response"].content == "one-shot"
    kwargs = context._test_provider.text_chat.await_args.kwargs
    assert kwargs["prompt"] == "hi"
    assert kwargs["system_prompt"] == "be brief"

    foreign_tool = FunctionTool(
        name="foreign",
        description="A tool owned by another plugin",
        parameters={"type": "object", "properties": {}},
        handler_module_path="other.plugin",
    )
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.llm.llm_tools",
        SimpleNamespace(get_func=lambda name: foreign_tool),
    )
    plugin_service = LLMGenerateService(context, module_path="sdk_bridge.plugin")
    with pytest.raises(NotFound, match="active plugin tool not found"):
        await plugin_service.handle("generate", {"tools": ["foreign"]})
    context._test_provider.text_chat.assert_awaited_once()

    stream = await service.handle("generate_stream", {"prompt": "hi"})
    deltas = [chunk.delta async for chunk in stream]
    assert deltas == ["hel", "lo"]


def write_llm_plugin(plugin_root: Path) -> None:
    plugin_root.mkdir()
    (plugin_root / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 2,
                "name": f"plugin_{plugin_root.name}",
                "desc": "llm bridge test plugin",
                "author": "AstrBot",
                "version": "1.0.0",
                "runtime": {
                    "api": "sdk",
                    "entrypoint": "main:TestPlugin",
                    "sdk_version": ">=0.1,<0.2",
                },
                "capabilities": {
                    "required": [{"id": "llm.generate"}, {"id": "llm.tool.register"}],
                },
            },
        ),
        "utf-8",
    )
    (plugin_root / "main.py").write_text(
        """
from astrbot_sdk import MessageEvent, Plugin, on

class TestPlugin(Plugin):
    @on.tool("sdk_test_weather", description="Get the weather for a city")
    async def weather(self, city: str):
        raise AssertionError("generate executed the tool")

    @on.command("ask")
    async def ask(self, event: MessageEvent, question: str):
        response = await self.ctx.llm.generate(question)
        yield event.reply(f"once:{response.content}")

    @on.command("ask_tool")
    async def ask_tool(self, event: MessageEvent, question: str):
        response = await self.ctx.llm.generate(
            question, tools=("sdk_test_weather",),
        )
        assert response.content == ""
        [call] = response.tool_calls
        assert call.extra_content == {"google": {"thought_signature": "c2ln"}}
        yield event.reply(f"{call.id}:{call.name}:{call.arguments['city']}")

    @on.command("flow")
    async def flow(self, event: MessageEvent, question: str):
        chunks = []
        async for chunk in self.ctx.llm.stream(question):
            chunks.append(chunk.delta)
        yield event.reply(f"streamed:{chr(124).join(chunks)}")
""",
        "utf-8",
    )


@pytest.mark.asyncio
async def test_bridge_llm_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_root = tmp_path / "llm_bridge_e2e"
    write_llm_plugin(plugin_root)
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.storage.sp",
        FakeKVStore(),
    )
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.bridge._asset_root",
        lambda: tmp_path / "assets",
    )

    context = make_context(chunks=("hel", "lo", "!"))

    async def text_chat(**kwargs):
        tools = kwargs.get("func_tool")
        if tools is None:
            return LLMResponse(role="assistant", completion_text="one-shot")
        assert [tool.name for tool in tools.tools] == ["sdk_test_weather"]
        return LLMResponse(
            role="tool",
            tools_call_ids=["call-1"],
            tools_call_name=["sdk_test_weather"],
            tools_call_args=[{"city": "Shanghai"}],
            tools_call_extra_content={"call-1": {"google": {"thought_signature": "c2ln"}}},
        )

    context._test_provider.text_chat.side_effect = text_chat
    bridge = SDKPluginBridge(plugin_root, context)
    try:
        await bridge.start()
        handlers = star_handlers_registry.star_handlers_map

        for command, expected in [
            ("ask hello", "once:one-shot"),
            ("ask_tool Shanghai", "call-1:sdk_test_weather:Shanghai"),
            ("flow hello", "streamed:hel|lo|!"),
        ]:
            name = command.split()[0]
            handler = handlers[f"sdk_bridge.{plugin_root.name}_{name}"]
            event = FakeCoreEvent(command)
            assert handler.event_filters[0].filter(event, {})
            params = event.get_extra("parsed_params") or {}
            replies = []
            async for _ in handler.handler(event, **params):
                if event.get_result():
                    replies.append(event.get_result().chain[0].text)
                event.clear_result()
            assert replies == [expected], (command, replies)
    finally:
        await bridge.stop()
