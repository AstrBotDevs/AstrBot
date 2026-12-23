import asyncio
import base64
import json
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace

import aiohttp
import pytest
from anthropic import BadRequestError
from anthropic import _base_client as anthropic_base_client
from anthropic.types import Message, MessageDeltaUsage, TextBlock, ThinkingBlock, Usage
from PIL import Image

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.entities import LLMResponse, TokenUsage
from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic

# The SDK bundles its own httpx (``httpx`` before 1.0.0, ``httpx2`` after).
sdk_httpx = getattr(
    anthropic_base_client, "httpx", getattr(anthropic_base_client, "httpx2", None)
)


def _provider() -> ProviderAnthropic:
    return ProviderAnthropic.__new__(ProviderAnthropic)


@pytest.mark.parametrize("keys", [None, [], [""], [" \t\n"]])
def test_anthropic_rejects_missing_key_before_creating_client(monkeypatch, keys):
    def unexpected_client(**kwargs):
        pytest.fail("The SDK client must not be created without an API key")

    monkeypatch.setattr(
        "astrbot.core.provider.sources.anthropic_source.AsyncAnthropic",
        unexpected_client,
    )
    config = {} if keys is None else {"key": keys}
    with pytest.raises(ValueError, match="Anthropic API Key is required"):
        ProviderAnthropic(config, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_follow_up_preserves_history_images(monkeypatch, tmp_path, streaming):
    image = Image.new("RGB", (2, 2))
    png, bmp = BytesIO(), BytesIO()
    image.save(png, format="PNG")
    image.save(bmp, format="BMP")
    png_bytes = png.getvalue()
    encoded = base64.b64encode(png_bytes).decode()
    local = tmp_path / "image.png"
    local.write_bytes(png_bytes)
    image_url = "https://example.com/image.png"
    failures = {
        "https://example.com/image.bmp": (200, bmp.getvalue()),
        "https://example.com/large.png": (200, png_bytes + b"x"),
        "https://example.com/moved.png": (302, b""),
    }
    replies = {image_url: (200, png_bytes), **failures}

    @asynccontextmanager
    async def get(session, url, *, allow_redirects):
        assert not allow_redirects and not session.trust_env
        status, data = replies[str(url)]

        async def chunks(size):
            yield data

        yield SimpleNamespace(
            status=status, content=SimpleNamespace(iter_chunked=chunks)
        )

    monkeypatch.setattr(aiohttp.ClientSession, "get", get)
    monkeypatch.setattr(ProviderAnthropic, "_HISTORY_IMAGE_MAX_BYTES", len(png_bytes))
    provider = ProviderAnthropic({"model": "claude-test"}, {}, use_api_key=False)
    captured = []

    async def query(payloads, tools, **kwargs):
        provider._sanitize_assistant_messages(payloads)
        captured.append(payloads["messages"])
        return LLMResponse(role="assistant", completion_text="ok")

    async def query_stream(payloads, tools, **kwargs):
        yield await query(payloads, tools, **kwargs)

    monkeypatch.setattr(provider, "_query", query)
    monkeypatch.setattr(provider, "_query_stream", query_stream)
    available = [
        image_url,
        "HtTpS://example.com/image.png",
        "data:image/png;base64," + encoded,
        "DaTa:image/png;BASE64," + encoded,
        "BaSe64://" + encoded,
        " \t\n\u2003".join(encoded.rstrip("=")),
    ]
    unavailable = [
        *failures,
        str(local),
        "http://127.0.0.1/image.png",
        "data:image/png;base64,!!!!",
        "data:image/png;base64," + base64.b64encode(png_bytes[:33]).decode(),
        *[
            prefix + " \t".join(base64.b64encode(png_bytes + b"x" * extra).decode())
            for prefix in ("data:image/png;base64,", "base64://", "")
            for extra in (1, 4)
        ],
    ]
    history = []
    for refs in (available, unavailable):
        history.extend(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": ref}} for ref in refs
                    ],
                },
                {"role": "assistant", "content": "Previous answer"},
            ]
        )

    image_block = {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": encoded},
    }
    placeholder = {"type": "text", "text": "[Image unavailable]"}
    follow_up = {"prompt": "What is in the corner?", "contexts": history}
    if streaming:
        assert [reply async for reply in provider.text_chat_stream(**follow_up)]
    else:
        await provider.text_chat(**follow_up)

    user_messages = [msg for msg in captured[0] if msg["role"] == "user"]
    assert user_messages[:2] == [
        {"role": "user", "content": [image_block] * len(available)},
        {"role": "user", "content": [placeholder] * len(unavailable)},
    ]


@pytest.mark.asyncio
async def test_history_images_share_one_download_deadline(monkeypatch):
    requested = []
    loop = asyncio.get_running_loop()
    now = loop.time()

    @asynccontextmanager
    async def slow_get(session, url, **kwargs):
        nonlocal now
        requested.append(str(url))
        now += ProviderAnthropic._HISTORY_IMAGE_TIMEOUT
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(aiohttp.ClientSession, "get", slow_get)
    monkeypatch.setattr(loop, "time", lambda: now)
    refs = ["https://example.com/slow.png", "https://example.com/next.png"]
    _, messages = await _provider()._prepare_payload(
        [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": ref}} for ref in refs
                ],
            }
        ]
    )
    assert requested == refs[:1]
    assert messages[0]["content"] == [
        {"type": "text", "text": "[Image unavailable]"},
        {"type": "text", "text": "[Image unavailable]"},
    ]


@pytest.mark.asyncio
async def test_history_image_download_only_connects_to_public_destinations(monkeypatch):
    async def resolve(self, host, port, family):
        return [
            {"hostname": host, "host": address, "port": port}
            for address in (
                "127.0.0.1",
                "10.0.0.2",
                "224.0.0.1",
                "::1",
                "::ffff:127.0.0.1",
                "64:ff9b::7f00:1",
                "64:ff9b:1::7f00:1",
                "93.184.216.34",
            )
            if host == "example.com" or address != "93.184.216.34"
        ]

    destinations = []

    async def connect(self, *args, addr_infos, **kwargs):
        destinations.extend(info[4][0] for info in addr_infos)
        raise aiohttp.ClientConnectionError("Connection stopped by test.")

    monkeypatch.setattr(aiohttp.ThreadedResolver, "resolve", resolve)
    monkeypatch.setattr(aiohttp.TCPConnector, "_wrap_create_connection", connect)
    for host in ("example.com", "internal.example"):
        destinations.clear()
        with pytest.raises(aiohttp.ClientConnectionError):
            await _provider()._download_history_image(
                f"https://{host}/image.png", asyncio.get_running_loop().time() + 5
            )
        assert destinations == (["93.184.216.34"] if host == "example.com" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("custom_headers", "expected_key"),
    [({}, "test-key"), ({"x-api-key": "override-key"}, "override-key")],
)
async def test_anthropic_request_sends_single_api_key_header(
    monkeypatch, custom_headers, expected_key
):
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_CUSTOM_HEADERS", raising=False)

    def handle(request):
        assert request.headers.get_list("x-api-key") == [expected_key]
        return sdk_httpx.Response(200, json={})

    async with sdk_httpx.AsyncClient(
        transport=sdk_httpx.MockTransport(handle)
    ) as http_client:
        monkeypatch.setattr(
            ProviderAnthropic,
            "_create_http_client",
            lambda self, config: http_client,
        )
        provider = ProviderAnthropic(
            provider_config={
                "key": ["test-key"],
                "api_base": "https://opencode.ai/zen/go",
                "custom_headers": custom_headers,
            },
            provider_settings={},
        )
        provider.client.max_retries = 0
        await provider.client.messages.with_raw_response.create(
            model="claude-test",
            max_tokens=16,
            messages=[{"role": "user", "content": "hi"}],
        )


def test_anthropic_extract_usage_counts_cache_creation_input():
    provider = _provider()

    usage = provider._extract_usage(
        Usage(
            input_tokens=10,
            cache_read_input_tokens=100,
            cache_creation_input_tokens=50,
            output_tokens=20,
        )
    )

    # Anthropic's input_tokens excludes cache writes, so cache_creation
    # must be folded into input_other to keep total input accurate.
    assert usage.input_other == 60
    assert usage.input_cached == 100
    assert usage.input == 160
    assert usage.output == 20


def test_anthropic_extract_usage_without_cache_breakpoints():
    provider = _provider()

    usage = provider._extract_usage(Usage(input_tokens=30, output_tokens=10))

    assert usage.input_other == 30
    assert usage.input_cached == 0
    assert usage.input == 30
    assert usage.output == 10


def test_anthropic_extract_usage_none_returns_empty():
    provider = _provider()

    assert provider._extract_usage(None) == TokenUsage()


def test_anthropic_update_usage_counts_cache_creation_input():
    provider = _provider()
    token_usage = TokenUsage(input_other=5, input_cached=0, output=0)

    provider._update_usage(
        token_usage,
        MessageDeltaUsage(
            input_tokens=10,
            cache_read_input_tokens=100,
            cache_creation_input_tokens=50,
            output_tokens=20,
        ),
    )

    assert token_usage.input_other == 60
    assert token_usage.input_cached == 100
    assert token_usage.input == 160
    assert token_usage.output == 20


def test_anthropic_update_usage_omitted_fields_are_preserved():
    provider = _provider()
    token_usage = TokenUsage(input_other=5, input_cached=0, output=0)

    # message_delta usage only carries output tokens in practice.
    provider._update_usage(token_usage, MessageDeltaUsage(output_tokens=7))

    assert token_usage.input_other == 5
    assert token_usage.input_cached == 0
    assert token_usage.output == 7


@pytest.mark.asyncio
async def test_query_merges_custom_server_tools_with_registered_tools():
    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["test-key"],
            "custom_extra_body": {
                "tools": [{"type": "web_search_20250305", "name": "web_search"}],
                "custom_flag": True,
            },
        },
        provider_settings={},
    )

    captured: dict[str, object] = {}

    class FakeMessages:
        async def create(self, **kwargs):
            captured.update(kwargs)
            return Message(
                id="msg_1",
                content=[TextBlock(text="ok", type="text")],
                model="claude-test",
                role="assistant",
                stop_reason="end_turn",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    provider.client = SimpleNamespace(messages=FakeMessages())

    tool_set = ToolSet(
        [
            FunctionTool(
                name="get_time",
                description="Get the current time.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )

    await provider._query({"model": "claude-test", "messages": []}, tool_set)

    # Server-side tools from the custom body must coexist with the
    # registered function tools instead of replacing them.
    assert [tool["name"] for tool in captured["tools"]] == ["get_time", "web_search"]
    assert "tools" not in captured["extra_body"]
    assert captured["extra_body"]["custom_flag"] is True


@pytest.mark.asyncio
async def test_query_custom_tools_without_registered_tools_pass_through():
    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["test-key"],
            "custom_extra_body": {
                "tools": [{"type": "web_search_20250305", "name": "web_search"}],
            },
        },
        provider_settings={},
    )

    captured: dict[str, object] = {}

    class FakeMessages:
        async def create(self, **kwargs):
            captured.update(kwargs)
            return Message(
                id="msg_1",
                content=[TextBlock(text="ok", type="text")],
                model="claude-test",
                role="assistant",
                stop_reason="end_turn",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    provider.client = SimpleNamespace(messages=FakeMessages())

    await provider._query({"model": "claude-test", "messages": []}, None)

    # No registered tools: the custom body keeps its previous override
    # semantics and goes out via extra_body untouched.
    assert "tools" not in captured
    assert captured["extra_body"]["tools"] == [
        {"type": "web_search_20250305", "name": "web_search"}
    ]


@pytest.mark.asyncio
async def test_query_custom_tool_overrides_registered_tool_with_same_name():
    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["test-key"],
            "custom_extra_body": {
                "tools": [
                    {"type": "web_search_20250305", "name": "web_search", "max_uses": 3}
                ],
            },
        },
        provider_settings={},
    )

    captured: dict[str, object] = {}

    class FakeMessages:
        async def create(self, **kwargs):
            captured.update(kwargs)
            return Message(
                id="msg_1",
                content=[TextBlock(text="ok", type="text")],
                model="claude-test",
                role="assistant",
                stop_reason="end_turn",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    provider.client = SimpleNamespace(messages=FakeMessages())

    tool_set = ToolSet(
        [
            FunctionTool(
                name="web_search",
                description="Client-side web search.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )

    await provider._query({"model": "claude-test", "messages": []}, tool_set)

    # A name collision must not duplicate the tool (the API rejects
    # duplicates); the custom body keeps its override authority.
    assert captured["tools"] == [
        {"type": "web_search_20250305", "name": "web_search", "max_uses": 3}
    ]


@pytest.mark.asyncio
async def test_query_null_custom_extra_body_does_not_break_request():
    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["test-key"],
            "custom_extra_body": None,
        },
        provider_settings={},
    )

    captured: dict[str, object] = {}

    class FakeMessages:
        async def create(self, **kwargs):
            captured.update(kwargs)
            return Message(
                id="msg_1",
                content=[TextBlock(text="ok", type="text")],
                model="claude-test",
                role="assistant",
                stop_reason="end_turn",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    provider.client = SimpleNamespace(messages=FakeMessages())

    tool_set = ToolSet(
        [
            FunctionTool(
                name="get_time",
                description="Get the current time.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )

    await provider._query({"model": "claude-test", "messages": []}, tool_set)

    assert [tool["name"] for tool in captured["tools"]] == ["get_time"]
    assert captured["extra_body"] == {}


def _build_anthropic_tool_sse(
    blocks: list[tuple[str | None, bool, dict | None, str, str]],
    stop_reasons: tuple[str | None, ...],
    include_stop: bool,
) -> bytes:
    events: list[dict] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-test",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        }
    ]
    for i, (partial_json, closed, start_input, tool_id, tool_name) in enumerate(blocks):
        events.append(
            {
                "type": "content_block_start",
                "index": i,
                "content_block": {
                    "type": "tool_use",
                    "id": tool_id,
                    "name": tool_name,
                    "input": start_input or {},
                },
            }
        )
        if partial_json is not None:
            json_chunks = (
                partial_json if isinstance(partial_json, list) else [partial_json]
            )
            for chunk in json_chunks:
                events.append(
                    {
                        "type": "content_block_delta",
                        "index": i,
                        "delta": {
                            "type": "input_json_delta",
                            "partial_json": chunk,
                        },
                    }
                )
        if closed:
            events.append({"type": "content_block_stop", "index": i})
    for i, reason in enumerate(stop_reasons, start=1):
        events.append(
            {
                "type": "message_delta",
                "delta": {"stop_reason": reason, "stop_sequence": None},
                "usage": {"output_tokens": i},
            }
        )
    if include_stop:
        events.append({"type": "message_stop"})
    return "".join(
        f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n" for ev in events
    ).encode()


def _make_sse_anthropic_provider(monkeypatch, body: bytes) -> ProviderAnthropic:
    assert sdk_httpx is not None
    httpx_mod = sdk_httpx
    transport = httpx_mod.MockTransport(
        lambda request: httpx_mod.Response(
            200, headers={"content-type": "text/event-stream"}, content=body
        )
    )
    monkeypatch.setattr(
        ProviderAnthropic,
        "_create_http_client",
        lambda self, provider_config: httpx_mod.AsyncClient(transport=transport),
    )
    return ProviderAnthropic(
        {
            "id": "test",
            "type": "anthropic_chat_completion",
            "key": ["sk-test"],
            "model": "claude-test",
            "api_base": "https://api.anthropic.test",
        },
        {},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chunks", "start_input", "expected_args"),
    [
        ([""], None, {}),
        ([], None, {}),
        (["", '{"tz": "UTC"}'], None, {"tz": "UTC"}),
        ([], {"tz": "UTC"}, {"tz": "UTC"}),
    ],
)
async def test_anthropic_stream_keeps_tool_call_with_empty_input(
    monkeypatch, chunks, start_input, expected_args
):
    body = _build_anthropic_tool_sse(
        [
            (
                chunks or None,
                True,
                start_input,
                "toolu_01",
                "get_time",
            )
        ],
        ("tool_use",),
        True,
    )
    provider = _make_sse_anthropic_provider(monkeypatch, body)
    tools = ToolSet(
        [
            FunctionTool(
                name="get_time",
                description="Return the current time.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    payloads = {
        "messages": [{"role": "user", "content": "what time is it?"}],
        "model": "claude-test",
    }

    try:
        responses = [r async for r in provider._query_stream(payloads, tools)]
    finally:
        await provider.terminate()

    tool_chunks = [r for r in responses if r.role == "tool"]
    assert len(tool_chunks) == 1
    final = responses[-1]
    assert not final.is_chunk
    for response in (tool_chunks[0], final):
        assert response.tools_call_name == ["get_time"]
        assert response.tools_call_args == [expected_args]
        assert response.tools_call_ids == ["toolu_01"]


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True], ids=["standard", "stream"])
@pytest.mark.parametrize(
    "custom_tool",
    [{}, {"name": ""}, {"name": None}, None, "invalid", 0, False],
    ids=["missing-name", "empty-name", "null-name", "null", "string", "zero", "false"],
)
async def test_malformed_custom_tools_reach_api_validation(
    monkeypatch, streaming, custom_tool
):
    captured = []

    def handle(request):
        captured.append(json.loads(request.content))
        return sdk_httpx.Response(
            400,
            json={
                "type": "error",
                "error": {"type": "invalid_request_error", "message": "Invalid tool"},
            },
        )

    monkeypatch.setattr(
        ProviderAnthropic,
        "_create_http_client",
        lambda self, config: sdk_httpx.AsyncClient(
            transport=sdk_httpx.MockTransport(handle)
        ),
    )
    custom_tools = [custom_tool, {"type": "unnamed"}]
    provider = ProviderAnthropic(
        {
            "id": "test",
            "type": "anthropic_chat_completion",
            "key": ["test-key"],
            "model": "claude-test",
            "api_base": "https://offline.invalid",
            "custom_extra_body": {"tools": custom_tools},
        },
        {},
    )
    tools = ToolSet(
        [
            FunctionTool(
                name="get_time",
                description="Offline tool schema.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    payload = {"model": "claude-test", "messages": [{"role": "user", "content": "hi"}]}
    try:
        for _ in range(2):
            with pytest.raises(BadRequestError):
                if streaming:
                    async for _ in provider._query_stream(
                        payload, tools, request_max_retries=1
                    ):
                        pass
                else:
                    await provider._query(payload, tools, request_max_retries=1)
    finally:
        await provider.terminate()

    assert len(captured) == 2
    assert captured[0] == captured[1]

    # !Important! Claude requests must include max_tokens.
    assert captured[0]["max_tokens"] == 64 * 1024

    assert captured[0]["tools"][0]["name"] == "get_time"
    assert captured[0]["tools"][1:] == custom_tools
    assert provider.provider_config["custom_extra_body"]["tools"] == custom_tools


@pytest.mark.asyncio
async def test_query_concatenates_multiple_text_blocks():
    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["test-key"],
        },
        provider_settings={},
    )

    class FakeMessages:
        async def create(self, **kwargs):
            return Message(
                id="msg_1",
                content=[
                    TextBlock(text="Let me search. ", type="text"),
                    TextBlock(text="The answer is ", type="text"),
                    TextBlock(text="42.", type="text"),
                ],
                model="claude-test",
                role="assistant",
                stop_reason="end_turn",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    provider.client = SimpleNamespace(messages=FakeMessages())

    response = await provider._query({"model": "claude-test", "messages": []}, None)

    assert response.completion_text == "Let me search. The answer is 42."


@pytest.mark.asyncio
async def test_anthropic_replay_origin_isolates_thinking_blocks():
    from astrbot.core.provider.sources.kimi_code_source import ProviderKimiCode

    claude = ProviderAnthropic.__new__(ProviderAnthropic)
    claude.provider_config = {
        "id": "claude-main",
        "type": "anthropic_chat_completion",
    }
    claude.base_url = "https://api.anthropic.com"
    claude.model_name = "claude-sonnet-4-5"

    kimi = ProviderKimiCode.__new__(ProviderKimiCode)
    kimi.provider_config = {
        "id": "kimi-main",
        "type": "kimi_code_chat_completion",
    }
    kimi.base_url = "https://api.kimi.com/coding"
    kimi.model_name = "claude-sonnet-4-5"

    claude_origin = claude.get_replay_origin()
    kimi_origin = kimi.get_replay_origin()
    assert claude_origin != kimi_origin
    assert claude_origin != claude.get_replay_origin(model="claude-opus-4-5")

    text_block = {"type": "text", "text": "answer"}
    history = [
        {
            "role": "assistant",
            "content": [
                {
                    "type": "think",
                    "think": "  exact whitespace  ",
                    "encrypted": "sig-claude",
                    "replay_origin": claude_origin,
                },
                text_block,
            ],
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "think",
                    "think": "kimi thought",
                    "encrypted": "sig-kimi",
                    "replay_origin": kimi_origin,
                },
                text_block,
            ],
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "think",
                    "think": "legacy thought",
                    "encrypted": "sig-legacy",
                },
                text_block,
            ],
        },
        {
            "role": "assistant",
            "content": [
                {
                    "type": "think",
                    "think": "",
                    "encrypted": "sig-omitted",
                    "replay_origin": claude_origin,
                },
                text_block,
            ],
        },
    ]

    _, messages = await claude._prepare_payload(history, replay_origin=claude_origin)

    assert messages[0]["content"] == [
        {
            "type": "thinking",
            "thinking": "  exact whitespace  ",
            "signature": "sig-claude",
        },
        text_block,
    ]
    assert messages[1]["content"] == [text_block]
    assert messages[2]["content"] == [text_block]
    assert messages[3]["content"] == [
        {
            "type": "thinking",
            "thinking": "",
            "signature": "sig-omitted",
        },
        text_block,
    ]


@pytest.mark.asyncio
async def test_anthropic_query_preserves_thinking_whitespace_and_extra_body_model():
    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-base",
            "key": ["test-key"],
            "custom_extra_body": {"model": "claude-override"},
        },
        provider_settings={},
    )

    class FakeMessages:
        async def create(self, **kwargs):
            return Message(
                id="msg_think",
                content=[
                    ThinkingBlock(
                        type="thinking",
                        thinking="\n  step 1  \n",
                        signature="sig_123",
                    ),
                    TextBlock(text="ok", type="text"),
                ],
                model="claude-override",
                role="assistant",
                stop_reason="end_turn",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    provider.client = SimpleNamespace(messages=FakeMessages())

    response = await provider._query({"model": "claude-base", "messages": []}, None)

    from astrbot.core.provider.provider import build_replay_origin

    assert response.reasoning_content == "\n  step 1  \n"
    assert response.reasoning_signature == "sig_123"
    assert response.replay_origin == build_replay_origin(
        "anthropic_chat_completion",
        "anthropic-test",
        "https://api.anthropic.com",
        "claude-override",
    )
    assert response.replay_origin != build_replay_origin(
        "anthropic_chat_completion",
        "anthropic-test",
        "https://api.anthropic.com",
        "claude-base",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop_reason", "tool_input", "expected_finish", "error_match"),
    [
        ("max_tokens", {"a": 1}, "length", None),
        ("tool_use", ["bad"], "tool_use", "JSON object"),
        ("tool_use", None, "tool_use", None),
        ("max_tokens", "thinking", "length", None),
    ],
)
async def test_anthropic_query_surfaces_max_tokens_and_invalid_tool_use(
    monkeypatch, stop_reason, tool_input, expected_finish, error_match
):
    from anthropic.types import ToolUseBlock

    block = (
        ThinkingBlock(type="thinking", thinking="still thinking", signature="s1")
        if tool_input == "thinking"
        else ToolUseBlock.model_construct(
            type="tool_use", id="t1", name="fn", input=tool_input
        )
    )
    msg = Message.model_construct(
        id="msg_case",
        content=[block],
        model="claude-test",
        role="assistant",
        stop_reason=stop_reason,
        stop_sequence=None,
        type="message",
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    provider = ProviderAnthropic(
        {
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["sk-test"],
        },
        {},
    )

    async def fake_create(**kwargs):
        return msg

    monkeypatch.setattr(provider.client.messages, "create", fake_create)
    try:
        res = await provider._query({"model": "claude-test", "messages": []}, None)
        assert res.finish_reason == expected_finish
        if tool_input == "thinking":
            assert res.reasoning_content == "still thinking"
            assert res.completion_text == ""
        elif error_match is None:
            expected_args = tool_input if isinstance(tool_input, dict) else {}
            assert res.tools_call_args == [expected_args]
            assert res.tools_call_errors == {}
        else:
            assert res.tools_call_args == [{}]
            assert error_match in res.tools_call_errors["t1"]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "blocks",
        "stop_reasons",
        "include_stop",
        "expected_finish",
        "expected_errors",
        "expected_tool_ids",
    ),
    [
        (
            [('{"k":', True, None, "t1", "fn_1")],
            ("tool_use",),
            True,
            "tool_use",
            {"t1": "Invalid JSON arguments"},
            [],
        ),
        (
            [("[1, 2]", True, None, "t1", "fn_1")],
            ("tool_use",),
            True,
            "tool_use",
            {"t1": "JSON object"},
            [],
        ),
        (
            [("null", True, None, "t1", "fn_1")],
            ("tool_use",),
            True,
            "tool_use",
            {},
            ["t1"],
        ),
        (
            [
                ('{"ok": true}', True, None, "t1", "fn_1"),
                ('{"bad":', True, None, "t2", "fn_2"),
            ],
            ("tool_use",),
            True,
            "tool_use",
            {"t2": "Invalid JSON arguments"},
            ["t1"],
        ),
        (
            [('{"k": 1}', True, None, "t1", "fn_1")],
            ("max_tokens", None),
            True,
            "length",
            {},
            [],
        ),
        (
            [('{"k":', False, None, "t1", "fn_1")],
            ("max_tokens",),
            True,
            "length",
            {"t1": "Invalid JSON arguments"},
            [],
        ),
        (
            [('{"k": 1}', True, None, "t1", "fn_1")],
            ("tool_use",),
            False,
            "tool_use",
            {},
            ["t1"],
        ),
    ],
)
async def test_anthropic_stream_surfaces_truncated_and_malformed_tool_calls(
    monkeypatch,
    blocks,
    stop_reasons,
    include_stop,
    expected_finish,
    expected_errors,
    expected_tool_ids,
):
    body = _build_anthropic_tool_sse(blocks, stop_reasons, include_stop)
    provider = _make_sse_anthropic_provider(monkeypatch, body)
    try:
        chunks = [
            chunk
            async for chunk in provider._query_stream(
                {
                    "messages": [{"role": "user", "content": "hi"}],
                    "model": "claude-test",
                },
                None,
            )
        ]
    finally:
        await provider.terminate()

    tool_chunks = [c for c in chunks if c.role == "tool"]
    assert [c.tools_call_ids[0] for c in tool_chunks] == expected_tool_ids
    final = chunks[-1]
    assert final.finish_reason == expected_finish
    assert set(final.tools_call_errors) == set(expected_errors)
    for call_id, fragment in expected_errors.items():
        assert fragment in final.tools_call_errors[call_id]
        assert "raw=" not in final.tools_call_errors[call_id]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("blocks", "stop_reasons", "include_stop", "error_match"),
    [
        ([('{"k": 1}', False, None, "t1", "fn_1")], (), False, "incomplete tool call"),
        (
            [(None, True, None, "t1", "fn_1")],
            (),
            False,
            "without message_stop or stop_reason",
        ),
        (
            [
                ('{"ok": true}', True, None, "t1", "fn_1"),
                ('{"bad":', True, None, "t1", "fn_2"),
            ],
            ("tool_use",),
            True,
            "empty or duplicate",
        ),
    ],
)
async def test_anthropic_stream_rejects_dropped_tool_stream(
    monkeypatch, blocks, stop_reasons, include_stop, error_match
):
    from astrbot.core.exceptions import ToolCallArgumentError

    body = _build_anthropic_tool_sse(blocks, stop_reasons, include_stop)
    provider = _make_sse_anthropic_provider(monkeypatch, body)
    emitted_tools = []
    try:
        with pytest.raises(ToolCallArgumentError, match=error_match):
            async for chunk in provider._query_stream(
                {
                    "messages": [{"role": "user", "content": "hi"}],
                    "model": "claude-test",
                },
                None,
            ):
                if chunk.role == "tool":
                    emitted_tools.append(chunk)
    finally:
        await provider.terminate()

    assert emitted_tools == []
