import base64
import builtins
import copy
from contextlib import aclosing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import AsyncAzureOpenAI, AsyncOpenAI
from openai._models import construct_type
from openai.types.chat.chat_completion import ChatCompletion
from openai.types.chat.chat_completion_chunk import ChatCompletionChunk
from PIL import Image as PILImage
from sqlmodel import select

import astrbot.core.provider.sources.openai_source as openai_source_module
import astrbot.core.provider.sources.request_retry as request_retry
from astrbot.core.agent.context.compressor import LLMSummaryCompressor
from astrbot.core.agent.message import Message
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.db.po import ChatRequestStat
from astrbot.core.exceptions import EmptyModelOutputError, ToolCallArgumentError
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from astrbot.core.provider.sources import chat_request
from astrbot.core.provider.sources.groq_source import ProviderGroq
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.utils.media_utils import ResolvedMediaData, file_uri_to_path


class _ErrorWithBody(Exception):
    def __init__(self, message: str, body: dict):
        super().__init__(message)
        self.body = body


class _ErrorWithResponse(Exception):
    def __init__(self, message: str, response_text: str):
        super().__init__(message)
        self.response = SimpleNamespace(text=response_text)


def _make_provider(overrides: dict | None = None) -> ProviderOpenAIOfficial:
    provider_config = {
        "id": "test-openai",
        "type": "openai_chat_completion",
        "model": "gpt-4o-mini",
        "key": ["test-key"],
    }
    if overrides:
        provider_config.update(overrides)
    return ProviderOpenAIOfficial(
        provider_config=provider_config,
        provider_settings={},
    )


def _make_groq_provider(overrides: dict | None = None) -> ProviderGroq:
    provider_config = {
        "id": "test-groq",
        "type": "groq_chat_completion",
        "model": "qwen/qwen3-32b",
        "key": ["test-key"],
    }
    if overrides:
        provider_config.update(overrides)
    return ProviderGroq(
        provider_config=provider_config,
        provider_settings={},
    )


@pytest.mark.parametrize(
    ("overrides", "expected_client"),
    [
        ({}, AsyncOpenAI),
        (
            {
                "api_version": "2024-02-01",
                "api_base": "https://example.openai.azure.com/openai",
            },
            AsyncAzureOpenAI,
        ),
    ],
)
@pytest.mark.asyncio
async def test_provider_client_disables_sdk_builtin_retries(overrides, expected_client):
    provider = _make_provider(overrides)
    try:
        assert isinstance(provider.client, expected_client)
        assert provider.client.max_retries == 0
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_attempts_exactly_request_max_retries_times(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_provider()
    try:
        calls = 0

        async def failing_create(**kwargs):
            nonlocal calls
            calls += 1
            raise httpx.ConnectError("temporary connection failure")

        monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)

        with pytest.raises(httpx.ConnectError):
            await provider._query(
                payloads={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "hi"}],
                },
                tools=None,
                request_max_retries=2,
            )

        assert calls == 2
    finally:
        await provider.terminate()


def test_create_http_client_uses_openai_httpx_module(monkeypatch):
    captured: dict[str, object] = {}
    fake_httpx_module = object()

    from openai import _base_client as openai_base_client

    monkeypatch.setattr(
        openai_base_client,
        "httpx",
        fake_httpx_module,
        raising=False,
    )

    def fake_create_proxy_client(
        provider_label: str,
        proxy: str | None = None,
        headers: dict[str, str] | None = None,
        verify=None,
        httpx_module=None,
    ):
        captured["httpx_module"] = httpx_module
        return object()

    monkeypatch.setattr(
        openai_source_module,
        "create_proxy_client",
        fake_create_proxy_client,
    )

    provider = ProviderOpenAIOfficial.__new__(ProviderOpenAIOfficial)
    provider._create_http_client({"proxy": ""})

    assert captured["httpx_module"] is fake_httpx_module


def test_create_http_client_falls_back_to_global_httpx_module(monkeypatch):
    captured: dict[str, object] = {}

    def fake_create_proxy_client(
        provider_label: str,
        proxy: str | None = None,
        headers: dict[str, str] | None = None,
        verify=None,
        httpx_module=None,
    ):
        captured["httpx_module"] = httpx_module
        return object()

    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "openai" and fromlist:
            raise ImportError("missing openai._base_client")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(
        openai_source_module,
        "create_proxy_client",
        fake_create_proxy_client,
    )
    monkeypatch.setattr(builtins, "__import__", fake_import)

    provider = ProviderOpenAIOfficial.__new__(ProviderOpenAIOfficial)
    provider._create_http_client({"proxy": ""})

    assert captured["httpx_module"] is openai_source_module.httpx


@pytest.mark.asyncio
async def test_get_models_retries_transient_request_error(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    class FakeModels:
        def __init__(self):
            self.calls = 0

        async def list(self):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ConnectError("temporary connection failure")
            return SimpleNamespace(
                data=[
                    SimpleNamespace(id="gpt-b"),
                    SimpleNamespace(id="gpt-a"),
                ]
            )

    models = FakeModels()
    provider = ProviderOpenAIOfficial.__new__(ProviderOpenAIOfficial)
    provider.client = SimpleNamespace(models=models)

    assert await provider.get_models() == ["gpt-a", "gpt-b"]
    assert models.calls == 2


@pytest.mark.asyncio
async def test_text_chat_passes_request_max_retries_to_query():
    captured: dict[str, object] = {}

    provider = ProviderOpenAIOfficial.__new__(ProviderOpenAIOfficial)
    provider.api_keys = ["test-key"]
    provider.client = SimpleNamespace(api_key=None)

    async def fake_prepare_chat_payload(*args, **kwargs):
        return {"messages": [], "model": "gpt-4o-mini"}, []

    async def fake_query(payloads, func_tool, *, request_max_retries=None):
        captured["request_max_retries"] = request_max_retries
        return LLMResponse(role="assistant", completion_text="ok")

    provider._prepare_chat_payload = fake_prepare_chat_payload
    provider._query = fake_query

    await provider.text_chat(prompt="hello", request_max_retries=2)

    assert captured["request_max_retries"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [False, True], ids=["chat", "summary"])
async def test_context_overflow_never_retries_with_trimmed_history(summary):
    provider = _make_provider()
    try:
        error = RuntimeError(
            "This model supports a maximum context length of 8192 tokens, "
            "including tool definitions."
        )
        provider._query = AsyncMock(side_effect=error)
        messages = [
            Message(role="user", content="Keep this decision"),
            Message(role="assistant", content="Agreed"),
        ]
        with pytest.raises(RuntimeError, match="maximum context length"):
            if summary:
                await LLMSummaryCompressor(provider, keep_recent_ratio=0)(messages)
            else:
                await provider.text_chat(prompt="Continue", contexts=messages)
        provider._query.assert_awaited_once()
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_content_moderated_removes_images():
    provider = _make_provider(
        {"image_moderation_error_patterns": ["file:content-moderated"]}
    )
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]

        success, *_rest = await provider._handle_api_error(
            Exception("Content is moderated [WKE=file:content-moderated]"),
            payloads=payloads,
            context_query=context_query,
            func_tool=None,
            chosen_key="test-key",
            available_api_keys=["test-key"],
            retry_cnt=0,
            max_retries=10,
        )

        assert success is False
        updated_context = payloads["messages"]
        assert isinstance(updated_context, list)
        assert updated_context[0]["content"] == [{"type": "text", "text": "hello"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_model_not_vlm_removes_images_and_retries_text_only():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]

        success, *_rest = await provider._handle_api_error(
            Exception("The model is not a VLM and cannot process images"),
            payloads=payloads,
            context_query=context_query,
            func_tool=None,
            chosen_key="test-key",
            available_api_keys=["test-key"],
            retry_cnt=0,
            max_retries=10,
        )

        assert success is False
        updated_context = payloads["messages"]
        assert isinstance(updated_context, list)
        assert updated_context[0]["content"] == [{"type": "text", "text": "hello"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_model_not_vlm_after_fallback_raises():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]

        with pytest.raises(Exception, match="not a VLM"):
            await provider._handle_api_error(
                Exception("The model is not a VLM and cannot process images"),
                payloads=payloads,
                context_query=context_query,
                func_tool=None,
                chosen_key="test-key",
                available_api_keys=["test-key"],
                retry_cnt=1,
                max_retries=10,
                image_fallback_used=True,
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_content_moderated_with_unserializable_body():
    provider = _make_provider({"image_moderation_error_patterns": ["blocked"]})
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]
        err = _ErrorWithBody(
            "upstream error",
            {"error": {"message": "blocked"}, "raw": object()},
        )

        success, *_rest = await provider._handle_api_error(
            err,
            payloads=payloads,
            context_query=context_query,
            func_tool=None,
            chosen_key="test-key",
            available_api_keys=["test-key"],
            retry_cnt=0,
            max_retries=10,
        )
        assert success is False
        assert payloads["messages"][0]["content"] == [{"type": "text", "text": "hello"}]
    finally:
        await provider.terminate()


def test_extract_error_text_candidates_truncates_long_response_text():
    long_text = "x" * 20000
    err = _ErrorWithResponse("upstream error", long_text)
    candidates = ProviderOpenAIOfficial._extract_error_text_candidates(err)
    assert candidates
    assert max(len(candidate) for candidate in candidates) <= (
        ProviderOpenAIOfficial._ERROR_TEXT_CANDIDATE_MAX_CHARS
    )


@pytest.mark.asyncio
async def test_openai_payload_keeps_reasoning_content_in_assistant_history():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "think", "think": "step 1"},
                        {"type": "text", "text": "final answer"},
                    ],
                }
            ]
        }

        provider._finally_convert_payload(payloads)

        assistant_message = payloads["messages"][0]
        assert assistant_message["content"] == [
            {"type": "text", "text": "final answer"}
        ]
        assert assistant_message["reasoning_content"] == "step 1"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_groq_payload_drops_reasoning_content_from_assistant_history():
    provider = _make_groq_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "think", "think": "step 1"},
                        {"type": "text", "text": "final answer"},
                    ],
                }
            ]
        }

        provider._finally_convert_payload(payloads)

        assistant_message = payloads["messages"][0]
        assert assistant_message["content"] == [
            {"type": "text", "text": "final answer"}
        ]
        assert "reasoning_content" not in assistant_message
        assert "reasoning" not in assistant_message
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_content_moderated_without_images_raises():
    provider = _make_provider(
        {"image_moderation_error_patterns": ["file:content-moderated"]}
    )
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hello"}],
                }
            ]
        }
        context_query = payloads["messages"]
        err = Exception("Content is moderated [WKE=file:content-moderated]")

        with pytest.raises(Exception, match="content-moderated"):
            await provider._handle_api_error(
                err,
                payloads=payloads,
                context_query=context_query,
                func_tool=None,
                chosen_key="test-key",
                available_api_keys=["test-key"],
                retry_cnt=0,
                max_retries=10,
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_content_moderated_detects_structured_body():
    provider = _make_provider(
        {"image_moderation_error_patterns": ["content_moderated"]}
    )
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]
        err = _ErrorWithBody(
            "upstream error",
            {"error": {"code": "content_moderated", "message": "blocked"}},
        )

        success, *_rest = await provider._handle_api_error(
            err,
            payloads=payloads,
            context_query=context_query,
            func_tool=None,
            chosen_key="test-key",
            available_api_keys=["test-key"],
            retry_cnt=0,
            max_retries=10,
        )
        assert success is False
        assert payloads["messages"][0]["content"] == [{"type": "text", "text": "hello"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_content_moderated_supports_custom_patterns():
    provider = _make_provider(
        {"image_moderation_error_patterns": ["blocked_by_policy_code_123"]}
    )
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]
        err = Exception("upstream: blocked_by_policy_code_123")

        success, *_rest = await provider._handle_api_error(
            err,
            payloads=payloads,
            context_query=context_query,
            func_tool=None,
            chosen_key="test-key",
            available_api_keys=["test-key"],
            retry_cnt=0,
            max_retries=10,
        )
        assert success is False
        assert payloads["messages"][0]["content"] == [{"type": "text", "text": "hello"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_content_moderated_without_patterns_raises():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]
        err = Exception("Content is moderated [WKE=file:content-moderated]")

        with pytest.raises(Exception, match="content-moderated"):
            await provider._handle_api_error(
                err,
                payloads=payloads,
                context_query=context_query,
                func_tool=None,
                chosen_key="test-key",
                available_api_keys=["test-key"],
                retry_cnt=0,
                max_retries=10,
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_unknown_image_error_raises():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]

        with pytest.raises(Exception, match="unknown provider image upload error"):
            await provider._handle_api_error(
                Exception("some unknown provider image upload error"),
                payloads=payloads,
                context_query=context_query,
                func_tool=None,
                chosen_key="test-key",
                available_api_keys=["test-key"],
                retry_cnt=0,
                max_retries=10,
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_invalid_attachment_removes_images_and_retries_text_only():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]
        err = _ErrorWithBody(
            "upstream error",
            {
                "error": {
                    "code": "INVALID_ATTACHMENT",
                    "message": "download attachment: unexpected status 404",
                }
            },
        )

        success, *_rest = await provider._handle_api_error(
            err,
            payloads=payloads,
            context_query=context_query,
            func_tool=None,
            chosen_key="test-key",
            available_api_keys=["test-key"],
            retry_cnt=0,
            max_retries=10,
        )

        assert success is False
        assert payloads["messages"][0]["content"] == [{"type": "text", "text": "hello"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_invalid_attachment_without_images_raises():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hello"}],
                }
            ]
        }
        context_query = payloads["messages"]
        err = _ErrorWithBody(
            "upstream error",
            {
                "error": {
                    "code": "INVALID_ATTACHMENT",
                    "message": "download attachment: unexpected status 404",
                }
            },
        )

        with pytest.raises(_ErrorWithBody, match="upstream error"):
            await provider._handle_api_error(
                err,
                payloads=payloads,
                context_query=context_query,
                func_tool=None,
                chosen_key="test-key",
                available_api_keys=["test-key"],
                retry_cnt=0,
                max_retries=10,
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_handle_api_error_invalid_attachment_after_fallback_raises():
    provider = _make_provider()
    try:
        payloads = {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64,abcd"},
                        },
                    ],
                }
            ]
        }
        context_query = payloads["messages"]
        err = _ErrorWithBody(
            "upstream error",
            {
                "error": {
                    "code": "INVALID_ATTACHMENT",
                    "message": "download attachment: unexpected status 404",
                }
            },
        )

        with pytest.raises(_ErrorWithBody, match="upstream error"):
            await provider._handle_api_error(
                err,
                payloads=payloads,
                context_query=context_query,
                func_tool=None,
                chosen_key="test-key",
                available_api_keys=["test-key"],
                retry_cnt=1,
                max_retries=10,
                image_fallback_used=True,
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_inline_image_history_reuses_only_normalized_data_urls():
    """Keep one copy of a valid image while correcting MIME and base64 variants."""
    buffer = BytesIO()
    PILImage.new("RGB", (2, 2), "red").save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode()
    url = f"data:image/png;base64,{encoded}"
    request = ProviderRequest(
        prompt="look",
        image_urls=[
            url,
            url.replace("image/png", "image/jpeg"),
            url.rstrip("=") + "\n",
        ],
    )
    message = await request.assemble_context()
    assert message["content"][1]["image_url"]["url"] is url
    provider = _make_provider()
    try:
        assert await provider.encode_image_bs64(url) is url
        payload, _ = await provider._prepare_chat_payload(None, contexts=[message])
        parts = payload["messages"][0]["content"][1:]
        assert [part["image_url"]["url"] for part in parts] == [url] * 3
        assert parts[0]["image_url"]["url"] is url
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_materializes_context_http_image_urls(monkeypatch):
    provider = _make_provider()
    try:

        async def fake_resolve_media_ref_to_base64_data(
            media_ref: str,
            *,
            media_type: str,
            strict: bool = False,
        ) -> ResolvedMediaData:
            assert media_ref == "https://example.com/quoted.png"
            assert media_type == "image"
            assert strict is False
            return ResolvedMediaData(base64_data="abcd", mime_type="image/png")

        monkeypatch.setattr(
            openai_source_module,
            "resolve_media_ref_to_base64_data",
            fake_resolve_media_ref_to_base64_data,
        )

        contexts = [
            {
                "role": "user",
                "metadata": {"source": "quoted"},
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "https://example.com/quoted.png",
                            "id": "ctx-img",
                            "detail": "high",
                        },
                    },
                ],
            }
        ]

        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=contexts,
        )

        assert payloads["messages"][0]["content"] == [
            {"type": "text", "text": "look"},
            {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64,abcd",
                    "detail": "high",
                },
            },
        ]
        assert payloads["messages"][0]["content"][1]["image_url"].get("id") is None
        assert contexts[0]["content"][1]["image_url"] == {
            "url": "https://example.com/quoted.png",
            "id": "ctx-img",
            "detail": "high",
        }
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_skips_materialization_for_text_only_context(
    monkeypatch,
):
    provider = _make_provider()
    try:

        async def fail_if_called(_context_query):
            raise AssertionError("materialization should be skipped")

        monkeypatch.setattr(
            provider, "_materialize_context_image_parts", fail_if_called
        )

        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=[{"role": "user", "content": "hello"}],
        )

        assert payloads["messages"] == [{"role": "user", "content": "hello"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_skips_materialization_for_text_only_parts(
    monkeypatch,
):
    provider = _make_provider()
    try:

        async def fail_if_called(_context_query):
            raise AssertionError("materialization should be skipped")

        monkeypatch.setattr(
            provider, "_materialize_context_image_parts", fail_if_called
        )

        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=[
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hello"}],
                }
            ],
        )

        assert payloads["messages"] == [
            {
                "role": "user",
                "content": [{"type": "text", "text": "hello"}],
            }
        ]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_materializes_context_http_image_urls_with_detected_mime(
    monkeypatch, tmp_path
):
    provider = _make_provider()
    try:
        image_path = tmp_path / "quoted-image.png"
        PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_path)

        async def fake_download(url: str, target_path: str) -> None:
            assert url == "https://example.com/quoted.png"
            with open(target_path, "wb") as f:
                f.write(image_path.read_bytes())

        monkeypatch.setattr(
            "astrbot.core.utils.media_utils.download_file",
            fake_download,
        )

        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "look"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "https://example.com/quoted.png",
                            },
                        },
                    ],
                }
            ],
        )

        image_payload = payloads["messages"][0]["content"][1]["image_url"]
        assert image_payload["url"].startswith("data:image/png;base64,")
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_materializes_context_file_uri_image_urls(tmp_path):
    provider = _make_provider()
    try:
        image_path = tmp_path / "quoted-image.png"
        PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_path)

        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "look"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": image_path.as_uri(),
                            },
                        },
                    ],
                }
            ],
        )

        image_payload = payloads["messages"][0]["content"][1]["image_url"]
        assert image_payload["url"].startswith("data:image/png;base64,")
    finally:
        await provider.terminate()


def test_file_uri_to_path_preserves_windows_drive_letter():
    # Compare as Path objects so the assertion is independent of the host
    # path separator convention.
    assert Path(file_uri_to_path("file:///C:/tmp/quoted-image.png")) == Path(
        "C:/tmp/quoted-image.png"
    )


def test_file_uri_to_path_preserves_windows_netloc_drive_letter():
    assert Path(file_uri_to_path("file://C:/tmp/quoted-image.png")) == Path(
        "C:/tmp/quoted-image.png"
    )


def test_file_uri_to_path_preserves_remote_netloc_as_unc_path():
    assert Path(file_uri_to_path("file://server/share/quoted-image.png")) == Path(
        "//server/share/quoted-image.png"
    )


@pytest.mark.asyncio
async def test_resolve_image_part_rejects_invalid_local_file(tmp_path):
    provider = _make_provider()
    try:
        invalid_file = tmp_path / "not-image.txt"
        invalid_file.write_text("not an image")

        assert await provider._resolve_image_part(str(invalid_file)) is None
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_resolve_image_part_rejects_invalid_file_uri(tmp_path):
    provider = _make_provider()
    try:
        invalid_file = tmp_path / "not-image.txt"
        invalid_file.write_text("not an image")

        assert await provider._resolve_image_part(invalid_file.as_uri()) is None
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_image_ref_to_data_url_mode_controls_invalid_file_behavior(tmp_path):
    provider = _make_provider()
    try:
        invalid_file = tmp_path / "not-image.txt"
        invalid_file.write_text("not an image")

        assert (
            await provider._image_ref_to_data_url(str(invalid_file), mode="safe")
            is None
        )
        with pytest.raises(ValueError, match="Invalid image file"):
            await provider._image_ref_to_data_url(str(invalid_file), mode="strict")
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_materialize_context_image_parts_returns_new_messages(monkeypatch):
    provider = _make_provider()
    try:
        context_query = [
            {
                "role": "user",
                "metadata": {"source": "quoted"},
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "https://example.com/quoted.png",
                            "detail": "high",
                        },
                    },
                ],
            },
            {"role": "assistant", "content": "plain text"},
        ]

        async def fake_resolve(image_url: str, *, image_detail: str | None = None):
            assert image_url == "https://example.com/quoted.png"
            assert image_detail == "high"
            return {
                "type": "image_url",
                "image_url": {
                    "url": "data:image/png;base64,abcd",
                    "detail": "high",
                },
            }

        monkeypatch.setattr(provider, "_resolve_image_part", fake_resolve)

        materialized = await provider._materialize_context_image_parts(context_query)

        assert materialized is not context_query
        assert materialized[0] is not context_query[0]
        assert materialized[0]["metadata"] is context_query[0]["metadata"]
        assert materialized[0]["content"][0] is context_query[0]["content"][0]
        assert (
            materialized[0]["content"][1]["image_url"]["url"]
            == "data:image/png;base64,abcd"
        )
        assert (
            context_query[0]["content"][1]["image_url"]["url"]
            == "https://example.com/quoted.png"
        )
        assert materialized[1] is not context_query[1]
        assert materialized[1]["content"] == "plain text"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_encode_image_bs64_missing_file_raises(tmp_path):
    provider = _make_provider()
    try:
        missing_path = tmp_path / "missing-image.png"
        with pytest.raises(FileNotFoundError):
            await provider.encode_image_bs64(str(missing_path))
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_encode_image_bs64_invalid_file_raises(tmp_path):
    provider = _make_provider()
    try:
        invalid_file = tmp_path / "not-image.txt"
        invalid_file.write_text("not an image")

        with pytest.raises(ValueError, match="Invalid image file"):
            await provider.encode_image_bs64(str(invalid_file))
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_encode_image_bs64_supports_base64_scheme():
    provider = _make_provider()
    try:
        image_data = await provider.encode_image_bs64("base64://abcd")

        assert image_data == "data:image/jpeg;base64,abcd"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_encode_image_bs64_supports_file_uri(tmp_path):
    provider = _make_provider()
    try:
        image_path = tmp_path / "quoted-image.png"
        PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_path)

        image_data = await provider.encode_image_bs64(image_path.as_uri())

        assert image_data.startswith("data:image/png;base64,")
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_resolve_image_part_supports_base64_scheme():
    provider = _make_provider()
    try:
        assert await provider._resolve_image_part("base64://abcd") == {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64,abcd"},
        }
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_resolve_image_part_preserves_base64_png_mime_type():
    provider = _make_provider()
    try:
        image_buffer = BytesIO()
        PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(
            image_buffer,
            format="PNG",
        )
        image_base64 = base64.b64encode(image_buffer.getvalue()).decode("ascii")

        image_part = await provider._resolve_image_part(f"base64://{image_base64}")

        assert image_part == {
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{image_base64}"},
        }
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_materializes_context_localhost_file_uri_image_urls(
    tmp_path,
):
    provider = _make_provider()
    try:
        image_path = tmp_path / "quoted-image.png"
        PILImage.new("RGBA", (1, 1), (255, 0, 0, 255)).save(image_path)

        localhost_uri = f"file://localhost{image_path.as_posix()}"
        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "look"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": localhost_uri,
                            },
                        },
                    ],
                }
            ],
        )

        image_payload = payloads["messages"][0]["content"][1]["image_url"]
        assert image_payload["url"].startswith("data:image/png;base64,")
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_resolve_audio_part_supports_data_audio_uri(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.utils.media_utils.get_astrbot_temp_path",
        lambda: str(tmp_path),
    )
    provider = _make_provider()
    try:
        audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
        audio_ref = f"data:audio/wav;base64,{base64.b64encode(audio_bytes).decode()}"

        audio_part = await provider._resolve_audio_part(audio_ref)

        assert audio_part == {
            "type": "input_audio",
            "input_audio": {
                "data": base64.b64encode(audio_bytes).decode("utf-8"),
                "format": "wav",
            },
        }
        assert not list(tmp_path.iterdir())
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_resolve_audio_part_supports_base64_scheme(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.utils.media_utils.get_astrbot_temp_path",
        lambda: str(tmp_path),
    )
    provider = _make_provider()
    try:
        audio_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 16
        audio_ref = f"base64://{base64.b64encode(audio_bytes).decode()}"

        audio_part = await provider._resolve_audio_part(audio_ref)

        assert audio_part == {
            "type": "input_audio",
            "input_audio": {
                "data": base64.b64encode(audio_bytes).decode("utf-8"),
                "format": "wav",
            },
        }
        assert not list(tmp_path.iterdir())
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_audio_preprocess_failure_does_not_log_media_ref(monkeypatch):
    provider = _make_provider()
    captured: dict[str, object] = {}

    async def fake_resolve_media_ref_to_base64_data(*args, **kwargs):
        raise ValueError("boom")

    def fake_warning(message, *args, **kwargs):
        captured["message"] = message
        captured["args"] = args

    monkeypatch.setattr(
        openai_source_module,
        "resolve_media_ref_to_base64_data",
        fake_resolve_media_ref_to_base64_data,
    )
    monkeypatch.setattr(openai_source_module.logger, "warning", fake_warning)

    try:
        audio_ref = "data:audio/wav;base64," + "A" * 1000

        assert await provider._resolve_audio_part(audio_ref) is None

        assert captured["message"] == "音频预处理失败，将忽略。错误: %s"
        assert len(captured["args"]) == 1
        assert str(captured["args"][0]) == "boom"
        rendered_log_args = f"{captured['message']} {captured['args']}"
        assert audio_ref not in rendered_log_args
        assert "data:audio" not in rendered_log_args
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_prepare_chat_payload_keeps_original_context_image_when_materialization_fails(
    monkeypatch,
):
    provider = _make_provider()
    try:

        async def fake_resolve_media_ref_to_base64_data(
            media_ref: str,
            *,
            media_type: str,
            strict: bool = False,
        ) -> None:
            assert media_ref == "https://example.com/expired.png"
            assert media_type == "image"
            assert strict is False
            return None

        monkeypatch.setattr(
            openai_source_module,
            "resolve_media_ref_to_base64_data",
            fake_resolve_media_ref_to_base64_data,
        )

        payloads, _ = await provider._prepare_chat_payload(
            prompt=None,
            contexts=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "look"},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "https://example.com/expired.png",
                            },
                        },
                    ],
                }
            ],
        )

        assert payloads["messages"][0]["content"] == [
            {"type": "text", "text": "look"},
            {
                "type": "image_url",
                "image_url": {
                    "url": "https://example.com/expired.png",
                },
            },
        ]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_apply_provider_specific_request_overrides_disables_ollama_thinking():
    provider = _make_provider(
        {
            "provider": "ollama",
            "ollama_disable_thinking": True,
        }
    )
    try:
        extra_body = {
            "reasoning": {"effort": "high"},
            "reasoning_effort": "low",
            "think": True,
            "temperature": 0.2,
        }

        provider._apply_provider_specific_request_overrides(extra_body)

        assert extra_body["reasoning_effort"] == "none"
        assert "reasoning" not in extra_body
        assert "think" not in extra_body
        assert extra_body["temperature"] == 0.2
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_injects_reasoning_effort_none_for_ollama(monkeypatch):
    provider = _make_provider(
        {
            "provider": "ollama",
            "ollama_disable_thinking": True,
            "custom_extra_body": {
                "reasoning": {"effort": "high"},
                "temperature": 0.1,
            },
        }
    )
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "qwen3.5:4b",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        await provider._query(
            payloads={
                "model": "qwen3.5:4b",
                "messages": [{"role": "user", "content": "hello"}],
            },
            tools=None,
        )

        extra_body = captured_kwargs["extra_body"]
        assert extra_body["reasoning_effort"] == "none"
        assert "reasoning" not in extra_body
        assert extra_body["temperature"] == 0.1
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_parse_openai_completion_raises_empty_model_output_error():
    provider = _make_provider()
    try:
        completion = ChatCompletion.model_validate(
            {
                "id": "chatcmpl-empty",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "refusal": None,
                            "tool_calls": None,
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 0,
                    "total_tokens": 1,
                },
            }
        )

        with pytest.raises(EmptyModelOutputError):
            await provider._parse_openai_completion(completion, tools=None)
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_parse_openai_completion_reads_nested_data_choices():
    provider = _make_provider()
    try:
        completion = ChatCompletion.model_construct(
            id=None,
            object="chat.completion",
            created=None,
            model=None,
            choices=None,
            data={
                "id": "gen_test",
                "object": "chat.completion",
                "created": 0,
                "model": "deepseek/deepseek-v4-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "PONG",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 38,
                    "total_tokens": 50,
                },
            },
        )

        response = await provider._parse_openai_completion(completion, tools=None)

        assert response.completion_text == "PONG"
        assert response.id == "gen_test"
        assert response.usage is not None
        assert response.usage.input_other == 12
        assert response.usage.output == 38
    finally:
        await provider.terminate()


def test_normalize_content_keeps_text_when_literal_eval_raises_type_error():
    raw = '[ {{"topic": "a"}} ]'
    assert ProviderOpenAIOfficial._normalize_content(raw) == raw


@pytest.mark.asyncio
async def test_query_stream_extracts_usage_from_empty_choices_chunk(
    monkeypatch, temp_db
):
    monkeypatch.setattr(chat_request, "db_helper", temp_db)
    provider = _make_provider()
    try:
        chunks = [
            ChatCompletionChunk.model_validate(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {
                                "role": "assistant",
                                "content": "ok",
                            },
                            "finish_reason": None,
                        }
                    ],
                }
            ),
            ChatCompletionChunk.model_validate(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {},
                            "finish_reason": "stop",
                        }
                    ],
                }
            ),
            ChatCompletionChunk.model_validate(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [],
                    "usage": {
                        "prompt_tokens": 2550,
                        "completion_tokens": 125,
                        "total_tokens": 2675,
                        "prompt_tokens_details": {
                            "cached_tokens": 2488,
                        },
                    },
                }
            ),
        ]

        async def fake_stream():
            for chunk in chunks:
                yield chunk

        async def fake_create(**kwargs):
            return fake_stream()

        monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)

        responses = [
            response
            async for response in provider._query_stream(
                payloads={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "hello"}],
                },
                tools=None,
            )
        ]

        final_response = responses[-1]
        assert final_response.completion_text == "ok"
        assert final_response.usage is not None
        assert final_response.usage.input_other == 62
        assert final_response.usage.input_cached == 2488
        assert final_response.usage.output == 125

        async with aclosing(provider.text_chat_stream(prompt="hello")) as stream:
            assert (await anext(stream)).is_chunk

        await temp_db.chat_usage_writer.flush()
        async with temp_db.get_db() as session:
            rows = (
                (
                    await session.execute(
                        select(ChatRequestStat).order_by(ChatRequestStat.id)
                    )
                )
                .scalars()
                .all()
            )
        assert [(row.status, row.token_output) for row in rows] == [
            ("completed", 125),
            ("aborted", None),
        ]
        assert rows[0].token_input_other == 62
        assert rows[0].time_to_first_token is not None
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_stream_ends_with_final_response_when_output_is_cut_off(
    monkeypatch,
):
    """Cut-off streams (including null-delta terminals) emit a final response or raise."""
    provider = _make_provider()

    async def run(frames, *, tools=None) -> list[LLMResponse]:
        async def fake_stream():
            for delta, finish in frames:
                chunk = ChatCompletionChunk.model_validate(
                    {
                        "id": "chatcmpl-stream",
                        "object": "chat.completion.chunk",
                        "created": 0,
                        "model": "gpt-4o-mini",
                        "choices": [
                            {"index": 0, "delta": delta or {}, "finish_reason": finish}
                        ],
                    }
                )
                if delta is None:
                    chunk.choices[0].delta = None
                yield chunk

        async def fake_create(**_):
            return fake_stream()

        monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
        return [
            r
            async for r in provider._query_stream(
                payloads={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "hi"}],
                },
                tools=tools,
            )
        ]

    try:
        # A length cut-off with a truncated tool call surfaces finish_reason and error.
        truncated = await run(
            [
                ({"role": "assistant", "content": "partial answer"}, None),
                (
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c1",
                                "type": "function",
                                "function": {"name": "fn", "arguments": '{"k":'},
                            }
                        ]
                    },
                    None,
                ),
                (None, "length"),
            ],
            tools=ToolSet(),
        )
        assert not truncated[-1].is_chunk
        assert truncated[-1].finish_reason == "length"
        assert truncated[-1].tools_call_args == [{}]
        assert "Invalid JSON arguments" in truncated[-1].tools_call_errors["c1"]

        # A text-only length cut-off still ends with a final response.
        res = await run(
            [
                ({"role": "assistant", "content": "partial answer"}, None),
                (None, "length"),
            ],
            tools=ToolSet(),
        )
        assert not res[-1].is_chunk and res[-1].completion_text == "partial answer"
        assert not res[-1].tools_call_name

        with pytest.raises(Exception, match="内容安全过滤"):
            await run(
                [
                    ({"role": "assistant", "content": "bad"}, None),
                    (None, "content_filter"),
                ]
            )

        with pytest.raises(EmptyModelOutputError):
            await run([({"role": "assistant", "content": "   "}, None), ({}, "stop")])
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_stream_normalizes_tool_call_identity_and_index(monkeypatch):
    """A repeated tool identity with a sparse or omitted index stays one call.

    The SDK concatenates repeated string fields and uses the incoming index as a
    list position. One call is therefore sent with a replayed identity, a sparse
    starting index, and continuation frames that omit the index.
    """
    provider = _make_provider()
    tool_set = ToolSet(
        [
            FunctionTool(
                name="read",
                description="Read a file.",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            )
        ]
    )

    def chunk(delta: dict, finish_reason: str | None = None) -> ChatCompletionChunk:
        return ChatCompletionChunk.model_validate(
            {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {"index": 0, "delta": delta, "finish_reason": finish_reason}
                ],
            }
        )

    def lenient_chunk(
        delta: dict, finish_reason: str | None = None
    ) -> ChatCompletionChunk:
        """Build a chunk the way the SDK parses streamed JSON, without validation.

        A gateway that omits `index` (the case behind AstrBotDevs/AstrBot#6661)
        reaches the provider as `index=None`; `model_validate` would reject it before
        the provider could see it.
        """
        return construct_type(
            type_=ChatCompletionChunk,
            value={
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {"index": 0, "delta": delta, "finish_reason": finish_reason}
                ],
            },
        )

    async def run(chunks: list[ChatCompletionChunk]) -> LLMResponse:
        async def fake_stream():
            for item in chunks:
                yield item

        async def fake_create(**kwargs):
            return fake_stream()

        monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
        responses = [
            response
            async for response in provider._query_stream(
                payloads={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "hello"}],
                },
                tools=tool_set,
            )
        ]
        return responses[-1]

    try:
        # Repeated identity, a sparse starting index, and continuation frames
        # without an index all belong to one call.
        repeated = await run(
            [
                chunk(
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "index": 1,
                                "id": "call_a",
                                "type": "function",
                                "function": {"name": "read", "arguments": '{"pa'},
                            }
                        ],
                    }
                ),
                lenient_chunk(
                    {
                        "tool_calls": [
                            {
                                "id": "call_a",
                                "type": "function",
                                "function": {
                                    "name": "read",
                                    "arguments": 'th": "x"}',
                                },
                            }
                        ]
                    }
                ),
                lenient_chunk({"tool_calls": [{"function": {"arguments": ""}}]}),
                chunk({}, "tool_calls"),
            ]
        )
        assert repeated.tools_call_name == ["read"]
        assert repeated.tools_call_ids == ["call_a"]
        assert repeated.tools_call_args == [{"path": "x"}]

    finally:
        await provider.terminate()


def test_sanitize_assistant_messages_renames_reused_ids_across_rounds():
    def call(call_id):
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": "search", "arguments": "{}"},
        }

    payloads = {
        "messages": [
            {"role": "assistant", "tool_calls": [call("search")]},
            {"role": "tool", "tool_call_id": "search", "content": "first"},
            {"role": "assistant", "tool_calls": [call("search")]},
            {"role": "tool", "tool_call_id": "search", "content": "second"},
            {"role": "assistant", "tool_calls": [call("call_astrbot_2_0")]},
            {"role": "tool", "tool_call_id": "call_astrbot_2_0", "content": "third"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    messages = payloads["messages"]
    first = messages[0]["tool_calls"][0]["id"]
    second = messages[2]["tool_calls"][0]["id"]
    third = messages[4]["tool_calls"][0]["id"]
    assert (first, third) == ("search", "call_astrbot_2_0")
    assert len({first, second, third}) == 3
    assert [messages[i]["tool_call_id"] for i in (1, 3, 5)] == [
        first,
        second,
        third,
    ]
    assert [messages[i]["content"] for i in (1, 3, 5)] == [
        "first",
        "second",
        "third",
    ]
    sanitized = copy.deepcopy(payloads)
    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)
    assert payloads == sanitized


def test_sanitize_assistant_messages_keeps_only_resolved_unambiguous_calls():
    def call(call_id, argument):
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": "search", "arguments": argument},
        }

    payloads = {
        "messages": [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "tool_calls": [
                    call("duplicate", "first"),
                    call("duplicate", "second"),
                    call("unique", "third"),
                    call("missing", "fourth"),
                ],
            },
            {"role": "tool", "tool_call_id": "duplicate", "content": "ambiguous"},
            {"role": "tool", "tool_call_id": "unique", "content": "known"},
            {"role": "assistant", "content": "done"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": None, "tool_calls": [call("unique", "third")]},
        {"role": "tool", "tool_call_id": "unique", "content": "known"},
        {"role": "assistant", "content": "done"},
    ]


def test_sanitize_assistant_messages_omits_empty_ambiguous_batch():
    payloads = {
        "messages": [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "duplicate", "function": {"name": "first"}},
                    {"id": "duplicate", "function": {"name": "second"}},
                ],
            },
            {"role": "tool", "tool_call_id": "duplicate", "content": "ambiguous"},
            {"role": "assistant", "content": "done"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "done"},
    ]


def test_sanitize_assistant_messages_does_not_match_results_across_removed_batch():
    payloads = {
        "messages": [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "tool_calls": [{"id": "reused"}]},
            {
                "role": "assistant",
                "tool_calls": [{"id": "reused"}, {"id": "reused"}],
            },
            {"role": "tool", "tool_call_id": "reused", "content": "ambiguous"},
            {"role": "assistant", "content": "done"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "done"},
    ]


def test_sanitize_assistant_messages_removes_orphaned_tool_messages():
    payloads = {
        "messages": [
            {"role": "user", "content": "hello"},
            {
                "role": "tool",
                "tool_call_id": "missing_call",
                "content": "stale result",
            },
            {"role": "user", "content": "continue"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "hello"},
        {"role": "user", "content": "continue"},
    ]


def test_sanitize_assistant_messages_keeps_valid_tool_messages_only():
    payloads = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_00",
                        "type": "function",
                        "function": {"name": "search", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_00", "content": "one"},
            {
                "role": "tool",
                "tool_call_id": "",
                "content": "empty id should not be valid",
            },
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_00",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_00", "content": "one"},
    ]


def test_sanitize_assistant_messages_removes_stale_duplicate_tool_message():
    payloads = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_00",
                        "type": "function",
                        "function": {"name": "search", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_00", "content": "one"},
            {
                "role": "tool",
                "tool_call_id": "call_00",
                "content": "stale duplicate",
            },
            {"role": "assistant", "content": "done"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_00",
                    "type": "function",
                    "function": {"name": "search", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_00", "content": "one"},
        {"role": "assistant", "content": "done"},
    ]


def test_sanitize_assistant_messages_resets_tool_ids_after_non_tool_message():
    payloads = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_00",
                        "type": "function",
                        "function": {"name": "search", "arguments": "{}"},
                    }
                ],
            },
            {"role": "user", "content": "new turn"},
            {
                "role": "tool",
                "tool_call_id": "call_00",
                "content": "stale late result",
            },
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "new turn"},
    ]


def test_sanitize_assistant_messages_removes_malformed_tool_calls():
    valid_call = {
        "id": "call_ok",
        "type": "function",
        "function": {"name": "search", "arguments": "{}"},
    }
    payloads = {
        "messages": [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    "not-a-dict",
                    {"type": "function", "function": {"name": "no_id"}},
                    {"id": "", "type": "function", "function": {"name": "empty_id"}},
                    {"id": 123, "type": "function", "function": {"name": "int_id"}},
                ],
            },
            {
                "role": "assistant",
                "content": "checking",
                "tool_calls": [
                    "bad-entry",
                    {"type": "function", "function": {"name": "missing_id"}},
                    valid_call,
                ],
            },
            {"role": "tool", "tool_call_id": "call_ok", "content": "result"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": "checking",
            "tool_calls": [valid_call],
        },
        {"role": "tool", "tool_call_id": "call_ok", "content": "result"},
    ]


def test_sanitize_assistant_messages_rejects_delayed_result_for_reused_unanswered_id():
    def call(call_id: str, name: str = "search") -> dict:
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": "{}"},
        }

    payloads = {
        "messages": [
            {"role": "user", "content": "first"},
            {"role": "assistant", "tool_calls": [call("search")]},
            {"role": "user", "content": "retry"},
            {
                "role": "assistant",
                "tool_calls": [call("search"), call("lookup", "lookup")],
            },
            {"role": "tool", "tool_call_id": "search", "content": "delayed old result"},
            {"role": "tool", "tool_call_id": "lookup", "content": "fresh lookup"},
            {"role": "assistant", "content": "done"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "user", "content": "first"},
        {"role": "user", "content": "retry"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [call("lookup", "lookup")],
        },
        {"role": "tool", "tool_call_id": "lookup", "content": "fresh lookup"},
        {"role": "assistant", "content": "done"},
    ]


def test_sanitize_assistant_messages_avoids_orphan_tool_call_id_collision():
    def call(call_id: str) -> dict:
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": "search", "arguments": "{}"},
        }

    payloads = {
        "messages": [
            {"role": "assistant", "tool_calls": [call("search")]},
            {"role": "tool", "tool_call_id": "search", "content": "first"},
            {"role": "assistant", "tool_calls": [call("search")]},
            {"role": "tool", "tool_call_id": "call_astrbot_2_0", "content": "orphan"},
            {"role": "tool", "tool_call_id": "search", "content": "second"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    messages = payloads["messages"]
    assert len(messages) == 4
    second_call_id = messages[2]["tool_calls"][0]["id"]
    assert second_call_id != "search"
    assert second_call_id != "call_astrbot_2_0"
    assert messages[3] == {
        "role": "tool",
        "tool_call_id": second_call_id,
        "content": "second",
    }


def test_sanitize_assistant_messages_keeps_prior_valid_round_before_later_ambiguous_batch():
    def call(call_id: str) -> dict:
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": "search", "arguments": "{}"},
        }

    payloads = {
        "messages": [
            {"role": "assistant", "tool_calls": [call("dup")]},
            {"role": "tool", "tool_call_id": "dup", "content": "valid earlier"},
            {"role": "assistant", "tool_calls": [call("dup"), call("dup")]},
            {"role": "assistant", "tool_calls": [call("dup")]},
            {"role": "tool", "tool_call_id": "dup", "content": "ambiguous delayed"},
            {"role": "assistant", "content": "done"},
        ]
    }

    ProviderOpenAIOfficial._sanitize_assistant_messages(payloads)

    assert payloads["messages"] == [
        {"role": "assistant", "content": None, "tool_calls": [call("dup")]},
        {"role": "tool", "tool_call_id": "dup", "content": "valid earlier"},
        {"role": "assistant", "content": "done"},
    ]


@pytest.mark.asyncio
async def test_query_filters_empty_assistant_message_without_tool_calls(monkeypatch):
    """Test that empty assistant messages without tool_calls are filtered out."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": ""},  # Should be filtered
                {"role": "user", "content": "world"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        # The empty assistant message should be filtered out
        messages = captured_kwargs["messages"]
        assert len(messages) == 2
        assert messages[0] == {"role": "user", "content": "hello"}
        assert messages[1] == {"role": "user", "content": "world"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_filters_null_content_assistant_message_without_tool_calls(
    monkeypatch,
):
    """Test that assistant messages with null content and no tool_calls are filtered."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": None},  # Should be filtered
                {"role": "user", "content": "world"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        # The null content assistant message should be filtered out
        messages = captured_kwargs["messages"]
        assert len(messages) == 2
        assert messages[0] == {"role": "user", "content": "hello"}
        assert messages[1] == {"role": "user", "content": "world"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_converts_empty_content_to_none_with_tool_calls(monkeypatch):
    """Test that empty content with tool_calls is converted to None (OpenAI spec)."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "user", "content": "hello"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-123",
                            "type": "function",
                            "function": {"name": "test", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call-123", "content": "result"},
                {"role": "user", "content": "world"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        # The assistant message with tool_calls should be kept but content set to None
        messages = captured_kwargs["messages"]
        assert len(messages) == 4
        assert messages[1]["role"] == "assistant"
        assert messages[1]["content"] is None
        assert messages[1]["tool_calls"] is not None
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_keeps_valid_assistant_message_with_content(monkeypatch):
    """Test that valid assistant messages with content are kept."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "response"},
                {"role": "user", "content": "world"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        # All messages should be kept
        messages = captured_kwargs["messages"]
        assert len(messages) == 3
        assert messages[1] == {"role": "assistant", "content": "response"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_keeps_assistant_message_with_tool_calls_and_none_content(
    monkeypatch,
):
    """Test that assistant messages with tool_calls and None content are kept."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "user", "content": "hello"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call-123",
                            "type": "function",
                            "function": {"name": "test", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call-123", "content": "result"},
                {"role": "user", "content": "world"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        # The assistant message with tool_calls should be kept
        messages = captured_kwargs["messages"]
        assert len(messages) == 4
        assert messages[1]["role"] == "assistant"
        assert messages[1]["content"] is None
        assert messages[1]["tool_calls"] is not None
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_does_not_filter_user_or_system_messages(monkeypatch):
    """Test that user and system messages are not affected by the filter."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return ChatCompletion.model_validate(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "gpt-4o-mini",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "ok",
                            },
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": ""},  # Empty system message
                {"role": "user", "content": ""},  # Empty user message
                {"role": "assistant", "content": ""},  # Should be filtered
                {"role": "user", "content": "hello"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        # Only assistant message should be filtered
        messages = captured_kwargs["messages"]
        assert len(messages) == 3
        assert messages[0] == {"role": "system", "content": ""}
        assert messages[1] == {"role": "user", "content": ""}
        assert messages[2] == {"role": "user", "content": "hello"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_stream_filters_empty_assistant_message(monkeypatch):
    """Regression for #7721: streaming path must also filter empty assistant messages.

    Previously only ``_query`` sanitized the payload; ``_query_stream`` forwarded
    the raw history and strict providers (e.g. DeepSeek Reasoner) returned 400 on
    the next turn after a tool call whose assistant entry had reasoning only.
    """
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_stream():
            yield ChatCompletionChunk.model_validate(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": "deepseek-reasoner",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop",
                        }
                    ],
                }
            )

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
            return fake_stream()

        monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)

        payloads = {
            "model": "deepseek-reasoner",
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": ""},  # should be filtered
                {"role": "user", "content": "world"},
            ],
        }

        async for _ in provider._query_stream(payloads=payloads, tools=None):
            pass

        messages = captured_kwargs["messages"]
        assert len(messages) == 2
        assert messages[0] == {"role": "user", "content": "hello"}
        assert messages[1] == {"role": "user", "content": "world"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_query_filters_empty_list_content_assistant_message(monkeypatch):
    """Empty-list content (``content == []``) must also be filtered, not just ``""`` / ``None``."""
    provider = _make_provider()
    try:
        captured_kwargs = {}

        async def fake_create(**kwargs):
            captured_kwargs.update(kwargs)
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

        payloads = {
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": []},  # should be filtered
                {"role": "user", "content": "again"},
            ],
        }

        await provider._query(payloads=payloads, tools=None)

        messages = captured_kwargs["messages"]
        assert len(messages) == 2
        assert messages[0] == {"role": "user", "content": "hi"}
        assert messages[1] == {"role": "user", "content": "again"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_query_unwraps_double_wrapped_extra_body_on_wire(streaming):
    import json

    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.read()))
        if streaming:
            chunk = {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "gemini-3.8-flash",
                "choices": [
                    {"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}
                ],
            }
            sse = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse,
            )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "gemini-3.8-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    raw_custom = {
        "temperature": 0.4,
        "extra_body": {
            "temperature": 0.9,
            "google": {"thinking_config": {"thinking_level": "low"}},
        },
    }
    original_custom = copy.deepcopy(raw_custom)
    provider = _make_provider(
        {
            "provider": "google",
            "model": "gemini-3.8-flash",
            "custom_extra_body": raw_custom,
        }
    )
    provider.client._client._mounts.clear()
    provider.client._client._transport = httpx.MockTransport(handler)
    try:
        payloads = {
            "model": "gemini-3.8-flash",
            "messages": [{"role": "user", "content": "hi"}],
        }
        if streaming:
            chunks = [c async for c in provider._query_stream(payloads, None)]
            assert chunks[-1].completion_text == "ok"
        else:
            resp = await provider._query(payloads, None)
            assert resp.completion_text == "ok"

        assert len(captured) == 1
        wire = captured[0]
        assert "extra_body" not in wire
        assert wire["google"] == {"thinking_config": {"thinking_level": "low"}}
        assert wire["temperature"] == 0.4
        # Original provider_config must remain unmutated.
        assert provider.provider_config["custom_extra_body"] == original_custom
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_unwrap_nested_extra_body_handles_multi_level_and_non_dict():
    provider = _make_provider({"provider": "google"})
    try:
        nested = {
            "extra_body": {
                "a": 1,
                "extra_body": {"a": 2, "b": 3},
            }
        }
        provider._apply_provider_specific_request_overrides(nested)
        assert nested == {"a": 1, "b": 3}

        non_dict = {"extra_body": "literal"}
        provider._apply_provider_specific_request_overrides(non_dict)
        assert non_dict == {"extra_body": "literal"}
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_stamps_and_filters_google_extra_content_without_mutation():
    from types import SimpleNamespace

    provider = _make_provider({"model": "gemini-3.8-flash"})
    non_gemini = _make_provider({"model": "gpt-4o"})
    try:
        origin = provider.get_replay_origin(model="gemini-3.8-flash")
        other_origin = provider.get_replay_origin(model="gemini-2.5-pro")

        completion = SimpleNamespace(
            id="chatcmpl_1",
            usage=None,
            choices=[
                SimpleNamespace(
                    finish_reason="tool_calls",
                    message=SimpleNamespace(
                        content=None,
                        reasoning_content=None,
                        tool_calls=[
                            SimpleNamespace(
                                id="call_1",
                                type="function",
                                function=SimpleNamespace(
                                    name="lookup", arguments='{"q":"a"}'
                                ),
                                extra_content={
                                    "google": {"thought_signature": "c2ln"},
                                    "vendor": "keep",
                                },
                            )
                        ],
                    ),
                )
            ],
        )
        from astrbot.core.agent.tool import ToolSet

        parsed = await provider._parse_openai_completion(
            completion,
            ToolSet(),
            replay_origin=origin,
        )
        assert (
            parsed.tools_call_extra_content["call_1"]["google"]["replay_origin"]
            == origin
        )

        shared_google = {
            "thought_signature": "c2ln",
            "server_parts": [{"text": "srv"}],
            "replay_origin": origin,
        }
        shared_tool_call = {
            "id": "call_1",
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
            "extra_content": {"google": shared_google, "vendor": "keep"},
        }
        other_tool_call = {
            "id": "call_2",
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
            "extra_content": {
                "google": {
                    "thought_signature": "old",
                    "replay_origin": other_origin,
                }
            },
        }
        shared_history = [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [shared_tool_call, other_tool_call],
            }
        ]

        # Non-Gemini target strips google bucket while keeping vendor key and not mutating source.
        non_gemini_payload, _ = await non_gemini._prepare_chat_payload(
            prompt=None, contexts=shared_history, model="gpt-4o"
        )
        assert non_gemini_payload["messages"][0]["tool_calls"][0]["extra_content"] == {
            "vendor": "keep"
        }
        assert "extra_content" not in non_gemini_payload["messages"][0]["tool_calls"][1]
        assert "google" in shared_tool_call["extra_content"]
        assert "replay_origin" in shared_google

        # Matching Gemini target strips internal replay_origin and server_parts on wire,
        # drops mismatched google bucket, and preserves shared history untouched.
        gemini_payload, _ = await provider._prepare_chat_payload(
            prompt=None, contexts=shared_history, model="gemini-3.8-flash"
        )
        assert gemini_payload["messages"][0]["tool_calls"][0]["extra_content"] == {
            "google": {"thought_signature": "c2ln"},
            "vendor": "keep",
        }
        assert "extra_content" not in gemini_payload["messages"][0]["tool_calls"][1]
        assert "replay_origin" in shared_google
        assert "server_parts" in shared_google

        # Nested extra_body.model override must be unwrapped before origin filtering.
        nested_override = {
            "provider": "google",
            "model": "gemini-3.8-flash",
            "custom_extra_body": {"extra_body": {"model": "gpt-4o"}},
        }
        nested_snapshot = copy.deepcopy(nested_override["custom_extra_body"])
        nested_provider = _make_provider(nested_override)
        try:
            nested_payload, _ = await nested_provider._prepare_chat_payload(
                prompt=None, contexts=shared_history, model="gemini-3.8-flash"
            )
            assert nested_payload["messages"][0]["tool_calls"][0]["extra_content"] == {
                "vendor": "keep"
            }
            assert "extra_content" not in nested_payload["messages"][0]["tool_calls"][1]
            assert (
                nested_provider.provider_config["custom_extra_body"] == nested_snapshot
            )
        finally:
            await nested_provider.terminate()
    finally:
        await provider.terminate()
        await non_gemini.terminate()


def _make_tool_completion(finish_reason: str, arguments: str | None) -> ChatCompletion:
    from openai.types.chat.chat_completion import Choice
    from openai.types.chat.chat_completion_message import ChatCompletionMessage
    from openai.types.chat.chat_completion_message_function_tool_call import (
        ChatCompletionMessageFunctionToolCall,
        Function,
    )

    return ChatCompletion.model_construct(
        id="chatcmpl-args",
        object="chat.completion",
        created=0,
        model="gpt-4o-mini",
        choices=[
            Choice.model_construct(
                index=0,
                finish_reason=finish_reason,
                message=ChatCompletionMessage.model_construct(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        ChatCompletionMessageFunctionToolCall.model_construct(
                            id="call_1",
                            type="function",
                            function=Function.model_construct(
                                name="create_support_ticket",
                                arguments=arguments,
                            ),
                        )
                    ],
                ),
            )
        ],
        usage=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("finish_reason", "arguments", "expected_finish", "error_match"),
    [
        ("tool_calls", "null", "tool_calls", None),
        ("tool_calls", "", "tool_calls", None),
        ("tool_calls", None, "tool_calls", None),
        ("length", '{"ok": true}', "length", None),
        ("length", '{"k":', "length", "Invalid JSON arguments"),
        ("tool_calls", '{"k":', "tool_calls", "Invalid JSON arguments"),
        ("tool_calls", "[1, 2]", "tool_calls", "JSON object"),
    ],
)
async def test_openai_tool_call_argument_validation(
    finish_reason, arguments, expected_finish, error_match
):
    provider = _make_provider({"key": ["k1", "k2"]})
    tools = ToolSet(
        [
            FunctionTool(
                name="create_support_ticket",
                description="Create ticket.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    completion = _make_tool_completion(finish_reason, arguments)
    try:
        resp = await provider._parse_openai_completion(completion, tools)
        assert resp.finish_reason == expected_finish
        assert resp.tools_call_args == [
            {} if error_match or arguments in ("null", "", None) else {"ok": True}
        ]
        if error_match is None:
            assert resp.tools_call_errors == {}
        else:
            assert error_match in resp.tools_call_errors["call_1"]
            assert "raw=" not in resp.tools_call_errors["call_1"]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "calls",
    [
        [("call_1", '{"ok": true}'), ("call_1", '{"bad":')],
        [("", '{"bad":')],
    ],
)
async def test_openai_rejects_ambiguous_ids_with_invalid_tool_args(calls):
    from openai.types.chat.chat_completion import Choice
    from openai.types.chat.chat_completion_message import ChatCompletionMessage
    from openai.types.chat.chat_completion_message_function_tool_call import (
        ChatCompletionMessageFunctionToolCall,
        Function,
    )

    provider = _make_provider({"key": ["k1", "k2"]})
    tools = ToolSet(
        [
            FunctionTool(
                name="create_support_ticket",
                description="Create ticket.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    completion = ChatCompletion.model_construct(
        id="chatcmpl-dup",
        object="chat.completion",
        created=0,
        model="gpt-4o-mini",
        choices=[
            Choice.model_construct(
                index=0,
                finish_reason="tool_calls",
                message=ChatCompletionMessage.model_construct(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        ChatCompletionMessageFunctionToolCall.model_construct(
                            id=cid,
                            type="function",
                            function=Function.model_construct(
                                name="create_support_ticket",
                                arguments=args,
                            ),
                        )
                        for cid, args in calls
                    ],
                ),
            )
        ],
        usage=None,
    )
    try:
        with pytest.raises(ToolCallArgumentError, match="empty or duplicate"):
            await provider._parse_openai_completion(completion, tools)
        spaced = ChatCompletion.model_construct(
            id="chatcmpl-spaced",
            object="chat.completion",
            created=0,
            model="gpt-4o-mini",
            choices=[
                Choice.model_construct(
                    index=0,
                    finish_reason="tool_calls",
                    message=ChatCompletionMessage.model_construct(
                        role="assistant",
                        content=None,
                        tool_calls=[
                            ChatCompletionMessageFunctionToolCall.model_construct(
                                id="call_1 ",
                                type="function",
                                function=Function.model_construct(
                                    name="create_support_ticket",
                                    arguments='{"bad":',
                                ),
                            )
                        ],
                    ),
                )
            ],
            usage=None,
        )
        spaced_resp = await provider._parse_openai_completion(spaced, tools)
        assert spaced_resp.tools_call_ids == ["call_1 "]
        assert "Invalid JSON arguments" in spaced_resp.tools_call_errors["call_1 "]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_content_filter_takes_precedence_over_bad_tool_args():
    provider = _make_provider({"key": ["k1", "k2"]})
    tools = ToolSet(
        [
            FunctionTool(
                name="create_support_ticket",
                description="Create ticket.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    try:
        with pytest.raises(Exception, match="内容安全过滤"):
            await provider._parse_openai_completion(
                _make_tool_completion("content_filter", '{"k":'), tools
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("finish_reason", "args_fragment", "expect_error"),
    [
        ("length", '{"path": "unterminated', False),
        (None, '{"path": "x"}', True),
    ],
)
async def test_openai_stream_tool_call_finish_reason_handling(
    monkeypatch, finish_reason, args_fragment, expect_error
):
    provider = _make_provider({"key": ["k1", "k2"]})
    tools = ToolSet(
        [
            FunctionTool(
                name="read",
                description="Read file.",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            )
        ]
    )

    async def fake_stream():
        yield ChatCompletionChunk.model_validate(
            {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "read",
                                        "arguments": args_fragment,
                                    },
                                }
                            ],
                        },
                        "finish_reason": finish_reason,
                    }
                ],
            }
        )

    async def fake_create(**kwargs):
        return fake_stream()

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    try:
        if expect_error:
            with pytest.raises(ToolCallArgumentError, match="without finish_reason"):
                async for _ in provider._query_stream(
                    payloads={
                        "model": "gpt-4o-mini",
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                    tools=tools,
                ):
                    pass
        else:
            responses = [
                resp
                async for resp in provider._query_stream(
                    payloads={
                        "model": "gpt-4o-mini",
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                    tools=tools,
                )
            ]
            final = responses[-1]
            assert final.finish_reason == "length"
            assert final.tools_call_args == [{}]
            assert "Invalid JSON arguments" in final.tools_call_errors["call_1"]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "err",
    [
        ToolCallArgumentError(
            "OpenAI tool call 'create_support_ticket_429' has invalid JSON arguments"
        ),
        EmptyModelOutputError("empty"),
    ],
)
async def test_openai_handle_api_error_reraises_parser_errors(err):
    provider = _make_provider({"key": ["k1", "k2"]})
    tools = ToolSet(
        [
            FunctionTool(
                name="create_support_ticket",
                description="Create ticket.",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )
    try:
        with pytest.raises(type(err)):
            await provider._handle_api_error(
                err, {"tools": [{}]}, [], tools, "k1", ["k1", "k2"], 0, 3
            )
    finally:
        await provider.terminate()

@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True], ids=["standard", "stream"])
@pytest.mark.parametrize(
    ("base_model", "call_model", "custom_extra_body", "expected_cache"),
    [
        ("anthropic/claude-sonnet-4", None, None, {"type": "ephemeral"}),
        ("openai/gpt-4o", "anthropic/claude-sonnet-4", None, {"type": "ephemeral"}),
        (
            "openai/gpt-4o",
            None,
            {"extra_body": {"model": "anthropic/claude-sonnet-4"}},
            {"type": "ephemeral"},
        ),
        ("openai/gpt-4o", None, None, None),
        (
            "anthropic/claude-sonnet-4",
            None,
            {"cache_control": {"type": "ephemeral", "ttl": "1h"}},
            {"type": "ephemeral", "ttl": "1h"},
        ),
        ("anthropic/claude-sonnet-4", None, {"cache_control": None}, None),
    ],
)
async def test_openrouter_anthropic_cache_control_overrides(
    monkeypatch, streaming, base_model, call_model, custom_extra_body, expected_cache
):
    from astrbot.core.provider.sources.openrouter_source import ProviderOpenRouter

    cfg = {
        "id": "or-test",
        "type": "openrouter_chat_completion",
        "model": base_model,
        "key": ["sk-or"],
        "api_base": "https://openrouter.ai/api/v1",
    }
    if custom_extra_body is not None:
        cfg["custom_extra_body"] = copy.deepcopy(custom_extra_body)
    provider = ProviderOpenRouter(cfg, {})
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        base = {"id": "or-1", "created": 0, "model": kwargs["model"]}
        if streaming:
            async def _stream():
                yield ChatCompletionChunk.model_validate(
                    {
                        **base,
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "ok"},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                )

            return _stream()
        return ChatCompletion.model_validate(
            {
                **base,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
            }
        )

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    payloads = {
        "model": call_model or base_model,
        "messages": [{"role": "user", "content": "hi"}],
    }
    try:
        if streaming:
            results = [r async for r in provider._query_stream(payloads, None)]
            assert results[-1].completion_text == "ok"
        else:
            result = await provider._query(payloads, None)
            assert result.completion_text == "ok"
    finally:
        await provider.terminate()

    extra_body = captured.get("extra_body", {})
    if expected_cache is None:
        assert "cache_control" not in extra_body
    else:
        assert extra_body.get("cache_control") == expected_cache


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured_key", "expected_key"),
    [
        (None, "reasoning_content"),
        ("   ", "reasoning_content"),
        ("  reasoning  ", "reasoning"),
        (123, "reasoning_content"),
        ("content", "reasoning_content"),
        ("__class__", "reasoning_content"),
    ],
)
async def test_openai_reasoning_key_resolution(configured_key, expected_key):
    overrides = {} if configured_key is None else {"reasoning_key": configured_key}
    provider = _make_provider(overrides)
    try:
        assert provider.reasoning_key == expected_key
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_subclass_reasoning_key_defaults_and_overrides():
    from astrbot.core.provider.sources.openrouter_source import ProviderOpenRouter

    groq_default = _make_groq_provider()
    groq_custom = _make_groq_provider({"reasoning_key": "custom_thought"})
    or_default = ProviderOpenRouter(
        {
            "id": "or-default",
            "type": "openrouter_chat_completion",
            "model": "test-model",
            "key": ["sk-or"],
            "api_base": "https://openrouter.ai/api/v1",
        },
        {},
    )
    or_custom = ProviderOpenRouter(
        {
            "id": "or-custom",
            "type": "openrouter_chat_completion",
            "model": "test-model",
            "key": ["sk-or"],
            "api_base": "https://openrouter.ai/api/v1",
            "reasoning_key": "thought_text",
        },
        {},
    )
    try:
        assert groq_default.reasoning_key == "reasoning"
        assert groq_custom.reasoning_key == "custom_thought"
        assert or_default.reasoning_key == "reasoning"
        assert or_custom.reasoning_key == "thought_text"
    finally:
        await groq_default.terminate()
        await groq_custom.terminate()
        await or_default.terminate()
        await or_custom.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reasoning_key", "content", "message_extra", "expected_reasoning"),
    [
        ("reasoning", "answer", {"reasoning": "ollama thought"}, "ollama thought"),
        (
            "reasoning-content",
            "answer",
            {"reasoning-content": "hyphen thought"},
            "hyphen thought",
        ),
        ("model_dump", "answer", {"reasoning": "ignored"}, None),
        ("model_fields_set", "answer", {"reasoning": "ignored"}, None),
        (
            "reasoning",
            "<think>inline</think>answer",
            {"reasoning": None},
            "inline",
        ),
    ],
)
async def test_openai_parse_completion_uses_configured_reasoning_key(
    reasoning_key, content, message_extra, expected_reasoning
):
    provider = _make_provider({"reasoning_key": reasoning_key})
    try:
        completion = ChatCompletion.model_validate(
            {
                "id": "rk-nonstream",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": content,
                            **message_extra,
                        },
                    }
                ],
            }
        )
        response = await provider._parse_openai_completion(completion, None)
        assert response.completion_text == "answer"
        assert response.reasoning_content == expected_reasoning
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_query_stream_uses_configured_reasoning_key(monkeypatch):
    provider = _make_provider({"reasoning_key": "reasoning"})

    async def fake_create(**kwargs):
        base = {"id": "rk-stream", "created": 0, "model": kwargs["model"]}

        async def _stream():
            yield ChatCompletionChunk.model_validate(
                {
                    **base,
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"role": "assistant", "reasoning": "step 1 "},
                        }
                    ],
                }
            )
            yield ChatCompletionChunk.model_validate(
                {
                    **base,
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"reasoning": "step 2"},
                        }
                    ],
                }
            )
            yield ChatCompletionChunk.model_validate(
                {
                    **base,
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "delta": {"content": "done"},
                        }
                    ],
                }
            )

        return _stream()

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    chunk_reasoning: list[str] = []
    final_response: LLMResponse | None = None
    try:
        async for r in provider._query_stream(
            {
                "model": "test-model",
                "messages": [{"role": "user", "content": "hi"}],
            },
            None,
        ):
            if r.is_chunk and r.reasoning_content:
                chunk_reasoning.append(r.reasoning_content)
            elif not r.is_chunk:
                final_response = r
    finally:
        await provider.terminate()

    assert chunk_reasoning == ["step 1 ", "step 2"]
    assert final_response is not None
    assert final_response.completion_text == "done"
    assert final_response.reasoning_content == "step 1 step 2"


@pytest.mark.asyncio
async def test_openai_reasoning_key_history_replay_and_sanitization(monkeypatch):
    provider = _make_provider({"reasoning_key": "reasoning"})
    groq = _make_groq_provider({"reasoning_key": "custom_thought"})
    captured_messages: list[list[dict]] = []

    async def fake_create(**kwargs):
        captured_messages.append(copy.deepcopy(kwargs["messages"]))
        base = {"id": "rk-replay", "created": 0, "model": kwargs["model"]}
        if kwargs.get("stream"):

            async def _stream():
                yield ChatCompletionChunk.model_validate(
                    {
                        **base,
                        "object": "chat.completion.chunk",
                        "choices": [
                            {
                                "index": 0,
                                "finish_reason": "stop",
                                "delta": {"content": "ok"},
                            }
                        ],
                    }
                )

            return _stream()
        return ChatCompletion.model_validate(
            {
                **base,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "ok"},
                    }
                ],
            }
        )

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    try:
        payloads = {
            "model": "deepseek-v4",
            "messages": [
                {
                    "role": "assistant",
                    "content": [{"type": "think", "think": "only thought"}],
                },
                {
                    "role": "assistant",
                    "content": "",
                    "reasoning": "pending thought",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "noop", "arguments": "{}"},
                        }
                    ],
                },
                {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": "legacy thought",
                },
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "plain reply"}],
                },
            ],
        }
        provider._finally_convert_payload(payloads)
        assert payloads["messages"][0]["reasoning"] == "only thought"
        assert "reasoning_content" not in payloads["messages"][0]
        assert payloads["messages"][2]["reasoning"] == "legacy thought"
        assert "reasoning_content" not in payloads["messages"][2]
        assert payloads["messages"][3]["reasoning"] == ""
        assert "reasoning_content" not in payloads["messages"][3]

        await provider._query(copy.deepcopy(payloads), None)
        async for _ in provider._query_stream(copy.deepcopy(payloads), None):
            pass

        assert len(captured_messages) == 2
        for sent_messages in captured_messages:
            assert len(sent_messages) == 4
            assert sent_messages[0]["reasoning"] == "only thought"
            assert sent_messages[0]["content"] == ""
            assert sent_messages[1]["reasoning"] == "pending thought"
            assert sent_messages[1]["content"] == ""
            assert "tool_calls" not in sent_messages[1]
            assert sent_messages[2]["reasoning"] == "legacy thought"
            assert "reasoning_content" not in sent_messages[2]
            assert sent_messages[2]["content"] == ""

        standalone_legacy = {
            "messages": [
                {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": "legacy thought",
                }
            ]
        }
        provider._sanitize_assistant_messages(
            standalone_legacy,
            reasoning_key=provider.reasoning_key,
        )
        assert len(standalone_legacy["messages"]) == 1
        assert standalone_legacy["messages"][0]["reasoning_content"] == "legacy thought"
        assert standalone_legacy["messages"][0]["content"] == ""

        groq_payloads = {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "think", "think": "hidden"},
                        {"type": "text", "text": "answer"},
                    ],
                    "reasoning": "stale",
                    "reasoning_content": "stale-legacy",
                }
            ]
        }
        groq._finally_convert_payload(groq_payloads)
        groq_msg = groq_payloads["messages"][0]
        assert "custom_thought" not in groq_msg
        assert "reasoning" not in groq_msg
        assert "reasoning_content" not in groq_msg
    finally:
        await provider.terminate()
        await groq.terminate()


@pytest.mark.asyncio
async def test_reasoning_key_config_metadata_and_templates():
    from astrbot.core.config.default import CONFIG_METADATA_2

    provider_meta = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"]
    item = provider_meta["items"]["reasoning_key"]
    assert item["type"] == "string"
    assert item["description"]
    assert item["hint"]
    templates = provider_meta["config_template"]
    for preset in ("OpenAI Compatible", "Ollama", "LM Studio", "OpenRouter", "Groq"):
        assert templates[preset]["reasoning_key"] == ""

    provider = ProviderOpenAIOfficial(
        {
            **templates["OpenAI Compatible"],
            "id": "tpl-test",
            "model": "test-model",
            "key": ["test-key"],
        },
        {},
    )
    try:
        assert provider.reasoning_key == "reasoning_content"
    finally:
        await provider.terminate()
