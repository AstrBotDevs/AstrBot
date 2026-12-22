"""Regression tests for Anthropic/Kimi Code API key rotation.

Previously the adapter built its SDK client once with ``api_keys[0]`` and
``set_key()`` only updated a string attribute, so every remaining key in the
provider config was ignored even after an authentication failure.
"""

import asyncio
from types import SimpleNamespace

import pytest
from anthropic import (
    AuthenticationError,
    BadRequestError,
    PermissionDeniedError,
    RateLimitError,
)
from anthropic import _base_client as anthropic_base_client
from anthropic.types import Message, TextBlock, Usage

import astrbot.core.provider.sources.anthropic_source as anthropic_source
import astrbot.core.provider.sources.kimi_code_source as kimi_code_source
from astrbot.core.provider.entities import LLMResponse

sdk_httpx = getattr(
    anthropic_base_client, "httpx", getattr(anthropic_base_client, "httpx2", None)
)


def _status_error(exc_type, status_code: int):
    request = sdk_httpx.Request("POST", "https://api.anthropic.test/v1/messages")
    response = sdk_httpx.Response(status_code, request=request)
    return exc_type(f"status {status_code}", response=response, body=None)


def _message(text: str = "ok") -> Message:
    return Message(
        id="msg_1",
        content=[TextBlock(text=text, type="text")],
        model="claude-test",
        role="assistant",
        stop_reason="end_turn",
        stop_sequence=None,
        type="message",
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def _make_provider(monkeypatch, behavior, keys=("bad-key", "good-key"), cls=None):
    """Create a provider whose fake SDK clients apply ``behavior(api_key)``."""
    created = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            self.messages = SimpleNamespace(create=self._create)
            created.append(self)

        async def close(self):
            self.closed = True

        async def _create(self, **kwargs):
            result = behavior(self.kwargs["api_key"])
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(anthropic_source, "AsyncAnthropic", FakeClient)
    provider_cls = cls or anthropic_source.ProviderAnthropic
    provider = provider_cls(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": list(keys),
            "api_base": "https://api.anthropic.test",
        },
        provider_settings={},
    )
    return provider, created


@pytest.mark.asyncio
async def test_set_key_rebuilds_client_and_api_key_header(monkeypatch):
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    old_client = provider.client

    provider.set_key("good-key")
    # Let the scheduled close of the replaced client run.
    await asyncio.sleep(0)

    assert provider.chosen_api_key == "good-key"
    assert provider.get_current_key() == "good-key"
    assert provider.client is not old_client
    assert provider.client.kwargs["api_key"] == "good-key"
    assert provider.client.kwargs["default_headers"]["X-Api-Key"] == "good-key"
    assert old_client.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc_type", "status_code"),
    [
        (AuthenticationError, 401),
        (PermissionDeniedError, 403),
        (RateLimitError, 429),
    ],
)
async def test_query_rotates_to_remaining_key_on_key_error(
    monkeypatch, exc_type, status_code
):
    calls = []

    def behavior(key):
        calls.append(key)
        if key == "bad-key":
            return _status_error(exc_type, status_code)
        return _message("recovered")

    provider, _ = _make_provider(monkeypatch, behavior)

    response = await provider._query(
        {"model": "claude-test", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "recovered"
    assert calls == ["bad-key", "good-key"]
    assert provider.chosen_api_key == "good-key"
    assert provider.client.kwargs["api_key"] == "good-key"


@pytest.mark.asyncio
async def test_query_raises_after_every_key_is_rejected(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(AuthenticationError, 401)

    provider, _ = _make_provider(monkeypatch, behavior)

    with pytest.raises(AuthenticationError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["bad-key", "good-key"]


@pytest.mark.asyncio
async def test_query_does_not_rotate_on_non_credential_error(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(BadRequestError, 400)

    provider, _ = _make_provider(monkeypatch, behavior)

    with pytest.raises(BadRequestError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["bad-key"]
    assert provider.chosen_api_key == "bad-key"


@pytest.mark.asyncio
async def test_query_with_single_key_does_not_rebuild_client(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(AuthenticationError, 401)

    provider, _ = _make_provider(monkeypatch, behavior, keys=["only-key"])
    client = provider.client

    with pytest.raises(AuthenticationError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["only-key"]
    assert provider.client is client


@pytest.mark.asyncio
async def test_query_stream_rotates_key_before_first_chunk(monkeypatch):
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    seen = []

    def fake_stream_once(payloads, tools, **kwargs):
        key = provider.chosen_api_key
        seen.append(key)

        async def gen():
            if key == "bad-key":
                raise _status_error(AuthenticationError, 401)
            yield LLMResponse(
                role="assistant", completion_text="recovered", is_chunk=False
            )

        return gen()

    monkeypatch.setattr(provider, "_query_stream_once", fake_stream_once)

    responses = [
        response
        async for response in provider._query_stream(
            {"model": "claude-test", "messages": []}, None
        )
    ]

    assert seen == ["bad-key", "good-key"]
    assert responses[-1].completion_text == "recovered"
    assert provider.chosen_api_key == "good-key"


@pytest.mark.asyncio
async def test_query_stream_never_replays_partial_answer_with_new_key(monkeypatch):
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    seen = []

    def fake_stream_once(payloads, tools, **kwargs):
        seen.append(provider.chosen_api_key)

        async def gen():
            yield LLMResponse(role="assistant", completion_text="part", is_chunk=True)
            raise _status_error(AuthenticationError, 401)

        return gen()

    monkeypatch.setattr(provider, "_query_stream_once", fake_stream_once)

    with pytest.raises(AuthenticationError):
        async for _ in provider._query_stream(
            {"model": "claude-test", "messages": []}, None
        ):
            pass

    assert seen == ["bad-key"]
    assert provider.chosen_api_key == "bad-key"


@pytest.mark.asyncio
async def test_kimi_code_provider_rotates_keys_like_anthropic(monkeypatch):
    """The Kimi Code adapter inherits rotation from the Anthropic adapter."""
    calls = []

    def behavior(key):
        calls.append(key)
        if key == "sk-qq":
            return _status_error(AuthenticationError, 401)
        return _message("recovered")

    provider, _ = _make_provider(
        monkeypatch,
        behavior,
        keys=["sk-qq", "sk-kimi-valid"],
        cls=kimi_code_source.ProviderKimiCode,
    )

    response = await provider._query(
        {"model": "kimi-for-coding", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "recovered"
    assert calls == ["sk-qq", "sk-kimi-valid"]
    assert provider.client.kwargs["default_headers"]["X-Api-Key"] == "sk-kimi-valid"
