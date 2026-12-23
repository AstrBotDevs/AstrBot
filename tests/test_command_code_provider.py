import asyncio
import json
from uuid import UUID

import httpx
import pytest

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.headers import build_conversation_headers
from astrbot.core.provider.sources import chat_request, request_retry
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial

BASE = "https://api.commandcode.ai/provider/v1"
SESSION = "CommandCode-Session-Id"


@pytest.fixture
def mock_gateway(monkeypatch):
    # Keep these transport-only tests independent of the background SQLite writer.
    monkeypatch.setattr(
        chat_request.db_helper.chat_usage_writer, "enqueue", lambda _: None
    )

    def install(handle):
        monkeypatch.setattr(
            ProviderOpenAIOfficial,
            "_create_http_client",
            lambda self, config: httpx.AsyncClient(
                transport=httpx.MockTransport(handle)
            ),
        )

    return install


@pytest.mark.asyncio
async def test_preset_filters_catalog_and_isolates_concurrent_streams(mock_gateway):
    requests = []

    async def handle(request):
        if request.method == "GET":
            assert str(request.url) == f"{BASE}/models"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "chat", "supported_endpoints": ["/chat/completions"]},
                        {"id": "claude", "supported_endpoints": ["/messages"]},
                        {"id": "legacy"},
                    ]
                },
            )
        requests.append(request)
        await asyncio.sleep(0)
        chunk = {
            "id": "c",
            "object": "chat.completion.chunk",
            "model": "chat",
            "created": 1,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
        )

    mock_gateway(handle)
    template = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"][
        "config_template"
    ]["Command Code"]
    provider = ProviderOpenAIOfficial(
        {**template, "model": "chat", "key": ["test"]}, {}
    )

    async def stream(cid):
        return [
            part
            async for part in provider.text_chat_stream(prompt=cid, conversation_id=cid)
        ]

    try:
        assert await provider.get_models() == ["chat", "legacy"]
        await asyncio.gather(stream("one"), stream("two"))
        await stream("one")
    finally:
        await provider.terminate()
    assert len(requests) == 3
    for request in requests:
        assert str(request.url) == f"{BASE}/chat/completions"
        cid = json.loads(request.content)["messages"][-1]["content"]
        assert request.headers.get_list(SESSION) == [cid]


@pytest.mark.asyncio
async def test_existing_compatible_source_reuses_session_on_retry(
    monkeypatch, mock_gateway
):
    seen = []

    def handle(request):
        seen.append(request.headers)
        if len(seen) == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 1,
                "model": "chat",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    mock_gateway(handle)
    provider = ProviderOpenAIOfficial(
        {
            "id": "custom-name",
            "provider": "openai",
            "type": "openai_chat_completion",
            "key": ["test"],
            "api_base": BASE + "/",
            "model": "chat",
            "custom_headers": {"X-Custom": "keep"},
        },
        {},
    )
    try:
        await provider.text_chat(prompt="standalone", request_max_retries=2)
        await provider.text_chat(prompt="next", conversation_id="second")
    finally:
        await provider.terminate()
    assert UUID(seen[0][SESSION]).version == 4
    assert seen[0][SESSION] == seen[1][SESSION]
    assert seen[2][SESSION] == "second"
    assert all(headers["X-Custom"] == "keep" for headers in seen)


def test_session_scope_override_and_non_ascii_ids():
    config = {"api_base": BASE}
    headers = build_conversation_headers("对话", config)
    assert headers[SESSION].isascii()
    assert headers == build_conversation_headers("对话", config)
    assert headers[SESSION] != build_conversation_headers("其他", config)[SESSION]
    override = {**config, "custom_headers": {"commandcode-session-id": "manual"}}
    assert SESSION not in build_conversation_headers("one", override)
    other = {"api_base": "https://api.commandcode.ai.example/provider/v1"}
    assert build_conversation_headers("one", other) == {
        "x-astrbot-conversation-id": "one"
    }
