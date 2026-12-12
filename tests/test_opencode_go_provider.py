import httpx
import pytest

from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.sources import (
    openai_source,
    opencode_go_source,
    request_retry,
)


def test_opencode_go_uses_openai_chat_endpoint_without_fixed_model():
    provider = opencode_go_source.ProviderOpenCodeGo(
        {
            "id": "opencode-go-test",
            "type": "opencode_go_chat_completion",
            "key": ["key-one", "key-two"],
        },
        {},
    )
    try:
        assert provider.client.base_url == "https://opencode.ai/inference/go/openai/v1/"
        assert provider.get_model() == ""
    finally:
        import asyncio

        asyncio.run(provider.terminate())


@pytest.mark.asyncio
async def test_get_models_uses_live_go_catalog(monkeypatch):
    provider = opencode_go_source.ProviderOpenCodeGo(
        {
            "id": "opencode-go-test",
            "type": "opencode_go_chat_completion",
            "key": ["key-one"],
        },
        {},
    )
    requests = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "object": "list",
                "data": [
                    {"id": "new-model", "api": {"messages": {"base_url": "ignored"}}},
                    {"id": "another-new-model"},
                ],
            }

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, **kwargs):
            requests.append((url, kwargs))
            return Response()

    client_options = {}

    def make_client(*args, **kwargs):
        client_options.update(kwargs)
        return Client()

    monkeypatch.setattr(
        opencode_go_source,
        "create_proxy_client",
        make_client,
    )
    try:
        assert await provider.get_models() == ["another-new-model", "new-model"]
    finally:
        await provider.terminate()

    assert requests == [
        (
            "https://opencode.ai/inference/go/v1/models",
            {"timeout": 15},
        )
    ]
    assert client_options["headers"]["Authorization"] == "Bearer key-one"
    assert client_options["headers"]["x-opencode-session"]


@pytest.mark.asyncio
async def test_chat_keeps_inherited_key_rotation(monkeypatch):
    provider = opencode_go_source.ProviderOpenCodeGo(
        {
            "id": "opencode-go-test",
            "type": "opencode_go_chat_completion",
            "model": "live-model",
            "key": ["key-one", "key-two"],
        },
        {},
    )
    seen_keys = []

    async def query(*args, **kwargs):
        seen_keys.append(provider.get_current_key())
        if len(seen_keys) == 1:
            raise Exception("429 rate limit")
        return LLMResponse(role="assistant", completion_text="ok")

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    monkeypatch.setattr(openai_source.random, "choice", lambda keys: keys[0])
    monkeypatch.setattr(provider, "_query", query)
    try:
        response = await provider.text_chat(prompt="hello", session_id="session-1")
    finally:
        await provider.terminate()

    assert response.completion_text == "ok"
    assert seen_keys == ["key-one", "key-two"]


@pytest.mark.asyncio
async def test_chat_attaches_session_header(monkeypatch):
    provider = opencode_go_source.ProviderOpenCodeGo(
        {
            "id": "opencode-go-test",
            "type": "opencode_go_chat_completion",
            "model": "live-model",
            "key": ["key-one"],
        },
        {},
    )
    captured_headers = {}

    async def base_text_chat(self, **kwargs):
        request = httpx.Request(
            "POST", "https://opencode.ai/inference/go/openai/v1/chat/completions"
        )
        for hook in self.client._client.event_hooks["request"]:
            await hook(request)
        captured_headers.update(request.headers)
        return LLMResponse(role="assistant", completion_text="ok")

    monkeypatch.setattr(
        opencode_go_source.ProviderOpenAIOfficial,
        "text_chat",
        base_text_chat,
    )
    try:
        await provider.text_chat(prompt="hello", session_id="session-1")
    finally:
        await provider.terminate()

    assert captured_headers["x-opencode-session"] == "session-1"
