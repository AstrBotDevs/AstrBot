import json

import httpx
import pytest

from astrbot.core.provider.sources import opencode_go_source, request_retry


async def _make_provider(transport: httpx.AsyncBaseTransport, **overrides):
    config = {
        "id": "opencode-go-test",
        "type": "opencode_go_chat_completion",
        "model": "kimi-k3",
        "key": ["key-one"],
        **overrides,
    }
    provider = opencode_go_source.ProviderOpenCodeGo(config, {})
    old_client = provider.client._client
    provider.client._client = httpx.AsyncClient(
        transport=transport,
        headers=old_client.headers,
        event_hooks=old_client.event_hooks,
    )
    await old_client.aclose()
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("api_base", [None, "", "   "])
async def test_chat_and_stream_route_to_go_default_with_conversation_session_header(
    api_base,
):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if json.loads(request.content).get("stream"):
            body = (
                'data: {"id":"c1","object":"chat.completion.chunk","created":0,"model":"kimi-k3",'
                '"choices":[{"index":0,"delta":{"role":"assistant","content":"hi"},"finish_reason":null}]}\n\n'
                'data: {"id":"c1","object":"chat.completion.chunk","created":0,"model":"kimi-k3",'
                '"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(
                200,
                content=body.encode(),
                headers={"content-type": "text/event-stream"},
            )
        return httpx.Response(
            200,
            json={
                "id": "c0",
                "object": "chat.completion",
                "created": 0,
                "model": "kimi-k3",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    provider = await _make_provider(httpx.MockTransport(handler), api_base=api_base)
    try:
        resp = await provider.text_chat(prompt="hi", conversation_id="conv-1")
        assert resp.completion_text == "ok"

        stream = provider.text_chat_stream(prompt="hi", conversation_id="conv-2")
        first = await anext(stream)
        assert first.completion_text == "hi"
        await stream.aclose()
    finally:
        await provider.terminate()

    assert [str(r.url) for r in captured] == [
        "https://opencode.ai/inference/go/openai/v1/chat/completions",
        "https://opencode.ai/inference/go/openai/v1/chat/completions",
    ]
    assert [r.headers["x-opencode-session"] for r in captured] == ["conv-1", "conv-2"]


@pytest.mark.asyncio
async def test_get_models_uses_custom_gateway_retries_and_filters_non_chat(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "kimi-k3", "type": "chat"},
                    {"id": "claude-haiku-5-5", "type": "chat"},
                    {"id": "text-embedding-3-small", "type": "embedding"},
                    {"id": "jev-1.14", "type": "decision"},
                ],
            },
        )

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    provider = await _make_provider(
        httpx.MockTransport(handler),
        api_base="https://proxy.example/prefix/openai/v1",
    )
    try:
        models = await provider.get_models()
    finally:
        await provider.terminate()

    assert models == ["claude-haiku-5-5", "kimi-k3"]
    assert len(seen) == 2
    assert str(seen[0].url) == "https://proxy.example/prefix/v1/models"
    assert seen[0].headers["authorization"] == "Bearer key-one"
    assert seen[0].headers["x-opencode-session"]
