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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "provider_config", "expected"),
    [
        (
            "models/gemini-3.5-flash-lite",
            {
                "gm_thinking_config": {"level": "HIGH"},
                "custom_extra_body": {"reasoning_effort": "minimal"},
            },
            types.ThinkingLevel.MINIMAL,
        ),
    ],
)
async def test_gemini_thinking_level_is_serialized_on_every_request(
    model, provider_config, expected
):
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = provider_config
    provider.provider_settings = {}
    provider.model_name = model
    provider.safety_settings = []

    first_config = await provider._prepare_query_config({"model": model})
    second_config = await provider._prepare_query_config({"model": model})

    assert first_config.thinking_config is not None
    assert second_config.thinking_config is not None
    assert first_config.thinking_config.model_dump(exclude_none=True) == {
        "thinking_level": expected,
    }
    assert second_config.thinking_config.model_dump(exclude_none=True) == {
        "thinking_level": expected,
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
        ("gemini-3.8-flash", {"gm_thinking_config": {"level": "MINIMAL"}}),
        ("gemini-2.5-flash", {"custom_extra_body": {"reasoning_effort": "high"}}),
    ],
)
async def test_gemini_omits_unset_or_unsupported_thinking_config(
    model, provider_config
):
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = provider_config
    provider.provider_settings = {}
    provider.model_name = "gemini-2.5-flash"
    provider.safety_settings = []

    config = await provider._prepare_query_config({"model": model})

    assert "thinking_config" not in config.model_dump(exclude_none=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_parameters", "max_output_tokens"),
    [({}, 256), ({"maxOutputTokens": 512}, 512)],
)
async def test_gemini_accepts_legacy_and_native_generation_parameters(
    request_parameters, max_output_tokens
):
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = {
        "custom_extra_body": {
            "max_tokens": 256,
            "stop": ["END"],
            "response_mime_type": "application/json",
        },
    }
    provider.provider_settings = {}
    provider.model_name = "gemini-3.7-flash"
    provider.safety_settings = []

    config = await provider._prepare_query_config(request_parameters)

    assert config.max_output_tokens == max_output_tokens
    assert config.stop_sequences == ["END"]
    assert config.response_mime_type == "application/json"


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_keeps_normal_user_first_history():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {"role": "user", "content": "first user turn"},
                {"role": "assistant", "content": "assistant turn"},
                {"role": "user", "content": "current user turn"},
            ]
        }
    )

    assert [type(content) for content in contents] == [
        types.UserContent,
        types.ModelContent,
        types.UserContent,
    ]
    assert contents[-1].parts is not None
    assert contents[-1].parts[-1].text == "current user turn"


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_preserves_user_model_history():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {"role": "user", "content": "user turn"},
                {"role": "assistant", "content": "assistant turn"},
            ]
        }
    )

    assert [type(content) for content in contents] == [
        types.UserContent,
        types.ModelContent,
    ]
    assert contents[-1].parts is not None
    assert contents[-1].parts[-1].text == "assistant turn"


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_resolves_local_history_image(tmp_path):
    image_path = tmp_path / "history.webp"
    image_bytes = (
        b"RIFF\x16\x00\x00\x00WEBPVP8L\x0a\x00\x00\x00"
        b"/\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07"
    )
    image_path.write_bytes(image_bytes)
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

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
async def test_gemini_prepare_conversation_resolves_url_history_audio(monkeypatch):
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
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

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


def test_gemini_extract_usage_counts_thoughts_and_tool_input_without_double_counting_cache():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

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


def test_gemini_extract_usage_without_cache_keeps_full_prompt_tokens():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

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


def test_gemini_extract_usage_counts_thinking_tokens_as_output():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

    usage_metadata = SimpleNamespace(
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
async def test_gemini_get_models_retries_transient_request_error(monkeypatch):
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
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.client = Mock(spec=AsyncClient, models=models)

    assert await provider.get_models() == ["gemini-a"]
    assert models.calls == 2


def _gemini_part(*, text=None, thought=None, function_call=None):
    return SimpleNamespace(
        text=text,
        thought=thought,
        function_call=function_call,
        inline_data=None,
        thought_signature=None,
    )


def _gemini_stream_chunk(
    *,
    text=None,
    thought=None,
    function_call=None,
    finish_reason=None,
    response_id="resp-1",
):
    """Build a minimal stand-in for a google-genai streaming chunk."""
    parts = []
    if text is not None:
        parts.append(_gemini_part(text=text))
    if thought is not None:
        parts.append(_gemini_part(text=thought, thought=True))
    if function_call is not None:
        parts.append(_gemini_part(function_call=function_call))
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(parts=parts),
                finish_reason=finish_reason,
            )
        ],
        text=text,
        response_id=response_id,
        usage_metadata=None,
    )


def _gemini_stream_provider():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = {}
    provider.provider_settings = {}
    provider.model_name = "gemini-3.7-flash"
    provider.chosen_api_key = "unused"
    provider.safety_settings = []
    provider.client = Mock(
        spec=AsyncClient,
        models=SimpleNamespace(generate_content_stream=lambda **kwargs: None),
        _api_client=SimpleNamespace(_http_options=types.HttpOptions(headers={})),
    )
    return provider


async def _drain_gemini_stream(provider, monkeypatch, chunks):
    async def fake_stream():
        for chunk in chunks:
            yield chunk

    async def generate_content_stream(**kwargs):
        return fake_stream()

    monkeypatch.setattr(
        provider.client.models, "generate_content_stream", generate_content_stream
    )
    return [
        response
        async for response in provider._query_stream(
            payloads={
                "messages": [{"role": "user", "content": "what's the weather?"}],
                "model": "gemini-3.7-flash",
            },
            tools=None,
        )
    ]


@pytest.mark.asyncio
async def test_gemini_stream_keeps_narration_emitted_before_tool_call(monkeypatch):
    """Narration streamed before a tool call must reach the final response.

    Regression test for the tool-call branch that used to build the final
    LLMResponse from the tool-call chunk alone and return immediately, leaving
    text the user had already seen out of the conversation history.
    """
    provider = _gemini_stream_provider()
    tool_call = SimpleNamespace(
        name="get_weather",
        args={"city": "Shenyang"},
        id="call-1",
        thought_signature=None,
    )

    responses = await _drain_gemini_stream(
        provider,
        monkeypatch,
        [
            _gemini_stream_chunk(text="Sure, let me check that for you."),
            _gemini_stream_chunk(function_call=tool_call),
        ],
    )

    final = responses[-1]
    assert final.is_chunk is False
    assert final.tools_call_name == ["get_weather"]
    plain_text = "".join(
        part.text
        for part in (final.result_chain.chain or [])
        if isinstance(part, Comp.Plain)
    )
    assert "Sure, let me check that for you." in plain_text


@pytest.mark.asyncio
async def test_gemini_stream_keeps_conversation_header_until_consumed(
    monkeypatch,
):
    """The conversation header must stay attached to the streaming request."""
    provider = _gemini_stream_provider()
    assert provider.client is not None
    shared_headers = provider.client._api_client._http_options.headers
    assert shared_headers is not None
    observed_headers: list[str | None] = []

    async def generate_content_stream(**kwargs):
        observed_headers.append(
            kwargs["config"].http_options.headers.get("x-astrbot-conversation-id")
        )

        async def fake_stream():
            yield _gemini_stream_chunk(text="ok")

        return fake_stream()

    monkeypatch.setattr(
        provider.client.models,
        "generate_content_stream",
        generate_content_stream,
    )
    responses = [
        response
        async for response in provider._query_stream(
            payloads={
                "messages": [{"role": "user", "content": "hello"}],
                "model": "gemini-3.7-flash",
            },
            tools=None,
            conversation_id="conversation-1",
        )
    ]

    assert responses[-1].completion_text == "ok"
    assert observed_headers == ["conversation-1"]
    assert shared_headers == {}


@pytest.mark.asyncio
async def test_gemini_stream_keeps_reasoning_from_tool_call_chunk(monkeypatch):
    """Reasoning on the tool-call chunk itself must not be overwritten."""
    provider = _gemini_stream_provider()
    tool_call = SimpleNamespace(
        name="get_weather",
        args={"city": "Shenyang"},
        id="call-1",
        thought_signature=None,
    )

    responses = await _drain_gemini_stream(
        provider,
        monkeypatch,
        [
            _gemini_stream_chunk(thought="weighing options"),
            _gemini_stream_chunk(function_call=tool_call, thought="deciding to call"),
        ],
    )

    final = responses[-1]
    assert final.reasoning_content == "weighing optionsdeciding to call"


@pytest.mark.asyncio
async def test_prepare_conversation_pairs_reused_ids_and_replays_tool_parts():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    messages = [{"role": "user", "content": "start"}]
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
        server, call = contents[i].parts
        assert server.text == "server output"
        assert call.thought_signature == b"sig"
        assert (call.function_call.name, call.function_call.id) == (name, "call_0")
        response = contents[i + 1].parts[0].function_response
        assert (response.name, response.id) == (name, "call_0")


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_gemini_thinking_usage_preserves_context_estimate(streaming):
    provider = _gemini_stream_provider()
    provider.model_name = "gemini-2.5-flash"
    provider.api_keys = ["unused"]
    response = types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.ModelContent(parts=[types.Part(text="Answer")]),
                finish_reason="STOP",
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
    provider.client.models.generate_content = query
    provider.client.models.generate_content_stream = stream_query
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
        "provider": provider,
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
    last_call = (stream_query if streaming else query).call_args
    sent_contents = last_call.kwargs["contents"]
    assert any(
        part.text == "Previous question"
        for content in sent_contents
        for part in content.parts
    )


@pytest.mark.asyncio
async def test_gemini_prepare_conversation_skips_undownloadable_images(monkeypatch):
    err = DownloadFileHTTPError("HTTP 400")
    resolver = AsyncMock(side_effect=[err, None, RuntimeError("boom")])
    monkeypatch.setattr(gemini_source, "resolve_media_ref_to_base64_data", resolver)
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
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
async def test_gemini_handle_api_error_masks_api_key_in_logs(monkeypatch):
    from google.genai.errors import APIError

    warning_calls: list[tuple] = []
    error_calls: list[tuple] = []
    monkeypatch.setattr(
        gemini_source.logger,
        "warning",
        lambda msg, *args, **kwargs: warning_calls.append((msg, args)),
    )
    monkeypatch.setattr(
        gemini_source.logger,
        "error",
        lambda msg, *args, **kwargs: error_calls.append((msg, args)),
    )
    monkeypatch.setattr(gemini_source.asyncio, "sleep", AsyncMock())

    key_a = "AIzaSyFakeSecretPrefixAlpha1234"
    key_b = "AIzaSyFakeSecretPrefixBeta5678"
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.chosen_api_key = key_a
    provider.provider_config = {}
    provider.set_key = lambda new_key: setattr(provider, "chosen_api_key", new_key)

    err = APIError(429, {"error": {"message": "rate limited"}})
    keys = [key_a, key_b]
    should_retry = await provider._handle_api_error(err, keys, key_a)
    assert should_retry is True
    assert len(warning_calls) == 1
    warn_rendered = warning_calls[0][0] % warning_calls[0][1]
    assert "1 remaining" in warn_rendered
    assert key_b[:12] not in warn_rendered
    assert key_a[:12] not in warn_rendered
    assert key_b[-4:] not in warn_rendered
    assert key_a[-4:] not in warn_rendered

    with pytest.raises(Exception, match="Gemini API rate limit"):
        await provider._handle_api_error(err, keys, key_b)
    assert len(error_calls) == 1
    err_rendered = (
        error_calls[0][0] % error_calls[0][1]
        if error_calls[0][1]
        else error_calls[0][0]
    )
    assert "No valid API keys remaining." in err_rendered
    assert key_b[:12] not in err_rendered
    assert key_b[-4:] not in err_rendered


@pytest.mark.asyncio
async def test_gemini_video_data_uri_bypasses_image_only_validation():
    import base64

    video_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    encoded_video = base64.b64encode(video_bytes).decode("ascii")
    video_data_uri = f"data:video/mp4;base64,{encoded_video}"
    upper_video_uri = f"DATA:VIDEO/MP4;BASE64,{encoded_video}"
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

    for candidate_uri in (video_data_uri, upper_video_uri):
        assembled = await provider.assemble_context(
            "describe this clip",
            image_urls=[candidate_uri],
        )
        assert assembled["role"] == "user"
        assert assembled["content"][1]["type"] == "image_url"
        assert assembled["content"][1]["image_url"]["url"] == video_data_uri

        contents = await provider._prepare_conversation({"messages": [assembled]})
        assert len(contents) == 1
        assert contents[0].parts is not None
        assert len(contents[0].parts) == 2
        video_part = contents[0].parts[1]
        assert video_part.inline_data is not None
        assert video_part.inline_data.mime_type == "video/mp4"
        assert video_part.inline_data.data == video_bytes

    assert await provider.encode_image_bs64(upper_video_uri) == video_data_uri

    # Malformed video payloads, unsupported video MIME types, and non-video
    # data URIs are rejected in strict mode and skipped cleanly in conversations.
    invalid_uris = (
        f"data:video/mp4;base64,{base64.b64encode(b'not-a-video').decode('ascii')}",
        f"data:video/x-bogus;base64,{encoded_video}",
        f"data:text/plain;base64,{base64.b64encode(b'hello').decode('ascii')}",
    )
    for bad_uri in invalid_uris:
        bad_assembled = await provider.assemble_context("keep", image_urls=[bad_uri])
        assert bad_assembled["content"] == [{"type": "text", "text": "keep"}]
        bad_contents = await provider._prepare_conversation(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "keep"},
                            {"type": "image_url", "image_url": {"url": bad_uri}},
                        ],
                    }
                ]
            }
        )
        assert [p.text for p in bad_contents[0].parts or []] == ["keep"]
        with pytest.raises(ValueError):
            await provider.encode_image_bs64(bad_uri)
