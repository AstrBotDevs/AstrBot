import json
from types import SimpleNamespace

import pytest
from openai.types.chat.chat_completion import ChatCompletion
from openai.types.responses import Response

from astrbot.core.agent.tool import ToolSet
from astrbot.core.knowledge_base.kb_helper import (
    RateLimiter,
    _repair_and_translate_chunk_with_retry,
)
from astrbot.core.provider.entities import LLMResponse
from astrbot.core.provider.sources.anthropic_source import ProviderAnthropic
from astrbot.core.provider.sources.openai_responses_source import (
    ProviderOpenAIResponses,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.sources.openrouter_source import ProviderOpenRouter


class _FakeRepairProvider:
    def __init__(self, output: str) -> None:
        self.output = output

    async def text_chat(self, **kwargs) -> LLMResponse:
        return LLMResponse(role="assistant", completion_text=self.output)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        "cleaned text without tags",
        "<repaired_text>cut off before the closing tag",
        "<repaired_text>   </repaired_text>",
        "<repaired_text>kept</repaired_text><repaired_text>cut off",
    ],
    ids=["no-tags", "mid-tag", "empty-tag", "trailing-truncated-tag"],
)
async def test_kb_chunk_repair_keeps_chunk_without_complete_repaired_text(output):
    result = await _repair_and_translate_chunk_with_retry(
        "original chunk",
        _FakeRepairProvider(output),
        RateLimiter(0),
    )

    assert result == ["original chunk"]


@pytest.mark.asyncio
async def test_kb_chunk_repair_still_honors_discard_and_valid_tags():
    discard = await _repair_and_translate_chunk_with_retry(
        "noise",
        _FakeRepairProvider("<discard_chunk />"),
        RateLimiter(0),
    )
    repaired = await _repair_and_translate_chunk_with_retry(
        "raw",
        _FakeRepairProvider(
            "<repaired_text>first</repaired_text><repaired_text>second</repaired_text>"
        ),
        RateLimiter(0),
    )

    assert discard == []
    assert repaired == ["first", "second"]


def _chat_completion(
    *,
    content: str | None,
    finish_reason: str,
    arguments: str | None = None,
) -> ChatCompletion:
    message = {"role": "assistant", "content": content}
    if arguments is not None:
        message["tool_calls"] = [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "weather", "arguments": arguments},
            }
        ]
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": "gpt-test",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    ['{"city":', '{"city": "SZ"}'],
    ids=["malformed-json", "valid-json"],
)
async def test_openai_truncated_tool_call_is_not_returned_for_execution(arguments):
    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-test",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    try:
        completion = _chat_completion(
            content=None,
            finish_reason="length",
            arguments=arguments,
        )
        try:
            response = await provider._parse_openai_completion(
                completion,
                ToolSet(),
            )
        except Exception as exc:
            assert (
                "output token limit" in str(exc).lower()
                or "truncat" in str(exc).lower()
            )
        else:
            assert response.tools_call_name == []
            assert response.tools_call_args == []
            assert response.finish_reason == "length"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_cut_off_reply_keeps_text_and_reports_length():
    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-test",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    try:
        completion = _chat_completion(
            content="partial answer",
            finish_reason="length",
            arguments='{"city":',
        )
        response = await provider._parse_openai_completion(completion, ToolSet())

        assert response.completion_text == "partial answer"
        assert response.tools_call_name == []
        assert response.tools_call_args == []
        assert response.finish_reason == "length"
        assert response.stop_reason == "length"
        assert response.is_truncated is True
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openai_completed_response_carries_finish_reason():
    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-test",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    try:
        completion = _chat_completion(content="done", finish_reason="stop")
        response = await provider._parse_openai_completion(completion, None)

        assert response.finish_reason == "stop"
        assert response.stop_reason == "stop"
        assert response.is_truncated is False
    finally:
        await provider.terminate()


def _responses_api_response(output: list[dict], **overrides) -> Response:
    payload = {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "status": "completed",
        "model": "gpt-test",
        "output": output,
        "usage": {
            "input_tokens": 10,
            "input_tokens_details": {
                "cached_tokens": 0,
                "cache_write_tokens": 0,
            },
            "output_tokens": 4,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": 14,
        },
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    payload.update(overrides)
    return Response.model_validate(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments",
    ['{"city":', '{"city": "SZ"}'],
    ids=["malformed-json", "valid-json"],
)
async def test_responses_truncated_tool_call_is_not_returned_for_execution(arguments):
    provider = ProviderOpenAIResponses(
        provider_config={
            "id": "test-responses",
            "provider": "openai",
            "type": "openai_responses",
            "model": "gpt-test",
            "key": ["test-key"],
            "api_base": "https://api.openai.com/v1",
        },
        provider_settings={},
    )
    try:
        response = _responses_api_response(
            [
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_1",
                    "name": "weather",
                    "arguments": arguments,
                    "status": "incomplete",
                }
            ],
            status="incomplete",
            incomplete_details={"reason": "max_output_tokens"},
        )
        try:
            result = await provider._parse_response(response, ToolSet())
        except Exception as exc:
            assert (
                "output token limit" in str(exc).lower()
                or "truncat" in str(exc).lower()
            )
        else:
            assert result.tools_call_name == []
            assert result.tools_call_args == []
            assert result.finish_reason == "max_output_tokens"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_responses_completed_response_carries_finish_reason():
    provider = ProviderOpenAIResponses(
        provider_config={
            "id": "test-responses",
            "provider": "openai",
            "type": "openai_responses",
            "model": "gpt-test",
            "key": ["test-key"],
            "api_base": "https://api.openai.com/v1",
        },
        provider_settings={},
    )
    try:
        response = _responses_api_response(
            [
                {
                    "type": "message",
                    "id": "msg_1",
                    "status": "completed",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "done",
                            "annotations": [],
                        }
                    ],
                }
            ]
        )
        result = await provider._parse_response(response, None)

        assert result.finish_reason == "completed"
        assert result.stop_reason == "completed"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_openrouter_enables_anthropic_automatic_cache_control(monkeypatch):
    provider = ProviderOpenRouter(
        provider_config={
            "id": "test-openrouter",
            "type": "openrouter_chat_completion",
            "model": "anthropic/claude-sonnet-4",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _chat_completion(content="ok", finish_reason="stop")

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    try:
        await provider._query(
            {
                "model": "anthropic/claude-sonnet-4",
                "messages": [{"role": "user", "content": "hi"}],
            },
            None,
        )
    finally:
        await provider.terminate()

    assert captured["extra_body"]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_openrouter_preserves_explicit_cache_control(monkeypatch):
    explicit = {"type": "ephemeral", "ttl": "1h"}
    provider = ProviderOpenRouter(
        provider_config={
            "id": "test-openrouter",
            "type": "openrouter_chat_completion",
            "model": "anthropic/claude-sonnet-4",
            "key": ["test-key"],
            "custom_extra_body": {"cache_control": explicit},
        },
        provider_settings={},
    )
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _chat_completion(content="ok", finish_reason="stop")

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    try:
        await provider._query(
            {
                "model": "anthropic/claude-sonnet-4",
                "messages": [{"role": "user", "content": "hi"}],
            },
            None,
        )
    finally:
        await provider.terminate()

    assert captured["extra_body"]["cache_control"] == explicit


@pytest.mark.asyncio
async def test_openrouter_does_not_cache_non_anthropic_model(monkeypatch):
    provider = ProviderOpenRouter(
        provider_config={
            "id": "test-openrouter",
            "type": "openrouter_chat_completion",
            "model": "openai/gpt-4o",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    captured: dict = {}

    async def fake_create(**kwargs):
        captured.update(kwargs)
        return _chat_completion(content="ok", finish_reason="stop")

    monkeypatch.setattr(provider.client.chat.completions, "create", fake_create)
    try:
        await provider._query(
            {"model": "openai/gpt-4o", "messages": [{"role": "user", "content": "hi"}]},
            None,
        )
    finally:
        await provider.terminate()

    assert "cache_control" not in captured["extra_body"]


@pytest.mark.asyncio
async def test_anthropic_max_tokens_tool_call_is_not_returned_for_execution():
    from anthropic.types import Message, ToolUseBlock, Usage

    provider = ProviderAnthropic(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": ["test-key"],
        },
        provider_settings={},
    )

    class FakeMessages:
        async def create(self, **kwargs):
            return Message(
                id="msg_1",
                content=[
                    ToolUseBlock(
                        id="toolu_1",
                        name="weather",
                        input={},
                        type="tool_use",
                    )
                ],
                model="claude-test",
                role="assistant",
                stop_reason="max_tokens",
                stop_sequence=None,
                type="message",
                usage=Usage(input_tokens=1, output_tokens=1),
            )

    async def close():
        return None

    provider.client = SimpleNamespace(messages=FakeMessages(), close=close)
    try:
        try:
            result = await provider._query(
                {"model": "claude-test", "messages": []},
                ToolSet(),
            )
        except Exception as exc:
            assert (
                "output token limit" in str(exc).lower()
                or "truncat" in str(exc).lower()
            )
        else:
            assert result.tools_call_name == []
            assert result.tools_call_args == []
            assert result.finish_reason == "max_tokens"
    finally:
        await provider.terminate()


def _anthropic_tool_stream(
    partial_json: str,
    *,
    stop_reason: str,
) -> bytes:
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-test",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "toolu_01",
                "name": "weather",
                "input": {},
            },
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": partial_json},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 5},
        },
        {"type": "message_stop"},
    ]
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    ).encode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "partial_json",
    ['{"city":', '{"city": "SZ"}'],
    ids=["malformed-json", "valid-json"],
)
async def test_anthropic_stream_max_tokens_does_not_emit_tool_call(
    monkeypatch, partial_json
):
    from anthropic import _base_client as anthropic_base_client

    sdk_httpx = getattr(
        anthropic_base_client,
        "httpx",
        getattr(anthropic_base_client, "httpx2", None),
    )
    body = _anthropic_tool_stream(partial_json, stop_reason="max_tokens")
    transport = sdk_httpx.MockTransport(
        lambda request: sdk_httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )
    )
    monkeypatch.setattr(
        ProviderAnthropic,
        "_create_http_client",
        lambda self, provider_config: sdk_httpx.AsyncClient(transport=transport),
    )
    provider = ProviderAnthropic(
        {
            "id": "test-anthropic",
            "type": "anthropic_chat_completion",
            "key": ["sk-test"],
            "model": "claude-test",
            "api_base": "https://api.anthropic.test",
        },
        {},
    )
    yielded: list[LLMResponse] = []
    try:
        try:
            async for response in provider._query_stream(
                {
                    "model": "claude-test",
                    "messages": [{"role": "user", "content": "weather?"}],
                },
                ToolSet(),
            ):
                yielded.append(response)
        except Exception as exc:
            assert (
                "output token limit" in str(exc).lower()
                or "truncat" in str(exc).lower()
            )
        else:
            assert all(not response.tools_call_name for response in yielded)
            assert yielded[-1].finish_reason == "max_tokens"
    finally:
        await provider.terminate()
