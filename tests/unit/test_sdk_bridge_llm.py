import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.tools import ToolDefinition, ToolParam

from astrbot.core.agent.tool import FunctionTool
from astrbot.core.message.components import Image
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.provider.entities import LLMResponse, ProviderMeta, ProviderType
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.sdk_bridge.convert import to_sdk_event
from astrbot.core.star.sdk_bridge.services.llm import LLMGenerateService
from astrbot.core.star.sdk_bridge.services.tools import ToolRegisterService
from astrbot.core.utils.llm_metadata import LLM_METADATAS
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.fixture
def plugin_tools():
    return ToolRegisterService("sdk_bridge.plugin", lambda _: None)


@pytest.mark.asyncio
async def test_llm_and_agent_tools_are_scoped_to_the_plugin(
    monkeypatch, mock_context, mock_provider, plugin_tools
):
    foreign_tool = FunctionTool(
        name="foreign",
        description="A tool owned by another plugin",
        parameters={"type": "object", "properties": {}},
        handler_module_path="other.plugin",
    )
    monkeypatch.setattr(llm_tools, "func_list", [foreign_tool])
    payload = {"umo": to_sdk_event(core_event()).umo, "tools": ["foreign"]}
    with pytest.raises(NotFound, match="active plugin tool not found"):
        await LLMGenerateService(mock_context, plugin_tools).handle("generate", payload)
    with pytest.raises(NotFound, match="active plugin tool not found"):
        plugin_tools.resolve_agent_tools(payload["tools"])
    mock_provider.text_chat.assert_not_awaited()

    # A private callback can have the same name without sharing the global callable.
    plugin_tools.register("public", [], "Public", lambda: None)
    private = {
        "definition": ToolDefinition(
            "foreign", "Forecast", (ToolParam("city", "string"),)
        ),
        "handler_id": "agent:weather",
    }
    tools = plugin_tools.resolve_agent_tools([private, "public"])
    assert tools.names() == ["foreign", "public"]
    assert tools.get_tool("public") is llm_tools.get_func("public")
    weather = tools.get_tool("foreign")
    assert weather is not foreign_tool
    assert weather.parameters["properties"]["city"]["type"] == "string"
    assert llm_tools.func_list == [foreign_tool, tools.get_tool("public")]
    named = tools.get_tool("public")
    named.active = False
    with pytest.raises(NotFound):
        await named.handler(None)
    named.active = True
    llm_tools.func_list.remove(named)
    with pytest.raises(NotFound):
        await named.handler(None)
    with pytest.raises(InvalidRequest, match="duplicate"):
        plugin_tools.resolve_agent_tools([private, private])
    with pytest.raises(InvalidRequest, match="handler_id"):
        plugin_tools.resolve_agent_tools([{**private, "handler_id": "dynamic:other"}])


@pytest.mark.asyncio
async def test_closing_bridge_stream_releases_provider(
    mock_context, mock_provider, plugin_tools
):
    closed = False

    async def provider_stream():
        nonlocal closed
        try:
            yield LLMResponse(role="assistant", completion_text="first")
        finally:
            closed = True

    # Retain the iterator so garbage collection cannot mask a missing aclose().
    mock_provider.text_chat_stream.return_value = provider_stream()
    stream = await LLMGenerateService(mock_context, plugin_tools).handle(
        "generate_stream", {}
    )
    assert (await anext(stream)).delta == "first"
    await stream.aclose()
    assert closed


@pytest.mark.asyncio
async def test_stream_coalesces_live_channels_and_skips_final_replay(
    mock_context, mock_provider, plugin_tools
):
    """A paused provider must not hold a buffered tail or see the first ACK early."""
    resumed = asyncio.Event()
    finish = asyncio.Event()

    async def provider_stream():
        for part in "1234567":
            yield LLMResponse(role="assistant", reasoning_content=part, is_chunk=True)
            resumed.set()
        for part in "abcde":
            yield LLMResponse(role="assistant", completion_text=part, is_chunk=True)
        await finish.wait()
        yield LLMResponse(
            role="assistant", reasoning_content="1234567", completion_text="abcde"
        )

    mock_provider.text_chat_stream.return_value = provider_stream()
    stream = await LLMGenerateService(mock_context, plugin_tools).handle(
        "generate_stream", {"batching": "light"}
    )
    try:
        async with asyncio.timeout(2):
            assert (await anext(stream)).reasoning_delta == "1"
            assert not resumed.is_set()
            assert [(await anext(stream)).reasoning_delta for _ in range(2)] == [
                "23456",
                "7",
            ]
            assert [(await anext(stream)).delta for _ in range(3)] == ["a", "bcd", "e"]
            finish.set()
            assert await anext(stream, None) is None
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_bridge_llm_end_to_end(
    tmp_path, mock_context, mock_provider, monkeypatch
):
    mock_provider.meta.return_value = ProviderMeta(
        id="test-provider",
        model="fake",
        type="fake",
        provider_type=ProviderType.CHAT_COMPLETION,
    )
    mock_provider.provider_config.update(
        modalities=["image", "tool_use"], max_context_tokens=4096
    )
    monkeypatch.setitem(
        LLM_METADATAS, "fake", {"limit": {"context": 8192, "output": 1024}}
    )
    mock_context.provider_manager.embedding_provider_insts = [
        SimpleNamespace(
            meta=lambda: ProviderMeta(
                "embed", "vector", "fake", ProviderType.EMBEDDING
            ),
            get_dim=lambda: 768,
        )
    ]
    mock_provider.text_chat.return_value = LLMResponse(
        role="tool",
        tools_call_ids=["call-1"],
        tools_call_name=["sdk_test_weather"],
        tools_call_args=[{"city": "Shanghai"}],
        tools_call_extra_content={"call-1": {"google": {"thought_signature": "c2ln"}}},
    )

    async def stream(**kwargs):
        url = kwargs["contexts"][0]["content"][0]["image_url"]["url"]
        assert Path(url).read_bytes() == b"frame"
        for piece in ("hel", "lo"):
            yield LLMResponse(role="assistant", completion_text=piece)

    mock_provider.text_chat_stream = stream
    root = tmp_path / "llm_bridge_e2e"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.conversations import ImagePart, Message
from astrbot_plugin.llm import ProviderKind

class TestPlugin(Star):
    @on.tool("sdk_test_weather", description="Get the weather for a city")
    async def weather(self, city: str):
        raise AssertionError("generate executed the tool")

    @on.command("ask")
    async def ask(self, event: MessageEvent):
        chat = await self.context.llm.current_provider(ProviderKind.CHAT)
        assert chat.modalities == ("image", "tool_use")
        assert (chat.max_context_tokens, chat.max_output_tokens) == (4096, 1024)
        assert chat.dimension is None
        [embed] = await self.context.llm.list_providers(ProviderKind.EMBEDDING)
        assert embed.dimension == 768 and embed.modalities == ()
        response = await self.context.llm.generate("weather?", tools=("sdk_test_weather",))
        [call] = response.tool_calls
        assert call.extra_content == {"google": {"thought_signature": "c2ln"}}
        image = Message("user", (ImagePart(event.message.chain[0].source),))
        chunks = [chunk.delta async for chunk in self.context.llm.stream("hello", messages=(image,))]
        yield event.plain_result(f"{call.id}:{call.name}:{call.arguments['city']}:{'|'.join(chunks)}")
""",
        capabilities=[{"id": "llm.generate"}, {"id": "llm.tool.register"}],
    )
    bridge = SDKTestPlugin(root, mock_context)
    try:
        await bridge.start()
        event = core_event("ask", Image.fromBytes(b"frame"))
        with event_context(event):
            await bridge.invoke("ask", event)
        assert (
            event.get_result().chain[0].text
            == "call-1:sdk_test_weather:Shanghai:hel|lo"
        )
        assert mock_provider.text_chat.await_args.kwargs["func_tool"].names() == [
            "sdk_test_weather"
        ]
    finally:
        await bridge.stop()
