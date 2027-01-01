import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import httpx
import pytest
from google.genai import types
from google.genai.client import AsyncClient
from google.genai.errors import APIError, ServerError
from sqlmodel import select

import astrbot.core.message.components as Comp
import astrbot.core.provider.sources.gemini_source as gemini_source
import astrbot.core.provider.sources.request_retry as request_retry
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.history import save_agent_history
from astrbot.core.config.runtime import MessageConfig, current_message_config
from astrbot.core.db.po import ChatRequestStat, Conversation
from astrbot.core.exceptions import EmptyModelOutputError
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from astrbot.core.provider.sources import chat_request as chat_request_module
from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI
from astrbot.core.utils.io import DownloadFileHTTPError


@pytest.fixture
def provider() -> ProviderGoogleGenAI:
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = {}
    provider.provider_settings = {}
    provider.model_name = "gemini-3.8-flash"
    provider.safety_settings = []
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    ["gemini-3", "models/gemini-3.5-flash-lite", "gemini-helium", "gemini-4-helium"],
)
async def test_gemini_thinking_level_is_serialized_on_every_request(provider, model):
    provider.model_name = model
    provider.provider_config = {
        "gm_thinking_config": {"level": "HIGH"},
        "custom_extra_body": {"reasoning_effort": "minimal"},
    }
    for _ in range(2):
        config = await provider._prepare_query_config({"model": model})
        assert config.thinking_config is not None
        assert config.thinking_config.model_dump(exclude_none=True) == {
            "thinking_level": types.ThinkingLevel.MINIMAL,
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "provider_config"),
    [
        ("gemini-4-argon", {}),
        ("gemini-4-argon", {"gm_thinking_config": {"level": "HIGH"}}),
        (
            "gemini-4-argon",
            {
                "gm_thinking_config": {"level": "HIGH"},
                "custom_extra_body": {"reasoning_effort": "auto"},
            },
        ),
        ("gemini-4-argon", {"custom_extra_body": {"reasoning_effort": "xhigh"}}),
        (
            "gemini-3.1-pro-preview",
            {"custom_extra_body": {"reasoning_effort": "minimal"}},
        ),
        ("gemini-3.8-flash", {"gm_thinking_config": {"level": "MINIMAL"}}),
    ],
)
async def test_gemini_omits_unset_or_unsupported_thinking_config(
    provider, model, provider_config
):
    provider.provider_config = provider_config
    provider.model_name = model

    config = await provider._prepare_query_config({"model": model})

    assert "thinking_config" not in config.model_dump(exclude_none=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_parameters", "max_output_tokens"),
    [({}, 256), ({"maxOutputTokens": 512}, 512)],
)
async def test_gemini_accepts_legacy_and_native_generation_parameters(
    provider, request_parameters, max_output_tokens
):
    provider.provider_config = {
        "custom_extra_body": {
            "max_tokens": 256,
            "stop": ["END"],
            "response_mime_type": "application/json",
        },
    }
    config = await provider._prepare_query_config(request_parameters)

    assert config.max_output_tokens == max_output_tokens
    assert config.stop_sequences == ["END"]
    assert config.response_mime_type == "application/json"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "turn_count",
    [pytest.param(2, id="ends-with-model"), pytest.param(3, id="ends-with-user")],
)
async def test_gemini_prepare_conversation_preserves_user_first_history(
    provider, turn_count
):
    messages = [
        {"role": "user", "content": "first user turn"},
        {"role": "assistant", "content": "assistant turn"},
        {"role": "user", "content": "current user turn"},
    ][:turn_count]
    contents = await provider._prepare_conversation({"messages": messages})
    assert [type(content) for content in contents] == [
        types.UserContent,
        types.ModelContent,
        types.UserContent,
    ][:turn_count]
    assert contents[-1].parts is not None
    assert contents[-1].parts[-1].text == messages[-1]["content"]


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_resolves_local_history_image(
    provider, tmp_path
):
    image_path = tmp_path / "history.webp"
    image_bytes = (
        b"RIFF\x16\x00\x00\x00WEBPVP8L\x0a\x00\x00\x00"
        b"/\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07"
    )
    image_path.write_bytes(image_bytes)

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "historical image"},
                        {
                            "type": "image_url",
                            "image_url": {"url": str(image_path)},
                        },
                    ],
                }
            ]
        }
    )

    assert contents[0].parts is not None
    image_part = contents[0].parts[1]
    assert image_part.inline_data is not None
    assert image_part.inline_data.mime_type == "image/webp"
    assert image_part.inline_data.data == image_bytes


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_resolves_url_history_audio(
    provider, monkeypatch
):
    audio_url = "https://example.com/history.mp3"

    async def fake_resolve_media_ref(media_ref, *, media_type, strict):
        assert media_ref == audio_url
        assert media_type == "audio"
        assert strict is True
        return SimpleNamespace(base64_data="YXVkaW8=", mime_type="audio/mpeg")

    monkeypatch.setattr(
        gemini_source,
        "resolve_media_ref_to_base64_data",
        fake_resolve_media_ref,
    )

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "[Audio]"},
                        {"type": "audio_url", "audio_url": {"url": audio_url}},
                    ],
                },
                {"role": "assistant", "content": "Received."},
                {"role": "user", "content": "Reply in text."},
            ]
        }
    )

    assert contents[0].parts is not None
    audio_part = contents[0].parts[1]
    assert audio_part.inline_data is not None
    assert audio_part.inline_data.mime_type == "audio/mpeg"
    assert audio_part.inline_data.data == b"audio"
    assert contents[-1].parts is not None
    assert contents[-1].parts[-1].text == "Reply in text."


def test_gemini_empty_output_raises_empty_model_output_error():
    llm_response = LLMResponse(role="assistant")

    with pytest.raises(EmptyModelOutputError):
        ProviderGoogleGenAI._ensure_usable_response(
            llm_response,
            response_id="resp_empty",
            finish_reason="STOP",
        )


def test_gemini_reasoning_only_output_is_allowed():
    llm_response = LLMResponse(
        role="assistant",
        reasoning_content="chain of thought placeholder",
    )

    ProviderGoogleGenAI._ensure_usable_response(
        llm_response,
        response_id="resp_reasoning",
        finish_reason="STOP",
    )


def test_gemini_extract_usage_without_double_counting_cache(provider):
    usage_metadata = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        cached_content_token_count=30,
        candidates_token_count=50,
        thoughts_token_count=8,
        tool_use_prompt_token_count=2,
    )

    usage = provider._extract_usage(usage_metadata)

    # Prompt tokens include cache reads; tool prompts are reported separately.
    assert usage.input_other == 72
    assert usage.input_cached == 30
    assert usage.input == 102
    assert usage.output == 58


def test_gemini_extract_usage_without_cache_keeps_full_prompt_tokens(provider):
    usage_metadata = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        cached_content_token_count=0,
        candidates_token_count=20,
    )

    usage = provider._extract_usage(usage_metadata)

    assert usage.input_other == 100
    assert usage.input_cached == 0
    assert usage.input == 100
    assert usage.output == 20


def test_gemini_extract_usage_counts_thinking_tokens_as_output(provider):
    usage_metadata = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=100,
        cached_content_token_count=0,
        candidates_token_count=20,
        thoughts_token_count=300,
    )

    usage = provider._extract_usage(usage_metadata)

    # candidates_token_count excludes thinking tokens, which Gemini bills as
    # output, so they must be added or output is under-counted.
    assert usage.output == 320


@pytest.mark.asyncio
async def test_gemini_get_models_retries_transient_request_error(provider, monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    class FakeModels:
        def __init__(self):
            self.calls = 0

        async def list(self):
            self.calls += 1
            if self.calls == 1:
                raise httpx.ConnectError("temporary connection failure")
            return [
                SimpleNamespace(
                    name="models/gemini-a",
                    supported_actions=["generateContent"],
                ),
                SimpleNamespace(
                    name="models/gemini-b",
                    supported_actions=["embedContent"],
                ),
            ]

    models = FakeModels()
    provider.client = Mock(spec=AsyncClient, models=models)

    assert await provider.get_models() == ["gemini-a"]
    assert models.calls == 2


def _gemini_stream_chunk(*parts: types.Part) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.ModelContent(parts=list(parts)))],
        response_id="resp-1",
    )


class _FakeGeminiStream:
    def __init__(
        self,
        events: list[types.GenerateContentResponse | BaseException],
        *,
        close_error: BaseException | None = None,
    ):
        self._events = list(events)
        self.close_error = close_error
        self.closed = 0

    def __aiter__(self):
        return self

    async def __anext__(self) -> types.GenerateContentResponse:
        if not self._events:
            raise StopAsyncIteration
        event = self._events.pop(0)
        if isinstance(event, BaseException):
            raise event
        return event

    async def aclose(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


def _gemini_server_error() -> ServerError:
    request = httpx.Request("POST", "https://gemini.invalid/generate")
    return ServerError(
        500,
        {
            "error": {
                "code": 500,
                "status": "INTERNAL",
                "message": "synthetic first-chunk failure",
            }
        },
        httpx.Response(500, request=request),
    )


def _gemini_api_error(code: int, message: str) -> APIError:
    request = httpx.Request("POST", "https://gemini.invalid/generate")
    return APIError(
        code,
        {"error": {"code": code, "status": "INVALID_ARGUMENT", "message": message}},
        httpx.Response(code, request=request),
    )


def _install_gemini_streams(
    provider: ProviderGoogleGenAI,
    monkeypatch: pytest.MonkeyPatch,
    streams: list[_FakeGeminiStream],
) -> list[str | None]:
    observed_headers: list[str | None] = []
    pending = iter(streams)

    async def generate_content_stream(**kwargs):
        http_options = kwargs["config"].http_options
        headers = http_options.headers if http_options is not None else None
        headers = headers or {}
        observed_headers.append(headers.get("x-astrbot-conversation-id"))
        return next(pending)

    client = provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )
    return observed_headers


def _stream_gemini_query(
    provider: ProviderGoogleGenAI,
    *,
    request_max_retries: int | None = None,
    conversation_id: str | None = None,
    tools=None,
    system_prompt: str | None = None,
):
    messages = [{"role": "user", "content": "hello"}]
    if system_prompt is not None:
        messages.insert(0, {"role": "system", "content": system_prompt})
    return provider._query_stream(
        payloads={"messages": messages, "model": provider.get_model()},
        tools=tools,
        request_max_retries=request_max_retries,
        conversation_id=conversation_id,
    )


def _gemini_test_tools() -> ToolSet:
    return ToolSet(
        [
            FunctionTool(
                name="lookup",
                description="Look up a value",
                parameters={"type": "object", "properties": {}},
            )
        ]
    )


@pytest.fixture
def streaming_provider(provider: ProviderGoogleGenAI) -> ProviderGoogleGenAI:
    provider.chosen_api_key = "unused"
    provider.client = Mock(
        spec=AsyncClient,
        models=SimpleNamespace(generate_content_stream=lambda **kwargs: None),
        _api_client=SimpleNamespace(_http_options=types.HttpOptions(headers={})),
    )
    return provider


async def _drain_gemini_stream(
    provider: ProviderGoogleGenAI,
    monkeypatch: pytest.MonkeyPatch,
    chunks: list[types.GenerateContentResponse],
) -> list[LLMResponse]:
    async def fake_stream():
        for chunk in chunks:
            yield chunk

    async def generate_content_stream(**kwargs):
        return fake_stream()

    client = provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )
    return [
        response
        async for response in provider._query_stream(
            payloads={
                "messages": [{"role": "user", "content": "what's the weather?"}],
                "model": provider.get_model(),
            },
            tools=None,
        )
    ]


@pytest.mark.asyncio
async def test_gemini_stream_keeps_narration_emitted_before_tool_call(
    streaming_provider, monkeypatch
):
    """Narration streamed before a tool call must reach the final response.

    Regression test for the tool-call branch that used to build the final
    LLMResponse from the tool-call chunk alone and return immediately, leaving
    text the user had already seen out of the conversation history.
    """
    tool_call = types.FunctionCall(
        name="get_weather",
        args={"city": "Shenyang"},
        id="call-1",
    )

    responses = await _drain_gemini_stream(
        streaming_provider,
        monkeypatch,
        [
            _gemini_stream_chunk(types.Part(text="Sure, let me check that for you.")),
            _gemini_stream_chunk(types.Part(function_call=tool_call)),
        ],
    )

    final = responses[-1]
    assert final.is_chunk is False
    assert final.tools_call_name == ["get_weather"]
    assert final.result_chain is not None
    plain_text = "".join(
        part.text
        for part in (final.result_chain.chain or [])
        if isinstance(part, Comp.Plain)
    )
    assert "Sure, let me check that for you." in plain_text


@pytest.mark.asyncio
async def test_gemini_stream_keeps_conversation_header_until_consumed(
    streaming_provider, monkeypatch
):
    """The conversation header must stay attached to the streaming request."""
    client = streaming_provider.client
    assert client is not None
    shared_headers = client._api_client._http_options.headers
    assert shared_headers is not None
    observed_headers: list[str | None] = []

    async def generate_content_stream(**kwargs):
        observed_headers.append(
            kwargs["config"].http_options.headers.get("x-astrbot-conversation-id")
        )

        async def fake_stream():
            yield _gemini_stream_chunk(types.Part(text="ok"))

        return fake_stream()

    monkeypatch.setattr(
        client.models,
        "generate_content_stream",
        generate_content_stream,
    )
    responses = [
        response
        async for response in streaming_provider._query_stream(
            payloads={
                "messages": [{"role": "user", "content": "hello"}],
                "model": streaming_provider.get_model(),
            },
            tools=None,
            conversation_id="conversation-1",
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert observed_headers == ["conversation-1"]
    assert shared_headers == {}


@pytest.mark.asyncio
async def test_gemini_stream_retries_error_before_first_chunk(
    streaming_provider, monkeypatch, temp_db
):
    monkeypatch.setattr(chat_request_module, "db_helper", temp_db)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    first = _FakeGeminiStream([_gemini_server_error()])
    second = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, second]
    )

    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider,
            request_max_retries=2,
            conversation_id="conversation-1",
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert observed_headers == ["conversation-1", "conversation-1"]
    assert (first.closed, second.closed) == (1, 1)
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
    assert [
        (row.status, row.provider_id, row.provider_model, row.conversation_id)
        for row in rows
    ] == [
        ("error", "default", streaming_provider.get_model(), "conversation-1"),
        ("completed", "default", streaming_provider.get_model(), "conversation-1"),
    ]


@pytest.mark.asyncio
async def test_gemini_stream_records_priming_usage_on_failed_and_successful_attempts(
    streaming_provider, monkeypatch, temp_db
):
    monkeypatch.setattr(chat_request_module, "db_helper", temp_db)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    failed_usage = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=11,
        candidates_token_count=5,
        thoughts_token_count=2,
    )
    stale_usage = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=99,
        candidates_token_count=99,
    )
    final_usage = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=13,
        candidates_token_count=4,
    )
    first = _FakeGeminiStream(
        [
            types.GenerateContentResponse(usage_metadata=failed_usage),
            _gemini_server_error(),
        ]
    )
    final_chunk = types.GenerateContentResponse(
        candidates=[
            types.Candidate(content=types.ModelContent(parts=[types.Part(text="ok")]))
        ],
        usage_metadata=final_usage,
        response_id="resp-ok",
    )
    second = _FakeGeminiStream(
        [
            types.GenerateContentResponse(usage_metadata=stale_usage),
            final_chunk,
        ]
    )
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, second]
    )

    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=2
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert len(observed_headers) == 2
    assert (first.closed, second.closed) == (1, 1)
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
    assert [
        (
            row.status,
            row.token_input_other,
            row.token_input_cached,
            row.token_output,
        )
        for row in rows
    ] == [
        ("error", 11, 0, 7),
        ("completed", 13, 0, 4),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("max_retries", "expected_calls"), [(1, 1), (3, 3)])
async def test_gemini_stream_first_chunk_retries_honor_limit(
    streaming_provider, monkeypatch, max_retries, expected_calls
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    streams = [
        _FakeGeminiStream([_gemini_server_error()]) for _ in range(expected_calls)
    ]
    observed_headers = _install_gemini_streams(streaming_provider, monkeypatch, streams)

    with pytest.raises(ServerError):
        async for _ in _stream_gemini_query(
            streaming_provider, request_max_retries=max_retries
        ):
            pass

    assert len(observed_headers) == expected_calls
    assert [stream.closed for stream in streams] == [1] * expected_calls


@pytest.mark.asyncio
async def test_gemini_stream_does_not_retry_after_output(
    streaming_provider, monkeypatch
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    first = _FakeGeminiStream(
        [_gemini_stream_chunk(types.Part(text="PARTIAL")), _gemini_server_error()]
    )
    retry = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="SHOULD_NOT_RUN"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, retry]
    )
    emitted: list[str | None] = []

    with pytest.raises(ServerError):
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=3
        ):
            emitted.append(response.completion_text)

    assert emitted == ["PARTIAL"]
    assert len(observed_headers) == 1
    assert (first.closed, retry.closed) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "leading_chunk",
    [
        pytest.param(types.GenerateContentResponse(), id="no-candidates"),
        pytest.param(
            types.GenerateContentResponse(
                usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=1
                )
            ),
            id="usage-only",
        ),
        pytest.param(
            types.GenerateContentResponse(
                candidates=[types.Candidate(content=types.Content(role="model"))]
            ),
            id="empty-content",
        ),
    ],
)
async def test_gemini_stream_retries_after_non_progress_leading_chunk(
    streaming_provider, monkeypatch, leading_chunk
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    first = _FakeGeminiStream([leading_chunk, _gemini_server_error()])
    second = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, second]
    )

    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=2
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert len(observed_headers) == 2
    assert (first.closed, second.closed) == (1, 1)


@pytest.mark.asyncio
async def test_gemini_stream_stops_priming_at_buffer_limit(
    streaming_provider, monkeypatch
):
    monkeypatch.setattr(gemini_source, "_MAX_PRIMED_CHUNKS", 3)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    error = _gemini_server_error()
    first = _FakeGeminiStream(
        [types.GenerateContentResponse() for _ in range(4)] + [error]
    )
    retry = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="SHOULD_NOT_RUN"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, retry]
    )

    with pytest.raises(ServerError) as exc_info:
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=3):
            pass

    assert exc_info.value is error
    assert len(observed_headers) == 1
    assert (first.closed, retry.closed) == (1, 0)


@pytest.mark.asyncio
async def test_gemini_stream_retries_below_priming_buffer_limit(
    streaming_provider, monkeypatch
):
    monkeypatch.setattr(gemini_source, "_MAX_PRIMED_CHUNKS", 3)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    first = _FakeGeminiStream(
        [types.GenerateContentResponse() for _ in range(2)] + [_gemini_server_error()]
    )
    second = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, second]
    )

    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=2
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert len(observed_headers) == 2
    assert (first.closed, second.closed) == (1, 1)


@pytest.mark.asyncio
async def test_gemini_stream_replays_non_progress_leading_chunks(
    streaming_provider, monkeypatch
):
    usage = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=7,
        candidates_token_count=3,
    )
    stream = _FakeGeminiStream(
        [
            types.GenerateContentResponse(),
            types.GenerateContentResponse(usage_metadata=usage),
            _gemini_stream_chunk(types.Part(text="ok")),
        ]
    )
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [stream]
    )

    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=2
        )
    ]

    final = responses[-1]
    assert final.completion_text == "ok"
    assert final.usage is not None
    assert (final.usage.input, final.usage.output) == (7, 3)
    assert len(observed_headers) == 1
    assert stream.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal",
    [
        pytest.param(
            types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model"),
                        finish_reason=types.FinishReason.STOP,
                    )
                ]
            ),
            id="content-without-parts",
        ),
        pytest.param(
            types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=types.Content(role="model", parts=[]),
                        finish_reason=types.FinishReason.STOP,
                    )
                ]
            ),
            id="content-with-empty-parts",
        ),
        pytest.param(
            types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=None,
                        finish_reason=types.FinishReason.STOP,
                    )
                ]
            ),
            id="no-content-stop",
        ),
        pytest.param(
            types.GenerateContentResponse(
                candidates=[
                    types.Candidate(
                        content=None,
                        finish_reason=types.FinishReason.SAFETY,
                    )
                ]
            ),
            id="no-content-safety",
        ),
    ],
)
async def test_gemini_stream_does_not_retry_after_terminal_finish(
    streaming_provider, monkeypatch, terminal
):
    error = _gemini_server_error()
    first = _FakeGeminiStream([terminal, error])
    retry = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="SHOULD_NOT_RUN"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, retry]
    )

    with pytest.raises(ServerError) as exc_info:
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=3):
            pass

    assert exc_info.value is error
    assert len(observed_headers) == 1
    assert (first.closed, retry.closed) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first_chunk",
    [
        pytest.param(
            _gemini_stream_chunk(types.Part(text="thinking", thought=True)),
            id="reasoning-only",
        ),
        pytest.param(
            _gemini_stream_chunk(
                types.Part(
                    function_call=types.FunctionCall(
                        name="lookup", args={}, id="call-1"
                    )
                )
            ),
            id="function-call-only",
        ),
        pytest.param(
            _gemini_stream_chunk(
                types.Part(
                    executable_code=types.ExecutableCode(
                        language=types.Language.PYTHON,
                        code="print(1)",
                    )
                )
            ),
            id="server-side-only",
        ),
        pytest.param(
            _gemini_stream_chunk(
                types.Part(
                    inline_data=types.Blob(
                        data=b"\x89PNG\r\n\x1a\n", mime_type="image/png"
                    )
                )
            ),
            id="inline-image-only",
        ),
    ],
)
async def test_gemini_stream_does_not_retry_after_progress_chunk(
    streaming_provider, monkeypatch, first_chunk
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    error = _gemini_server_error()
    first = _FakeGeminiStream([first_chunk, error])
    retry = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="SHOULD_NOT_RUN"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, retry]
    )

    with pytest.raises(ServerError) as exc_info:
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=3):
            pass

    assert exc_info.value is error
    assert len(observed_headers) == 1
    assert (first.closed, retry.closed) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "close_error",
    [
        pytest.param(RuntimeError("synthetic close failure"), id="runtime-error"),
        pytest.param(asyncio.CancelledError(), id="cancelled-error"),
    ],
)
async def test_gemini_stream_preserves_midstream_error_when_close_fails(
    streaming_provider, monkeypatch, close_error
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    error = _gemini_server_error()
    first = _FakeGeminiStream(
        [_gemini_stream_chunk(types.Part(text="PARTIAL")), error],
        close_error=close_error,
    )
    retry = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="SHOULD_NOT_RUN"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, retry]
    )
    emitted: list[str | None] = []

    with pytest.raises(ServerError) as exc_info:
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=3
        ):
            emitted.append(response.completion_text)

    assert exc_info.value is error
    assert emitted == ["PARTIAL"]
    assert len(observed_headers) == 1
    assert (first.closed, retry.closed) == (1, 0)


@pytest.mark.asyncio
async def test_gemini_stream_propagates_close_cancellation_without_active_error(
    streaming_provider, monkeypatch
):
    close_error = asyncio.CancelledError()
    stream = _FakeGeminiStream(
        [_gemini_stream_chunk(types.Part(text="ok"))],
        close_error=close_error,
    )
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [stream]
    )

    with pytest.raises(asyncio.CancelledError) as exc_info:
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=2):
            pass

    assert exc_info.value is close_error
    assert len(observed_headers) == 1
    assert stream.closed == 1


@pytest.mark.asyncio
async def test_gemini_stream_retries_timeout_before_first_chunk(
    streaming_provider, monkeypatch
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    first = _FakeGeminiStream([TimeoutError("synthetic read timeout")])
    second = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [first, second]
    )

    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider, request_max_retries=2
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert len(observed_headers) == 2
    assert (first.closed, second.closed) == (1, 1)


@pytest.mark.asyncio
async def test_gemini_stream_cancel_before_first_chunk_closes_without_retry(
    streaming_provider, monkeypatch
):
    started = asyncio.Event()
    state = {"calls": 0, "closed": 0}

    class BlockingStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            started.set()
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            state["closed"] += 1

    async def generate_content_stream(**kwargs):
        state["calls"] += 1
        return BlockingStream()

    client = streaming_provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )
    stream = _stream_gemini_query(streaming_provider, request_max_retries=3)
    task = asyncio.create_task(anext(stream))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await stream.aclose()

    assert state == {"calls": 1, "closed": 1}


@pytest.mark.asyncio
async def test_gemini_stream_cancel_after_output_keeps_aborted_when_close_fails(
    streaming_provider, monkeypatch, temp_db
):
    monkeypatch.setattr(chat_request_module, "db_helper", temp_db)
    wait_for_second_read = asyncio.Event()
    state = {"closed": 0}

    class BlockingAfterFirstStream:
        def __init__(self):
            self._reads = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._reads == 0:
                self._reads += 1
                return _gemini_stream_chunk(types.Part(text="PARTIAL"))
            wait_for_second_read.set()
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            state["closed"] += 1
            raise RuntimeError("synthetic close failure")

    stream = BlockingAfterFirstStream()

    async def generate_content_stream(**kwargs):
        return stream

    client = streaming_provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )

    async def consume():
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=3):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(wait_for_second_read.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert state["closed"] == 1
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
    assert [row.status for row in rows] == ["aborted"]


@pytest.mark.asyncio
async def test_gemini_stream_closes_on_early_consumer_close(
    streaming_provider, monkeypatch
):
    stream = _FakeGeminiStream(
        [
            _gemini_stream_chunk(types.Part(text="first")),
            _gemini_stream_chunk(types.Part(text="second")),
        ]
    )
    _install_gemini_streams(streaming_provider, monkeypatch, [stream])
    query = _stream_gemini_query(streaming_provider, request_max_retries=2)

    first = await anext(query)
    await query.aclose()

    assert first.completion_text == "first"
    assert stream.closed == 1


@pytest.mark.asyncio
async def test_gemini_stream_early_close_task_cancellation_propagates(
    streaming_provider, monkeypatch
):
    close_started = asyncio.Event()
    close_attempts = 0

    class SlowCloseStream:
        def __init__(self):
            self._reads = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._reads == 0:
                self._reads += 1
                return _gemini_stream_chunk(types.Part(text="first"))
            raise StopAsyncIteration

        async def aclose(self) -> None:
            nonlocal close_attempts
            close_attempts += 1
            close_started.set()
            await asyncio.Event().wait()

    stream = SlowCloseStream()

    async def generate_content_stream(**kwargs):
        return stream

    client = streaming_provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )
    query = _stream_gemini_query(streaming_provider, request_max_retries=2)
    first = await anext(query)
    assert first.completion_text == "first"

    close_task = asyncio.create_task(query.aclose())
    await asyncio.wait_for(close_started.wait(), timeout=1)
    close_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close_task

    assert close_task.cancelled() is True
    assert close_attempts == 1


@pytest.mark.asyncio
async def test_gemini_stream_early_close_propagates_cancelled_error(
    streaming_provider, monkeypatch
):
    close_error = asyncio.CancelledError("close-own-cancel")
    stream = _FakeGeminiStream(
        [_gemini_stream_chunk(types.Part(text="first"))],
        close_error=close_error,
    )
    _install_gemini_streams(streaming_provider, monkeypatch, [stream])
    query = _stream_gemini_query(streaming_provider, request_max_retries=2)

    first = await anext(query)
    with pytest.raises(asyncio.CancelledError) as exc_info:
        await query.aclose()

    assert first.completion_text == "first"
    assert exc_info.value is close_error
    assert stream.closed == 1


@pytest.mark.asyncio
async def test_gemini_stream_closes_raw_stream_when_replay_never_started(
    streaming_provider, monkeypatch
):
    stream = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])
    _install_gemini_streams(streaming_provider, monkeypatch, [stream])
    captured_factory = None
    sentinel = RuntimeError("stop before entering chat_request")

    def capture_chat_request(provider, label, model, factory, **kwargs):
        nonlocal captured_factory
        captured_factory = factory
        raise sentinel

    monkeypatch.setattr(gemini_source, "chat_request", capture_chat_request)
    with pytest.raises(RuntimeError, match="stop before entering chat_request"):
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=2):
            pass

    assert captured_factory is not None
    stream_context = captured_factory()
    replay = await stream_context.__aenter__()
    assert replay is not None
    assert stream.closed == 0

    await stream_context.__aexit__(None, None, None)

    assert stream.closed == 1


@pytest.mark.asyncio
async def test_gemini_stream_retry_reads_active_message_config(
    streaming_provider, monkeypatch
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    streams = [
        _FakeGeminiStream([_gemini_server_error()]),
        _FakeGeminiStream([_gemini_server_error()]),
    ]
    observed_headers = _install_gemini_streams(streaming_provider, monkeypatch, streams)
    token = current_message_config.set(
        MessageConfig(
            umo="test:FriendMessage:1",
            config={"agent": {"config": {"model": {"request_max_retries": 2}}}},
            context=MagicMock(),
            override_paths=frozenset(),
        )
    )
    try:
        with pytest.raises(ServerError):
            async for _ in _stream_gemini_query(
                streaming_provider, request_max_retries=None
            ):
                pass
    finally:
        current_message_config.reset(token)

    assert len(observed_headers) == 2
    assert [stream.closed for stream in streams] == [1, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        "Function calling is not enabled",
        "Developer instruction is not enabled",
    ],
)
async def test_gemini_stream_propagates_feature_api_error_from_first_read(
    streaming_provider, monkeypatch, temp_db, message
):
    monkeypatch.setattr(chat_request_module, "db_helper", temp_db)
    error = _gemini_api_error(400, message)
    stream = _FakeGeminiStream([error])
    observed_headers = _install_gemini_streams(
        streaming_provider, monkeypatch, [stream]
    )

    with pytest.raises(APIError) as exc_info:
        async for _ in _stream_gemini_query(streaming_provider, request_max_retries=3):
            pass

    assert exc_info.value is error
    assert len(observed_headers) == 1
    assert stream.closed == 1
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
    assert [row.status for row in rows] == ["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "removed_feature"),
    [
        ("Function calling is not enabled", "tools"),
        ("Developer instruction is not enabled", "system_instruction"),
    ],
)
async def test_gemini_stream_still_degrades_feature_api_error_during_creation(
    streaming_provider, monkeypatch, message, removed_feature
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    calls = 0
    configs = []
    stream = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])

    async def generate_content_stream(**kwargs):
        nonlocal calls
        calls += 1
        configs.append(kwargs["config"])
        if calls == 1:
            raise _gemini_api_error(400, message)
        return stream

    client = streaming_provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )
    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider,
            request_max_retries=2,
            tools=_gemini_test_tools(),
            system_prompt="Use the supported capabilities.",
        )
    ]

    assert calls == 2
    assert configs[0].tools is not None
    assert configs[0].system_instruction is not None
    if removed_feature == "tools":
        assert configs[1].tools is None
        assert configs[1].system_instruction is not None
    else:
        assert configs[1].tools is not None
        assert configs[1].system_instruction is None
    assert responses[-1].completion_text == "ok"
    assert stream.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "removed_feature"),
    [
        ("Function calling is not enabled", "tools"),
        ("Developer instruction is not enabled", "system_instruction"),
    ],
)
async def test_gemini_stream_degrades_feature_error_after_retryable_first_read(
    streaming_provider, monkeypatch, message, removed_feature
):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    calls = 0
    configs = []
    first = _FakeGeminiStream([_gemini_server_error()])
    final = _FakeGeminiStream([_gemini_stream_chunk(types.Part(text="ok"))])

    async def generate_content_stream(**kwargs):
        nonlocal calls
        calls += 1
        configs.append(kwargs["config"])
        if calls == 1:
            return first
        if calls == 2:
            raise _gemini_api_error(400, message)
        return final

    client = streaming_provider.client
    assert client is not None
    monkeypatch.setattr(
        client.models, "generate_content_stream", generate_content_stream
    )
    responses = [
        response
        async for response in _stream_gemini_query(
            streaming_provider,
            request_max_retries=3,
            tools=_gemini_test_tools(),
            system_prompt="Use the supported capabilities.",
        )
    ]

    assert calls == 3
    assert configs[0].tools is not None
    assert configs[0].system_instruction is not None
    if removed_feature == "tools":
        assert configs[-1].tools is None
        assert configs[-1].system_instruction is not None
    else:
        assert configs[-1].tools is not None
        assert configs[-1].system_instruction is None
    assert responses[-1].completion_text == "ok"
    assert (first.closed, final.closed) == (1, 1)


@pytest.mark.asyncio
async def test_gemini_stream_keeps_reasoning_from_tool_call_chunk(
    streaming_provider, monkeypatch
):
    """Reasoning on the tool-call chunk itself must not be overwritten."""
    tool_call = types.FunctionCall(
        name="get_weather",
        args={"city": "Shenyang"},
        id="call-1",
    )

    responses = await _drain_gemini_stream(
        streaming_provider,
        monkeypatch,
        [
            _gemini_stream_chunk(types.Part(text="weighing options", thought=True)),
            _gemini_stream_chunk(
                types.Part(text="deciding to call", thought=True),
                types.Part(function_call=tool_call),
            ),
        ],
    )

    final = responses[-1]
    assert final.reasoning_content == "weighing optionsdeciding to call"


@pytest.mark.asyncio
async def test_prepare_conversation_pairs_reused_ids_and_replays_tool_parts(provider):
    origin = provider.get_replay_origin()
    messages: list[dict[str, object]] = [{"role": "user", "content": "start"}]
    for name in ("first", "second"):
        messages.extend(
            [
                {
                    "role": "assistant",
                    "content": [],
                    "tool_calls": [
                        {
                            "id": "call_0",
                            "function": {"name": name, "arguments": "{}"},
                            "extra_content": {
                                "google": {
                                    "replay_origin": origin,
                                    "server_parts": [{"text": "server output"}],
                                    "thought_signature": "c2ln",
                                }
                            },
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_0", "content": "done"},
            ]
        )

    contents = await provider._prepare_conversation({"messages": messages})
    for i, name in ((1, "first"), (3, "second")):
        call_parts = contents[i].parts
        assert call_parts is not None
        server, call = call_parts
        assert server.text == "server output"
        assert call.thought_signature == b"sig"
        function_call = call.function_call
        assert function_call is not None
        assert (function_call.name, function_call.id) == (name, "call_0")
        response_parts = contents[i + 1].parts
        assert response_parts is not None
        response = response_parts[0].function_response
        assert response is not None
        assert (response.name, response.id) == (name, "call_0")


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_gemini_thinking_usage_preserves_context_estimate(
    streaming_provider, streaming
):
    streaming_provider.api_keys = ["unused"]
    response = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.ModelContent(parts=[types.Part(text="Answer")]),
                finish_reason=types.FinishReason.STOP,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=78_000,
            candidates_token_count=2000,
            thoughts_token_count=12000,
        ),
    )

    async def stream():
        yield response.model_copy(update={"usage_metadata": None})
        yield types.GenerateContentResponse(usage_metadata=response.usage_metadata)

    query = AsyncMock(return_value=response)
    stream_query = AsyncMock(side_effect=lambda **kwargs: stream())
    client = streaming_provider.client
    assert client is not None
    client.models.generate_content = query
    client.models.generate_content_stream = stream_query
    conversation = Conversation(platform_id="test", user_id="test", cid="test")
    request = ProviderRequest(
        prompt="Question",
        contexts=[
            {"role": "user", "content": "Previous question"},
            {"role": "assistant", "content": "Previous answer"},
        ],
        conversation=conversation,
    )
    runner = ToolLoopAgentRunner()
    options = {
        "provider": streaming_provider,
        "run_context": ContextWrapper(context=None),
        "tool_executor": SimpleNamespace(),
        "agent_hooks": BaseAgentRunHooks(),
        "streaming": streaming,
        "max_context_tokens": 100000,
    }
    await runner.reset(request=request, **options)
    async for _ in runner.step_until_done(3):
        pass

    commit = AsyncMock()
    await save_agent_history(
        req=request,
        llm_response=runner.final_llm_resp,
        all_messages=runner.run_context.messages,
        runner_stats=runner.stats,
        commit=commit,
    )
    history, stored_context_tokens = commit.call_args.args
    assert runner.stats.token_usage.total == 92_000
    assert conversation.token_usage == stored_context_tokens == 80_000

    conversation.token_usage = stored_context_tokens
    await runner.reset(
        request=ProviderRequest(
            prompt="Continue", contexts=history, conversation=conversation
        ),
        **options,
    )
    async for _ in runner.step_until_done(3):
        pass
    # Requests are always streamed upstream, even for non-streaming output.
    last_call = stream_query.call_args
    sent_contents = last_call.kwargs["contents"]
    assert any(
        part.text == "Previous question"
        for content in sent_contents
        for part in content.parts
    )


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_skips_undownloadable_images(
    provider, monkeypatch
):
    err = DownloadFileHTTPError("HTTP 400")
    resolver = AsyncMock(side_effect=[err, None, RuntimeError("boom")])
    monkeypatch.setattr(gemini_source, "resolve_media_ref_to_base64_data", resolver)
    img = {"type": "image_url", "image_url": {"url": "https://example.com/a.jpg"}}
    contents = await provider._prepare_conversation(
        {
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "keep"}, img]},
                {"role": "assistant", "content": "ok"},
                {"role": "user", "content": [img]},
            ]
        }
    )
    assert [p.text for p in contents[0].parts or []] == ["keep"]
    assert [p.text for p in contents[2].parts or []] == [" "]
    with pytest.raises(RuntimeError, match="boom"):
        await provider._prepare_conversation(
            {"messages": [{"role": "user", "content": [img]}]}
        )


@pytest.mark.asyncio
async def test_gemini_isolates_foreign_legacy_and_malformed_signatures(provider):
    origin = provider.get_replay_origin()
    other_origin = provider.get_replay_origin(model="gemini-3.5-pro")
    contents = await provider._prepare_conversation(
        {
            "messages": [
                {"role": "user", "content": "hi"},
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "think",
                            "think": "foreign",
                            "encrypted": "c2ln",
                            "replay_origin": other_origin,
                        },
                        {"type": "text", "text": "one"},
                    ],
                    "tool_calls": [
                        {
                            "id": "call_bad_b64",
                            "function": {"name": "lookup", "arguments": "{}"},
                            "extra_content": {
                                "google": {
                                    "replay_origin": origin,
                                    "thought_signature": "not-valid-base64!!!",
                                }
                            },
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_bad_b64", "content": "ok"},
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "think",
                            "think": "legacy",
                            "encrypted": "c2ln",
                        },
                        {"type": "text", "text": "two"},
                    ],
                    "tool_calls": [
                        {
                            "id": "call_foreign_server",
                            "function": {"name": "lookup", "arguments": "{}"},
                            "extra_content": {
                                "google": {
                                    "replay_origin": other_origin,
                                    "server_parts": [{"text": "foreign server"}],
                                    "thought_signature": "c2ln",
                                }
                            },
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_foreign_server",
                    "content": "ok",
                },
                {"role": "user", "content": "follow-up"},
                {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "think",
                            "think": "own",
                            "encrypted": "c2ln",
                            "replay_origin": origin,
                        },
                        {"type": "text", "text": "three"},
                    ],
                },
            ]
        }
    )

    # First assistant turn (completed before follow-up user turn): foreign think sig
    # dropped, malformed b64 tool sig ignored without raising.
    first_parts = contents[1].parts
    assert first_parts is not None
    assert first_parts[0].text == "one"
    assert first_parts[0].thought_signature is None
    assert first_parts[1].function_call is not None
    assert first_parts[1].thought_signature is None

    # Second assistant turn (completed): legacy think sig and foreign server_parts/tool sig dropped.
    second_parts = contents[3].parts
    assert second_parts is not None
    assert [p.text for p in second_parts if p.text] == ["two"]
    assert all(p.thought_signature is None for p in second_parts)

    # Third assistant turn: matching origin signature preserved.
    third_parts = contents[5].parts
    assert third_parts is not None
    assert third_parts[0].thought_signature == b"sig"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "expect_bypass"),
    [
        ("gemini-3.8-flash", True),
        ("gemini-2.5-pro", False),
    ],
)
async def test_gemini_bypass_sentinel_applies_only_to_active_gemini_3_first_call(
    provider, model, expect_bypass
):
    provider.model_name = model
    contents = await provider._prepare_conversation(
        {
            "model": model,
            "messages": [
                {"role": "user", "content": "turn 1"},
                {
                    "role": "assistant",
                    "content": [],
                    "tool_calls": [
                        {"id": "old_call", "function": {"name": "a", "arguments": "{}"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "old_call", "content": "r0"},
                {"role": "user", "content": "turn 2"},
                {
                    "role": "assistant",
                    "content": [],
                    "tool_calls": [
                        {"id": "c1", "function": {"name": "a", "arguments": "{}"}},
                        {"id": "c2", "function": {"name": "b", "arguments": "{}"}},
                    ],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "r1"},
                {"role": "tool", "tool_call_id": "c2", "content": "r2"},
            ],
        }
    )

    # Earlier completed turn never gets bypass sentinel.
    assert contents[1].parts[0].thought_signature is None
    # Active turn (merged after user turn 2 inside contents[2]): only the first function call gets bypass on Gemini 3+.
    active_parts = contents[3].parts
    assert active_parts is not None
    expected_first = b"skip_thought_signature_validator" if expect_bypass else None
    assert active_parts[0].function_call is not None
    assert active_parts[0].thought_signature == expected_first
    assert active_parts[1].function_call is not None
    assert active_parts[1].thought_signature is None


@pytest.mark.asyncio
async def test_gemini_stream_server_parts_only_stamps_replay_origin(
    streaming_provider, monkeypatch
):
    streaming_provider.api_keys = ["unused"]
    server_part = types.Part(
        executable_code=types.ExecutableCode(
            language=types.Language.PYTHON, code="print(1)"
        )
    )
    fc_part = types.Part(
        function_call=types.FunctionCall(id="fc_1", name="run", args={})
    )
    responses = await _drain_gemini_stream(
        streaming_provider,
        monkeypatch,
        [
            _gemini_stream_chunk(server_part),
            _gemini_stream_chunk(fc_part),
        ],
    )

    final = responses[-1]
    google_extra = final.tools_call_extra_content["fc_1"]["google"]
    assert google_extra["replay_origin"] == streaming_provider.get_replay_origin(
        model="gemini-3.8-flash"
    )
    assert google_extra["server_parts"]


@pytest.mark.asyncio
async def test_gemini_tool_image_continuation_keeps_bypass_sentinel_on_active_call(
    provider,
):
    provider.model_name = "gemini-3.5-flash"
    contents = await provider._prepare_conversation(
        {
            "model": "gemini-3.5-flash",
            "messages": [
                {"role": "user", "content": "capture screen"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_img",
                            "function": {"name": "capture_screen", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call_img", "content": "captured"},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/png;base64,AAAA",
                                "tool_result_index": 0,
                            },
                        }
                    ],
                },
            ],
        }
    )

    active_parts = contents[1].parts
    assert active_parts is not None
    assert active_parts[0].function_call is not None
    assert active_parts[0].thought_signature == b"skip_thought_signature_validator"


@pytest.mark.asyncio
async def test_gemini_image_modal_disables_streaming_request_and_routes_via_runner(
    provider,
):
    assert provider.supports_streaming_request() is True
    provider.provider_config = {"gm_resp_image_modal": True}
    assert provider.supports_streaming_request() is False

    with pytest.raises(NotImplementedError):
        async for _ in provider.text_chat_stream(prompt="draw"):
            pass

    expected = LLMResponse(role="assistant", completion_text="image answer")
    provider.text_chat = AsyncMock(return_value=expected)
    runner = ToolLoopAgentRunner()
    await runner.reset(
        provider=provider,
        request=ProviderRequest(prompt="draw"),
        run_context=ContextWrapper(context=None),
        tool_executor=SimpleNamespace(),  # type: ignore[arg-type]
        agent_hooks=BaseAgentRunHooks(),
        streaming=True,
    )
    events = [event async for event in runner.step_until_done(2)]

    provider.text_chat.assert_awaited_once()
    assert runner.final_llm_resp == expected
    started = [event for event in events if event.type == "request.started"]
    assert started and started[0].streaming is False


@pytest.mark.asyncio
async def test_gemini_image_modal_ignores_downstream_streaming_response(provider):
    provider.provider_settings = {"streaming_response": True}
    provider.provider_config = {"gm_resp_image_modal": True}

    non_stream_config = await provider._prepare_query_config(
        {"model": "gemini-2.5-flash"},
        modalities=["TEXT", "IMAGE"],
        streaming=False,
    )

    assert non_stream_config.response_modalities == ["TEXT", "IMAGE"]
    with pytest.raises(ValueError, match="IMAGE"):
        await provider._prepare_query_config(
            {"model": "gemini-2.5-flash"},
            modalities=["TEXT", "IMAGE"],
            streaming=True,
        )
