import asyncio
import copy
import hashlib
from uuid import NAMESPACE_URL, uuid5

import pytest
import pytest_asyncio
from aiohttp import web
from openai.types.chat.chat_completion import ChatCompletion

from astrbot import __version__
from astrbot.core.provider.headers import DEFAULT_USER_AGENT, build_provider_headers
from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic
from astrbot.core.provider.sources.bailian_rerank_source import BailianRerankProvider
from astrbot.core.provider.sources.dashscope_embedding_source import (
    DashScopeEmbeddingProvider,
)
from astrbot.core.provider.sources.gemini_embedding_source import (
    GeminiEmbeddingProvider,
)
from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
from astrbot.core.provider.sources.gemini_tts_source import ProviderGeminiTTSAPI
from astrbot.core.provider.sources.kimi_code_source import ProviderKimiCode
from astrbot.core.provider.sources.nvidia_embedding_source import (
    NvidiaEmbeddingProvider,
)
from astrbot.core.provider.sources.nvidia_rerank_source import NvidiaRerankProvider
from astrbot.core.provider.sources.ollama_embedding_source import (
    OllamaEmbeddingProvider,
)
from astrbot.core.provider.sources.openai_embedding_source import (
    OpenAIEmbeddingProvider,
)
from astrbot.core.provider.sources.openai_responses_source import (
    ProviderOpenAIResponses,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.sources.openai_tts_api_source import ProviderOpenAITTSAPI
from astrbot.core.provider.sources.tei_rerank_source import TEIRerankProvider
from astrbot.core.provider.sources.vllm_rerank_source import VLLMRerankProvider
from astrbot.core.provider.sources.whisper_api_source import ProviderOpenAIWhisperAPI


@pytest.mark.parametrize(
    "custom_headers", [None, {}, [], "invalid", {"User-Agent": " "}]
)
def test_provider_headers_default_to_current_version(custom_headers):
    assert build_provider_headers(custom_headers) == {
        "User-Agent": f"astrbot/{__version__}"
    }


@pytest.mark.parametrize("name", ["User-Agent", "user-agent", "USER-AGENT"])
def test_provider_headers_preserve_custom_values_without_mutation(name):
    custom = {name: "custom/1.0", "X-Trace-Id": 123}
    original = copy.deepcopy(custom)
    assert build_provider_headers(custom) == {
        "User-Agent": "custom/1.0",
        "X-Trace-Id": "123",
    }
    assert custom == original


@pytest_asyncio.fixture
async def provider_http_server(unused_tcp_port, monkeypatch):
    """Capture actual SDK requests without contacting external providers."""
    requests = []
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    async def handle(request):
        await request.read()
        requests.append(request)
        return web.json_response(
            {
                "object": "list",
                "data": [],
                "models": [],
                "output": {"embeddings": [{"embedding": [0.1], "text_index": 0}]},
            }
        )

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        yield f"http://127.0.0.1:{unused_tcp_port}", requests
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_cls",
    [
        ProviderOpenAIOfficial,
        ProviderOpenAIResponses,
        OpenAIEmbeddingProvider,
        ProviderOpenAITTSAPI,
        ProviderOpenAIWhisperAPI,
        ProviderAnthropic,
        ProviderKimiCode,
        ProviderGoogleGenAI,
        GeminiEmbeddingProvider,
        ProviderGeminiTTSAPI,
    ],
)
@pytest.mark.parametrize("custom_headers", [{}, {"user-agent": "custom/1.0"}])
async def test_provider_sdk_sends_exactly_one_user_agent(
    provider_cls, custom_headers, provider_http_server
):
    base_url, requests = provider_http_server
    config = {
        "id": "test-provider",
        "model": "test-model",
        "key": ["test-key"],
        "api_key": "test-key",
        "api_base": base_url,
        "embedding_api_key": "test-key",
        "embedding_api_base": base_url,
        "gemini_tts_api_key": "test-key",
        "gemini_tts_api_base": base_url,
        "custom_headers": custom_headers,
    }
    original = copy.deepcopy(config)
    provider = provider_cls(config, {})
    try:
        await provider.client.models.list()
        assert len(requests) == 1
        assert requests[0].headers.getall("User-Agent") == [
            custom_headers.get("user-agent", DEFAULT_USER_AGENT)
        ]
        assert config == original
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("ua_header", ["user-agent", "User-Agent"])
async def test_gemini_text_chat_dedupes_dynamic_headers(
    ua_header, provider_http_server
):
    # Per-request headers must replace SDK defaults without duplicate values.
    base_url, requests = provider_http_server
    provider = ProviderGoogleGenAI(
        {
            "id": "test-provider",
            "model": "test-model",
            "key": ["test-key"],
            "api_base": base_url,
            "custom_headers": {
                ua_header: "custom/{model}",
                "X-Goog-Api-Client": "client/{model}",
            },
        },
        {},
    )
    try:
        # The stub server returns no candidates, so text_chat raises after capture.
        with pytest.raises(Exception, match="candidates is empty"):
            await provider.text_chat(prompt="hi", conversation_id="cid-1")
        assert len(requests) == 1
        assert requests[0].headers.getall("User-Agent") == ["custom/test-model"]
        assert requests[0].headers.getall("x-goog-api-client") == ["client/test-model"]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_cls", [ProviderOpenAIOfficial, ProviderOpenAIResponses, ProviderAnthropic]
)
async def test_custom_headers_replace_sdk_defaults_of_other_case(
    provider_cls, provider_http_server
):
    base_url, requests = provider_http_server
    provider = provider_cls(
        {
            "id": "test-provider",
            "model": "test-model",
            "key": ["test-key"],
            "api_base": base_url,
            "custom_headers": {
                "user-agent": "custom/{model}",
                "accept": "application/json; m={model}",
                "x-stainless-lang": "static-lang",
            },
        },
        {},
    )
    try:
        headers = provider.resolve_request_headers(
            conversation_id=None,
            umo=None,
            request_id="request-1",
            model="test-model",
            default_headers=provider.client.default_headers,
        )
        await provider.client.models.list(extra_headers=headers)
        assert requests[0].headers.getall("User-Agent") == ["custom/test-model"]
        assert requests[0].headers.getall("Accept") == [
            "application/json; m=test-model"
        ]
        assert requests[0].headers.getall("X-Stainless-Lang") == ["static-lang"]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_cls", "provider_type", "model"),
    [
        (ProviderOpenAIOfficial, "openai_chat_completion", "gpt-4o"),
        (ProviderOpenAIResponses, "openai_responses", "gpt-5"),
        (ProviderAnthropic, "anthropic_chat_completion", "claude-sonnet-4"),
        (ProviderGoogleGenAI, "googlegenai_chat_completion", "gemini-2.5-pro"),
    ],
)
@pytest.mark.parametrize("streaming", [False, True])
async def test_chat_providers_send_rendered_request_headers(
    provider_cls, provider_type, model, streaming, provider_http_server
):
    base_url, requests = provider_http_server
    umo = "aiocqhttp:GroupMessage:100"
    provider = provider_cls(
        {
            "id": "provider-1",
            "type": provider_type,
            "model": "default-model",
            "key": ["test-key"],
            "api_base": base_url,
            "custom_headers": {
                "x-session": "{sha256:{conversation_id}}",
                "x-umo": "{umo}",
                "x-umo-uuid": "{uuid5:{umo}}",
                "x-request": "{request_id}",
                "x-model": "{model}",
                "x-provider": "{provider_id}",
                "x-version": "{version}",
                "X-Astrbot-Conversation-Id": "spoofed",
            },
        },
        {},
    )
    try:
        try:
            if streaming:
                async for _ in provider.text_chat_stream(
                    prompt="hi",
                    umo=umo,
                    conversation_id="cid-1",
                    request_id="rid-1",
                    model=model,
                    request_max_retries=1,
                ):
                    pass
            else:
                await provider.text_chat(
                    prompt="hi",
                    umo=umo,
                    conversation_id="cid-1",
                    request_id="rid-1",
                    model=model,
                    request_max_retries=1,
                )
        except Exception:
            if not requests:
                raise

        assert len(requests) == 1
        expected = {
            "x-session": hashlib.sha256(b"cid-1").hexdigest(),
            "x-umo": umo,
            "x-umo-uuid": str(uuid5(NAMESPACE_URL, "astrbot:provider-header:" + umo)),
            "x-request": "rid-1",
            "x-model": model,
            "x-provider": "provider-1",
            "x-version": __version__,
            "x-astrbot-conversation-id": "cid-1",
        }
        for name, value in expected.items():
            assert requests[0].headers.getall(name) == [value]

        static_headers = (
            provider.client._api_client._http_options.headers
            if provider_cls is ProviderGoogleGenAI
            else provider.custom_headers
        )
        assert "x-session" not in static_headers
        assert "x-astrbot-conversation-id" not in static_headers
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_cls", "provider_type", "model", "custom_extra_body", "expected_model"),
    [
        (
            ProviderOpenAIOfficial,
            "openai_chat_completion",
            "gpt-4o",
            {"model": "gpt-4o-override"},
            "gpt-4o-override",
        ),
        (
            ProviderOpenAIOfficial,
            "openai_chat_completion",
            "gpt-4o",
            {"extra_body": {"model": "gpt-4o-unwrapped"}},
            "gpt-4o-unwrapped",
        ),
        (
            ProviderOpenAIResponses,
            "openai_responses",
            "gpt-5",
            {"model": "gpt-5-override"},
            "gpt-5-override",
        ),
        (
            ProviderOpenAIResponses,
            "openai_responses",
            "gpt-5",
            {"extra_body": {"model": "nested-ignored"}},
            "gpt-5",
        ),
        (
            ProviderAnthropic,
            "anthropic_chat_completion",
            "claude-sonnet-4",
            {"model": "claude-override"},
            "claude-override",
        ),
    ],
)
@pytest.mark.parametrize("streaming", [False, True])
async def test_chat_providers_honor_custom_extra_body_model_override_in_headers(
    provider_cls,
    provider_type,
    model,
    custom_extra_body,
    expected_model,
    streaming,
    provider_http_server,
):
    base_url, requests = provider_http_server
    provider = provider_cls(
        {
            "id": "provider-1",
            "type": provider_type,
            "model": "default-model",
            "key": ["test-key"],
            "api_base": base_url,
            "custom_extra_body": custom_extra_body,
            "custom_headers": {"x-model": "{model}"},
        },
        {},
    )
    try:
        try:
            if streaming:
                async for _ in provider.text_chat_stream(
                    prompt="hi",
                    model=model,
                    request_max_retries=1,
                ):
                    pass
            else:
                await provider.text_chat(
                    prompt="hi",
                    model=model,
                    request_max_retries=1,
                )
        except Exception:
            if not requests:
                raise

        assert len(requests) == 1
        sent_body = await requests[0].json()
        assert sent_body["model"] == expected_model
        assert requests[0].headers.getall("x-model") == [expected_model]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_key_rotation_reuses_rendered_headers(monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    provider = ProviderOpenAIOfficial(
        {
            "id": "provider-1",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["key-a", "key-b"],
            "custom_headers": {
                "x-request": "{request_id}",
                "x-session": "{sha256:{conversation_id}}",
            },
        },
        {},
    )
    captured: list[tuple[str, dict[str, str]]] = []

    async def fake_create(**kwargs):
        captured.append((provider.client.api_key, dict(kwargs["extra_headers"])))
        if len(captured) == 1:
            raise Exception("429 too many requests, slow down")
        return ChatCompletion.model_validate(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    try:
        response = await provider.text_chat(prompt="hi", conversation_id="cid-1")
    finally:
        await provider.terminate()

    assert response.completion_text == "ok"
    assert len(captured) == 2
    assert captured[0][0] != captured[1][0]
    assert captured[0][1]["Authorization"] == f"Bearer {captured[0][0]}"
    assert captured[1][1]["Authorization"] == f"Bearer {captured[1][0]}"
    assert {k: v for k, v in captured[0][1].items() if k != "Authorization"} == {
        k: v for k, v in captured[1][1].items() if k != "Authorization"
    }
    assert captured[1][1]["x-request"]
    assert captured[1][1]["x-session"] == hashlib.sha256(b"cid-1").hexdigest()


@pytest.mark.asyncio
async def test_openai_text_chat_generates_distinct_request_ids_without_session_leak(
    provider_http_server,
):
    base_url, requests = provider_http_server
    provider = ProviderOpenAIOfficial(
        {
            "id": "provider-1",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["test-key"],
            "api_base": base_url,
            "custom_headers": {
                "x-request": "{request_id}",
                "x-session": "{sha256:{conversation_id}}",
                "x-umo": "{umo}",
            },
        },
        {},
    )
    try:
        for prompt in ("hi", "hi again"):
            before = len(requests)
            try:
                await provider.text_chat(
                    prompt=prompt,
                    session_id="aiocqhttp:GroupMessage:100",
                    request_max_retries=1,
                )
            except Exception:
                if len(requests) == before:
                    raise

        assert len(requests) == 2
        first_id = requests[0].headers["x-request"]
        second_id = requests[1].headers["x-request"]
        assert first_id and second_id and first_id != second_id
        for req in requests:
            assert "x-astrbot-conversation-id" not in req.headers
            assert "x-umo" not in req.headers
            assert (
                req.headers["x-session"]
                == hashlib.sha256(req.headers["x-request"].encode()).hexdigest()
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_cls",
    [
        BailianRerankProvider,
        TEIRerankProvider,
        VLLMRerankProvider,
        NvidiaEmbeddingProvider,
        NvidiaRerankProvider,
        OllamaEmbeddingProvider,
    ],
)
@pytest.mark.parametrize("custom_headers", [{}, {"USER-AGENT": "custom/1.0"}])
async def test_aiohttp_provider_sends_user_agent(
    provider_cls, custom_headers, provider_http_server
):
    base_url, requests = provider_http_server
    provider = provider_cls(
        {
            "embedding_api_key": "test-key",
            "embedding_api_base": base_url,
            "rerank_api_key": "test-key",
            "rerank_api_base": base_url,
            "custom_headers": custom_headers,
        },
        {},
    )
    try:
        client = provider.client or await provider._get_client()
        async with client.get(base_url) as response:
            assert response.status == 200
        assert requests[0].headers.getall("User-Agent") == [
            custom_headers.get("USER-AGENT", DEFAULT_USER_AGENT)
        ]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["text-embedding-v4", "qwen3-vl-embedding"])
@pytest.mark.parametrize("custom_headers", [{}, {"User-Agent": "custom/1.0"}])
async def test_dashscope_sends_user_agent(model, custom_headers, provider_http_server):
    base_url, requests = provider_http_server
    provider = DashScopeEmbeddingProvider(
        {
            "embedding_api_key": "test-key",
            "embedding_api_base": base_url,
            "embedding_model": model,
            "custom_headers": custom_headers,
        },
        {},
    )
    assert await provider.get_embeddings(["hello"]) == [[0.1]]
    assert requests[0].headers.getall("User-Agent") == [
        custom_headers.get("User-Agent", DEFAULT_USER_AGENT)
    ]


@pytest.mark.asyncio
async def test_edge_tts_synthesis_preserves_sdk_user_agent(
    monkeypatch, unused_tcp_port
):
    edge_tts = pytest.importorskip("edge_tts")
    from astrbot.core.provider.sources import edge_tts_source  # noqa: F401

    requests = []

    async def handle(request):
        requests.append(request.headers)
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        await websocket.receive()
        await websocket.receive()
        await websocket.close()
        return websocket

    app = web.Application()
    app.router.add_get("/", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    monkeypatch.setattr(
        edge_tts.communicate, "WSS_URL", f"ws://127.0.0.1:{unused_tcp_port}/?test=1"
    )
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        with pytest.raises(edge_tts.exceptions.NoAudioReceived):
            async for _ in edge_tts.Communicate("hello", "en-US-AriaNeural").stream():
                pass
        assert requests[0].getall("User-Agent") == [
            edge_tts.constants.BASE_HEADERS["User-Agent"]
        ]
    finally:
        await runner.cleanup()
