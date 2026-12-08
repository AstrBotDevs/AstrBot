import logging
from unittest.mock import AsyncMock, MagicMock

import httpx
import openai
import pytest

import astrbot.core.core_lifecycle  # noqa: F401
import astrbot.core.provider.sources.request_retry as request_retry
from astrbot.core.config.runtime import MessageConfig, current_message_config
from astrbot.core.knowledge_base.kb_helper import (
    RateLimiter,
    _repair_and_translate_chunk_with_retry,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.sources.request_retry import retry_provider_request


def _make_503_error() -> openai.InternalServerError:
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(503, request=request)
    return openai.InternalServerError(
        "No available accounts",
        response=response,
        body={"error": {"message": "No available accounts", "type": "api_error"}},
    )


def _make_openai_provider() -> ProviderOpenAIOfficial:
    return ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["test-key"],
        },
        provider_settings={},
    )


@pytest.mark.asyncio
async def test_retry_provider_request_uses_configured_max_retries(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    calls = 0

    async def request():
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("temporary connection failure")

    with pytest.raises(httpx.ConnectError):
        await retry_provider_request(
            "Test",
            request,
            max_attempts=2,
        )

    assert calls == 2

    assert "temporary connection failure" in caplog.text


@pytest.mark.asyncio
async def test_provider_test_does_not_retry_on_retryable_error(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_openai_provider()
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_503_error()

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    token = current_message_config.set(
        MessageConfig(
            umo="test:FriendMessage:1",
            config={"agent": {"config": {"model": {"request_max_retries": 5}}}},  # type: ignore[arg-type]
            context=MagicMock(),
            override_paths=frozenset(),
        )
    )
    try:
        with pytest.raises(openai.InternalServerError):
            await provider.test()
    finally:
        current_message_config.reset(token)
        await provider.terminate()

    assert calls == 1
    assert "retrying" not in caplog.text


@pytest.mark.asyncio
async def test_kb_chunk_repair_does_not_stack_transport_retries(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_openai_provider()
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_503_error()

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    try:
        result = await _repair_and_translate_chunk_with_retry(
            "raw chunk",
            provider,
            RateLimiter(0),
            max_retries=2,
        )
    finally:
        await provider.terminate()

    assert result == ["raw chunk"]
    assert calls == 3


@pytest.mark.asyncio
async def test_chat_request_uses_active_message_config_retry_limit(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_openai_provider()
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_503_error()

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    token = current_message_config.set(
        MessageConfig(
            umo="test:FriendMessage:1",
            config={"agent": {"config": {"model": {"request_max_retries": 2}}}},  # type: ignore[arg-type]
            context=MagicMock(),
            override_paths=frozenset(),
        )
    )
    try:
        with pytest.raises(openai.InternalServerError):
            await provider.text_chat(prompt="hi")
        assert calls == 2

        with pytest.raises(openai.InternalServerError):
            await provider.text_chat(prompt="hi", request_max_retries=1)
        assert calls == 3
    finally:
        current_message_config.reset(token)
        await provider.terminate()


@pytest.mark.asyncio
async def test_retry_budget_long_timeout_multikey_429_and_sdk_no_retry(monkeypatch):
    import asyncio

    import astrbot.core.provider.sources.openai_source as openai_src
    from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
    from astrbot.core.provider.sources.openai_embedding_source import (
        OpenAIEmbeddingProvider,
    )

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    assert request_retry.compute_request_total_timeout(540) == 540.0 and request_retry.compute_request_total_timeout(120) == 180.0
    counts, req = [0, 0], httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    async def slow_timeout():
        counts[0] += 1
        raise openai.APITimeoutError(request=req)
    async def hung():
        counts[1] += 1
        await asyncio.sleep(0.2)
    with pytest.raises(openai.APITimeoutError):
        await retry_provider_request("T", slow_timeout, max_attempts=5, per_attempt_timeout=60.0)
    with pytest.raises(TimeoutError):
        await retry_provider_request("T", hung, max_attempts=5, total_timeout=0.05)
    prov, seen = ProviderOpenAIOfficial({"id": "mk", "type": "openai_chat_completion", "model": "gpt-4o-mini", "key": ["k1", "k2"]}, {}), []
    async def fail_429(**_kw):
        seen.append(prov.client.api_key)
        raise openai.RateLimitError("Error code: 429", response=httpx.Response(429, request=req), body={})
    monkeypatch.setattr(prov.client.chat.completions, "create", fail_429)
    monkeypatch.setattr(openai_src.asyncio, "sleep", AsyncMock(return_value=None))
    with pytest.raises(openai.RateLimitError):
        await prov.text_chat(prompt="hi", request_max_retries=5)
    await prov.terminate()
    emb = OpenAIEmbeddingProvider({"id": "e", "embedding_api_key": "k"}, {})
    gm = ProviderGoogleGenAI({"id": "g", "model": "gemini-4-hydrogen", "key": ["k"], "api_base": "https://generativelanguage.googleapis.com"}, {})
    assert counts == [2, 1] and seen[0] != seen[1] and len(seen) == 6 and emb.client.max_retries == 0 and gm.client._api_client._http_options.retry_options.attempts == 1
    await gm.terminate()
