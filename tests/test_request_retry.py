import logging
from unittest.mock import MagicMock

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
    log = logging.getLogger("astrbot")
    monkeypatch.setattr(log, "handlers", [*log.handlers, caplog.handler])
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
async def test_retry_provider_request_can_disable_only_rate_limit_retries(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    attempts = 0

    class RateLimitedConnectionError(ConnectionError):
        status_code = 429

    async def request():
        nonlocal attempts
        attempts += 1
        raise RateLimitedConnectionError("rate limited")

    with pytest.raises(RateLimitedConnectionError):
        await retry_provider_request(
            "test-provider",
            request,
            retry_rate_limits=False,
            max_attempts=3,
        )

    assert attempts == 1


@pytest.mark.asyncio
async def test_retry_provider_request_keeps_other_network_retries(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    attempts = 0

    async def request():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionError("temporary network failure")
        return "ok"

    result = await retry_provider_request(
        "test-provider",
        request,
        retry_rate_limits=False,
        max_attempts=3,
    )

    assert result == "ok"
    assert attempts == 3


@pytest.mark.asyncio
async def test_http_status_error_429_is_not_misclassified_as_connection_retry(
    monkeypatch,
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    attempts = 0
    request_obj = httpx.Request("POST", "https://example.test")
    response = httpx.Response(429, request=request_obj)

    async def request():
        nonlocal attempts
        attempts += 1
        raise httpx.HTTPStatusError(
            "rate limited",
            request=request_obj,
            response=response,
        )

    with pytest.raises(httpx.HTTPStatusError):
        await retry_provider_request(
            "test-provider",
            request,
            retry_rate_limits=False,
            max_attempts=3,
        )

    assert attempts == 1
