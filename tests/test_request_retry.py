import logging
from unittest.mock import MagicMock

import httpx
import openai
import pytest

import astrbot.core.core_lifecycle  # noqa: F401
import astrbot.core.provider.sources.openai_source as openai_source_module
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


def _make_status_error(
    status_code: int,
    message: str,
    *,
    code: str | None = None,
    error_type: str = "server_error",
) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(status_code, request=request)
    err_obj: dict[str, str] = {"message": message, "type": error_type}
    if code is not None:
        err_obj["code"] = code
    body = {"error": err_obj}
    if status_code == 429:
        return openai.RateLimitError(message, response=response, body=body)
    return openai.InternalServerError(message, response=response, body=body)


class _DummySDKServerError(Exception):
    def __init__(self, code: int, details: dict):
        super().__init__(f"upstream {code}")
        self.code = code
        self.details = details


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: _make_status_error(500, "当前无可用凭证"),
        lambda: _make_status_error(500, "当前分组 default 下对于模型 demo 无可用渠道"),
        lambda: _make_status_error(500, "当前分组 default 下无可用节点"),
        lambda: _make_status_error(500, "No available credentials for requested model"),
        lambda: _make_status_error(500, "No available channels for model"),
        lambda: _make_status_error(503, "upstream_channel_unavailable"),
        lambda: _make_status_error(503, "no healthy upstream"),
        lambda: _make_status_error(
            429,
            "You exceeded your current quota, please check your plan",
            code="insufficient_quota",
            error_type="insufficient_quota",
        ),
        lambda: httpx.HTTPStatusError(
            "Server error '500 Internal Server Error'",
            request=httpx.Request(
                "POST", "https://api.example.com/v1/chat/completions"
            ),
            response=httpx.Response(
                500,
                request=httpx.Request(
                    "POST", "https://api.example.com/v1/chat/completions"
                ),
                content=b'{"error":{"message":"\\u5f53\\u524d\\u65e0\\u53ef\\u7528\\u51ed\\u8bc1"}}',
            ),
        ),
        lambda: _DummySDKServerError(
            500,
            {"error": {"message": "no_available_channel", "status": "INTERNAL"}},
        ),
    ],
)
async def test_retry_provider_request_fails_fast_on_deterministic_exhaustion(
    monkeypatch, caplog, error_factory
):
    caplog.set_level(logging.WARNING, logger="astrbot")
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    calls = 0

    async def request():
        nonlocal calls
        calls += 1
        raise error_factory()

    with pytest.raises(Exception):
        await retry_provider_request(
            "Test",
            request,
            retry_rate_limits=True,
            max_attempts=3,
        )

    assert calls == 1
    assert "retrying" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: _make_status_error(500, "Internal Server Error"),
        lambda: _make_status_error(502, "Bad Gateway"),
        lambda: _make_status_error(503, "Service temporarily unavailable"),
        lambda: _make_status_error(504, "Gateway Timeout"),
        lambda: _make_status_error(
            429,
            "Rate limit reached, please retry later",
            code="rate_limit_exceeded",
            error_type="rate_limit_error",
        ),
        lambda: httpx.HTTPStatusError(
            "Server error '500 Internal Server Error'",
            request=httpx.Request(
                "POST", "https://api.example.com/v1/chat/completions"
            ),
            response=httpx.Response(
                500,
                request=httpx.Request(
                    "POST", "https://api.example.com/v1/chat/completions"
                ),
                stream=httpx.ByteStream(b"internal error"),
            ),
        ),
    ],
)
async def test_retry_provider_request_still_retries_transient_errors(
    monkeypatch, error_factory
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    calls = 0

    async def request():
        nonlocal calls
        calls += 1
        raise error_factory()

    with pytest.raises(Exception):
        await retry_provider_request(
            "Test",
            request,
            retry_rate_limits=True,
            max_attempts=3,
        )

    assert calls == 3


@pytest.mark.asyncio
async def test_openai_handle_api_error_fails_fast_on_deterministic_429_exhaustion(
    monkeypatch,
):
    sleep_calls: list[float] = []

    async def fake_sleep(delay: float):
        sleep_calls.append(delay)

    monkeypatch.setattr(openai_source_module.asyncio, "sleep", fake_sleep)

    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai-multi-key",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["key-1", "key-2"],
        },
        provider_settings={},
    )
    try:
        err = _make_status_error(
            429,
            "Error code: 429 - You exceeded your current quota",
            code="insufficient_quota",
            error_type="insufficient_quota",
        )
        available_keys = ["key-1", "key-2"]
        with pytest.raises(openai.RateLimitError):
            await provider._handle_api_error(
                err,
                payloads={"messages": [{"role": "user", "content": "hi"}]},
                context_query=[{"role": "user", "content": "hi"}],
                func_tool=None,
                chosen_key="key-1",
                available_api_keys=available_keys,
                retry_cnt=0,
                max_retries=10,
            )

        assert sleep_calls == []
        assert available_keys == ["key-1", "key-2"]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_text_chat_fails_fast_on_deterministic_429_without_key_rotation(
    monkeypatch,
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    sleep_calls: list[float] = []

    async def fake_sleep(delay: float):
        sleep_calls.append(delay)

    monkeypatch.setattr(openai_source_module.asyncio, "sleep", fake_sleep)

    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai-multi-key",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["key-1", "key-2"],
        },
        provider_settings={},
    )
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_status_error(
            429,
            "Error code: 429 - upstream channel unavailable",
            code="upstream_channel_unavailable",
            error_type="rate_limit_error",
        )

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    try:
        with pytest.raises(openai.RateLimitError):
            await provider.text_chat(prompt="hi")
    finally:
        await provider.terminate()

    assert calls == 1
    assert sleep_calls == []


@pytest.mark.asyncio
async def test_openai_handle_api_error_still_rotates_keys_on_transient_429(
    monkeypatch,
):
    sleep_calls: list[float] = []

    async def fake_sleep(delay: float):
        sleep_calls.append(delay)

    monkeypatch.setattr(openai_source_module.asyncio, "sleep", fake_sleep)

    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai-multi-key",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["key-1", "key-2"],
        },
        provider_settings={},
    )
    try:
        err = _make_status_error(
            429,
            "Error code: 429 - Rate limit reached, please retry later",
            code="rate_limit_exceeded",
            error_type="rate_limit_error",
        )
        available_keys = ["key-1", "key-2"]
        success, next_key, remaining_keys, *_rest = await provider._handle_api_error(
            err,
            payloads={"messages": [{"role": "user", "content": "hi"}]},
            context_query=[{"role": "user", "content": "hi"}],
            func_tool=None,
            chosen_key="key-1",
            available_api_keys=available_keys,
            retry_cnt=0,
            max_retries=10,
        )

        assert success is False
        assert next_key == "key-2"
        assert remaining_keys == ["key-2"]
        assert sleep_calls == [1]
    finally:
        await provider.terminate()
