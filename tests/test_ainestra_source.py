import json

import httpx
import pytest

from astrbot.core.provider.sources import ainestra_source, request_retry


async def _make_provider(
    transport: httpx.AsyncBaseTransport,
    **overrides,
) -> ainestra_source.ProviderAinestra:
    config = {
        "id": "ainestra-test",
        "provider": "ainestra",
        "type": "ainestra_chat_completion",
        "model": "claude-sonnet-5-6",
        "key": ["", " sk-test-key "],
        **overrides,
    }
    provider = ainestra_source.ProviderAinestra(config, {})
    old_client = provider.client._client
    provider.client._client = httpx.AsyncClient(
        transport=transport,
        headers=old_client.headers,
        event_hooks=old_client.event_hooks,
    )
    await old_client.aclose()
    return provider


@pytest.mark.asyncio
async def test_chat_defaults_and_claude_prompt_cache_control():
    captured_requests: list[httpx.Request] = []
    captured_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": captured_bodies[-1]["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    transport = httpx.MockTransport(handler)
    default_claude = await _make_provider(transport, api_base="   ")
    opt_out_claude = await _make_provider(
        transport,
        key=" sk-scalar-key ",
        custom_extra_body={"cache_control": None},
    )
    non_claude = await _make_provider(
        transport,
        model="gpt-6.3-astra",
        api_base="https://api.ainestracloud.com/openai/v1",
        custom_headers={"x-title": "Custom Bot"},
    )
    try:
        resp = await default_claude.text_chat(prompt="hi")
        await opt_out_claude.text_chat(prompt="hi")
        await non_claude.text_chat(prompt="hi")
    finally:
        await default_claude.terminate()
        await opt_out_claude.terminate()
        await non_claude.terminate()

    assert resp.completion_text == "ok"
    assert (
        str(captured_requests[0].url)
        == "https://api.ainestracloud.com/v1/chat/completions"
    )
    assert captured_requests[0].headers["authorization"] == "Bearer sk-test-key"
    assert captured_requests[0].headers["x-title"] == "AstrBot"
    assert captured_bodies[0].get("cache_control") == {"type": "ephemeral"}

    assert captured_requests[1].headers["authorization"] == "Bearer sk-scalar-key"
    assert "cache_control" not in captured_bodies[1]

    assert (
        str(captured_requests[2].url)
        == "https://api.ainestracloud.com/openai/v1/chat/completions"
    )
    assert captured_requests[2].headers.get_list("x-title") == ["Custom Bot"]
    assert "cache_control" not in captured_bodies[2]


@pytest.mark.asyncio
async def test_get_models_retries_and_filters_non_chat_entries(monkeypatch):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(503, text="temporarily unavailable")
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {
                        "id": "claude-opus-5-6",
                        "support_apis": ["/v1/chat/completions", "/v1/messages"],
                    },
                    {"id": "gpt-6.3-astra", "type": "chat"},
                    {"id": "deepseek-v4.1-flash"},
                    {"id": "deepseek-v4.1-flash"},
                    {
                        "id": "responses-only-model",
                        "support_apis": ["/v1/responses"],
                    },
                    {"id": "kling-v3-pro", "type": "video_generation"},
                    {"id": "gpt-image-2.6-sunburst", "type": "image_generation"},
                    {"id": "text-embedding-3-large", "type": "embedding"},
                ],
            },
        )

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    provider = await _make_provider(
        httpx.MockTransport(handler),
        api_base="https://api.ainestracloud.com/claude/v1",
    )
    try:
        models = await provider.get_models()
    finally:
        await provider.terminate()

    assert models == ["claude-opus-5-6", "deepseek-v4.1-flash", "gpt-6.3-astra"]
    assert len(seen) == 2
    assert str(seen[0].url) == "https://api.ainestracloud.com/claude/v1/models"
    assert seen[0].headers["authorization"] == "Bearer sk-test-key"


@pytest.mark.asyncio
async def test_get_models_surfaces_not_found_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "models not found"}})

    provider = await _make_provider(httpx.MockTransport(handler))
    try:
        with pytest.raises(
            Exception, match="Failed to fetch Ainestra Cloud model list"
        ):
            await provider.get_models()
    finally:
        await provider.terminate()
