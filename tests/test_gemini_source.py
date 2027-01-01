from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from google.genai import types
from google.genai.client import AsyncClient

import astrbot.core.message.components as Comp
import astrbot.core.provider.sources.gemini_source as gemini_source
import astrbot.core.provider.sources.request_retry as request_retry
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.astr_agent_runtime.history import save_agent_history
from astrbot.core.db.po import Conversation
from astrbot.core.exceptions import EmptyModelOutputError
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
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
async def test_gemini_query_extracts_grounding_and_url_context_sources(
    streaming_provider, monkeypatch
):
    """Non-streaming responses expose deduplicated grounding and URL context sources."""
    candidate = types.Candidate(
        content=types.Content(
            role="model",
            parts=[types.Part.from_text(text="AstrBot release summary")],
        ),
        finish_reason=types.FinishReason.STOP,
        grounding_metadata=types.GroundingMetadata(
            grounding_chunks=[
                types.GroundingChunk(
                    web=types.GroundingChunkWeb(
                        uri="https://vertexaisearch.cloud.google.com/grounding-api-redirect/a",
                        title="AstrBot Docs",
                    )
                ),
                types.GroundingChunk(
                    web=types.GroundingChunkWeb(
                        uri="https://vertexaisearch.cloud.google.com/grounding-api-redirect/a",
                        title="Duplicate",
                    )
                ),
            ]
        ),
        url_context_metadata=types.UrlContextMetadata(
            url_metadata=[
                types.UrlMetadata(
                    retrieved_url="https://docs.astrbot.app/guide",
                    url_retrieval_status=types.UrlRetrievalStatus.URL_RETRIEVAL_STATUS_SUCCESS,
                ),
                types.UrlMetadata(
                    retrieved_url="https://docs.astrbot.app/failed",
                    url_retrieval_status=types.UrlRetrievalStatus.URL_RETRIEVAL_STATUS_ERROR,
                ),
            ]
        ),
    )
    response = types.GenerateContentResponse(
        candidates=[candidate],
        response_id="resp-grounding",
    )

    async def generate_content(**kwargs):
        return response

    monkeypatch.setattr(
        streaming_provider.client.models,
        "generate_content",
        generate_content,
        raising=False,
    )
    llm_response = await streaming_provider._query(
        payloads={
            "messages": [{"role": "user", "content": "check AstrBot docs"}],
            "model": "gemini-3.7-flash",
        },
        tools=None,
    )

    assert llm_response.web_search_sources == [
        {
            "index": "1",
            "url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/a",
            "title": "AstrBot Docs",
        },
        {
            "index": "2",
            "url": "https://docs.astrbot.app/guide",
            "title": "https://docs.astrbot.app/guide",
        },
    ]


@pytest.mark.asyncio
async def test_gemini_stream_collects_grounding_sources_across_chunks(
    streaming_provider, monkeypatch
):
    """Streaming responses aggregate incremental grounding chunks including contentless tail chunks."""
    first_chunk = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text="Part 1. ")],
                ),
                finish_reason=types.FinishReason.STOP,
                grounding_metadata=types.GroundingMetadata(
                    grounding_chunks=[
                        types.GroundingChunk(
                            web=types.GroundingChunkWeb(
                                uri="https://vertexaisearch.cloud.google.com/grounding-api-redirect/1",
                                title="Source 1",
                            )
                        )
                    ]
                ),
            )
        ],
        response_id="resp-stream",
    )
    tail_chunk = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=None,
                finish_reason=types.FinishReason.STOP,
                grounding_metadata=types.GroundingMetadata(
                    grounding_chunks=[
                        types.GroundingChunk(
                            web=types.GroundingChunkWeb(
                                uri="https://vertexaisearch.cloud.google.com/grounding-api-redirect/2",
                                title="Source 2",
                            )
                        )
                    ]
                ),
            )
        ],
        response_id="resp-stream",
    )

    responses = await _drain_gemini_stream(
        streaming_provider,
        monkeypatch,
        [first_chunk, tail_chunk],
    )

    final = responses[-1]
    assert final.is_chunk is False
    assert final.web_search_sources == [
        {
            "index": "1",
            "url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/1",
            "title": "Source 1",
        },
        {
            "index": "2",
            "url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/2",
            "title": "Source 2",
        },
    ]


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
