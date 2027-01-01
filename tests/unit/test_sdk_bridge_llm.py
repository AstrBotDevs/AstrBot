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
    service = LLMGenerateService(mock_context, plugin_tools)
    for name in ("foreign", "public"):
        payload = {"umo": to_sdk_event(core_event()).umo, "tools": [name]}
        with pytest.raises(NotFound, match="active plugin tool not found"):
            await service.handle("generate", payload)
        with pytest.raises(NotFound, match="active plugin tool not found"):
            await service.handle("generate_stream", payload)
        with pytest.raises(NotFound, match="active plugin tool not found"):
            plugin_tools.resolve_agent_tools(payload["tools"])
    mock_provider.text_chat.assert_not_awaited()
    mock_provider.text_chat_stream.assert_not_called()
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
async def test_chat_omits_incomplete_tool_arguments(
    monkeypatch, mock_context, mock_provider, plugin_tools
):
    """A parse error can leave an empty argument object that looks executable."""
    monkeypatch.setattr(llm_tools, "func_list", [])
    plugin_tools.register("weather", [], "Forecast", lambda: None)
    service = LLMGenerateService(mock_context, plugin_tools)
    payload = {"tools": ["weather"]}
    response = LLMResponse(
        role="tool",
        tools_call_ids=["a", "b", "c"],
        tools_call_name=["weather"] * 3,
        tools_call_args=[{}, {}, {}],
        tools_call_errors={"b": "invalid JSON"},
    )
    mock_provider.text_chat.return_value = response
    result = await service.handle("generate", payload)
    assert [call.id for call in result["response"].tool_calls] == ["a", "c"]

    async def provider_stream(**kwargs):
        yield response

    mock_provider.text_chat_stream = provider_stream
    stream = await service.handle("generate_stream", payload)
    assert [chunk.tool_calls async for chunk in stream] == [
        result["response"].tool_calls
    ]

    response.finish_reason = "length"
    stream = await service.handle("generate_stream", payload)
    assert [chunk async for chunk in stream] == []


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
    call = {
        "tools_call_ids": ["call-1"],
        "tools_call_name": ["sdk_test_weather"],
        "tools_call_args": [{"city": "Shanghai"}],
        "tools_call_extra_content": {
            "call-1": {"google": {"thought_signature": "c2ln"}}
        },
    }
    mock_provider.text_chat.return_value = LLMResponse(role="tool", **call)

    async def stream(**kwargs):
        assert kwargs["func_tool"].names() == ["sdk_test_weather"]
        if len(kwargs["contexts"]) == 1:
            yield LLMResponse(role="tool", **call)
            return
        url = kwargs["contexts"][0]["content"][0]["image_url"]["url"]
        assert Path(url).read_bytes() == b"frame"
        yield LLMResponse(role="assistant", is_chunk=True, completion_text="hel")
        yield LLMResponse(
            role="assistant",
            is_chunk=True,
            completion_text="lo",
            tools_call_name=["sdk_test_weather"],
        )
        yield LLMResponse(role="tool", completion_text="hello", **call)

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
        raise AssertionError("chat executed the tool")

    @on.command("ask")
    async def ask(self, event: MessageEvent):
        chat = await self.context.models.current_provider(ProviderKind.CHAT)
        assert chat.modalities == ("image", "tool_use")
        assert (chat.max_context_tokens, chat.max_output_tokens) == (4096, 1024)
        assert chat.dimension is None
        [embed] = await self.context.models.list_providers(ProviderKind.EMBEDDING)
        assert embed.dimension == 768 and embed.modalities == ()
        tools = ("sdk_test_weather",)
        response = await self.context.models.chat("weather?", tools=tools)
        [call] = response.tool_calls
        assert call.extra_content == {"google": {"thought_signature": "c2ln"}}
        image = Message("user", (ImagePart(event.message.chain[0].source),))
        stream = await self.context.models.chat(
            "hello", messages=(image,), tools=tools, streaming=True,
        )
        *chunks, final = [chunk async for chunk in stream]
        assert not any(chunk.tool_calls for chunk in chunks)
        assert final.tool_calls == response.tool_calls and not final.delta
        only = await self.context.models.chat("weather?", tools=tools, streaming=True)
        assert [chunk async for chunk in only] == [final]
        text = "|".join(chunk.delta for chunk in chunks)
        yield event.plain_result(f"{call.id}:{call.name}:{call.arguments['city']}:{text}")
""",
        capabilities=[{"id": "models.chat"}, {"id": "llm.tool.register"}],
    )
    bridge = SDKTestPlugin(root, mock_context)
    try:
        await bridge.start()
        host = bridge.runtime.host
        for operation in ("generate", "generate_stream"):
            with pytest.raises(NotFound, match="model inspection"):
                await host.dispatch(host.grants["models.inspect"], operation, {})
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
