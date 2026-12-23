from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from google.genai import types
from google.genai.client import AsyncClient
from google.genai.errors import APIError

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
    contents = await provider._prepare_conversation(
        {"messages": messages}, client=Mock(spec=AsyncClient)
    )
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
        },
        client=Mock(spec=AsyncClient),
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
        },
        client=Mock(spec=AsyncClient),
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
async def test_gemini_prepare_conversation_inlines_office_file_and_skips_unsupported(
    tmp_path,
):
    docx_path = tmp_path / "hash_without_ext"
    docx_bytes = b"PK\x03\x04fake-docx-content"
    docx_path.write_bytes(docx_bytes)
    zip_path = tmp_path / "archive.zip"
    zip_path.write_bytes(b"PK\x03\x04archive")
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Summarize this"},
                        {
                            "type": "file_url",
                            "file_url": {
                                "url": str(docx_path),
                                "name": "report.docx",
                            },
                        },
                        {
                            "type": "file_url",
                            "file_url": {
                                "url": str(zip_path),
                                "name": "archive.zip",
                            },
                        },
                    ],
                }
            ]
        },
        client=Mock(spec=AsyncClient),
    )

    assert contents[0].parts is not None
    assert len(contents[0].parts) == 2
    file_part = contents[0].parts[1]
    assert file_part.inline_data is not None
    assert (
        file_part.inline_data.mime_type
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert file_part.inline_data.data == docx_bytes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "size", "mime_type"),
    [
        # The spreadsheet fits inline alone, but not after the 12-byte MP4.
        (
            "budget.xlsx",
            24,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        # The MOV exceeds the document limit but fits within the video limit.
        ("large.mov", 128, "video/mov"),
    ],
)
async def test_gemini_prepare_conversation_inlines_mp4_and_uploads_next_file(
    tmp_path, monkeypatch, filename, size, mime_type
):
    monkeypatch.setattr(gemini_source, "GEMINI_INLINE_FILE_MAX_BYTES", 32)
    monkeypatch.setattr(gemini_source, "GEMINI_FILE_MAX_BYTES", 64)
    monkeypatch.setattr(gemini_source, "GEMINI_VIDEO_MAX_BYTES", 256)
    monkeypatch.setattr(gemini_source.asyncio, "sleep", AsyncMock())

    clip = tmp_path / "clip.mp4"
    clip_bytes = b"\x00\x00\x00\x18ftypmp42"
    clip.write_bytes(clip_bytes)
    attachment = tmp_path / filename
    attachment.write_bytes(b"0" * size)

    name = "files/test-upload"
    uri = f"https://generativelanguage.googleapis.com/v1beta/{name}"
    client = Mock(spec=AsyncClient)
    client.files.upload = AsyncMock(
        return_value=types.File(name=name, state=types.FileState.PROCESSING)
    )
    client.files.get = AsyncMock(
        return_value=types.File(
            uri=uri, mime_type=mime_type, state=types.FileState.ACTIVE
        )
    )
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.timeout = 30
    parts = [
        {"type": "file_url", "file_url": {"url": str(path), "name": path.name}}
        for path in (clip, attachment)
    ]
    contents = await provider._prepare_conversation(
        {"messages": [{"role": "user", "content": parts}]}, client=client
    )

    client.files.upload.assert_awaited_once_with(
        file=attachment,
        config=types.UploadFileConfig(mime_type=mime_type, display_name=filename),
    )
    client.files.get.assert_awaited_once_with(name=name)
    inline, uploaded = contents[0].parts
    assert inline.inline_data == types.Blob(data=clip_bytes, mime_type="video/mp4")
    assert uploaded.file_data == types.FileData(file_uri=uri, mime_type=mime_type)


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

    contents = await provider._prepare_conversation(
        {"messages": messages}, client=Mock(spec=AsyncClient)
    )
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


GEMINI_CORRUPT_FILE_ERROR = (
    "Unable to process input: the file or media data is empty, corrupted, or malformed."
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_stage", "error_message", "expect_fallback"),
    [
        ("generate", "Unsupported MIME type", True),
        ("open", "Unsupported MIME type", True),
        (
            "generate",
            "Unable to process input: file data and URI are both empty.",
            True,
        ),
        ("generate", GEMINI_CORRUPT_FILE_ERROR, True),
        ("first_chunk", GEMINI_CORRUPT_FILE_ERROR, True),
        ("generate", "Invalid generation_config.response_mime_type", False),
        ("first_chunk", "Invalid generation_config.response_mime_type", False),
        ("after_chunk", "Unsupported MIME type", False),
    ],
)
async def test_gemini_only_falls_back_on_file_input_errors(
    streaming_provider, tmp_path, error_stage, error_message, expect_fallback
):
    docx_path = tmp_path / "report.docx"
    docx_path.write_bytes(b"PK\x03\x04fake-docx")
    provider = streaming_provider
    seen_contents: list[list[types.Content]] = []

    async def fake_generate_content(*, model, contents, config):
        seen_contents.append(contents)
        if len(seen_contents) == 1:
            raise APIError(400, {"error": {"message": error_message}})
        return SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                text="ok via tool hint",
                                thought=False,
                                function_call=None,
                                inline_data=None,
                                thought_signature=None,
                            )
                        ]
                    ),
                    finish_reason=types.FinishReason.STOP,
                )
            ],
            response_id="resp-fallback",
            usage_metadata=None,
        )

    async def fake_generate_content_stream(*, model, contents, config):
        seen_contents.append(contents)
        if error_stage == "open" and len(seen_contents) == 1:
            raise APIError(400, {"error": {"message": error_message}})

        async def _gen():
            if len(seen_contents) == 1:
                if error_stage == "after_chunk":
                    yield _gemini_stream_chunk(types.Part(text="partial"))
                raise APIError(400, {"error": {"message": error_message}})
            yield _gemini_stream_chunk(types.Part(text="ok via tool hint"))

        return _gen()

    provider.client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=fake_generate_content,
            generate_content_stream=fake_generate_content_stream,
        )
    )

    payloads = {
        "model": "gemini-2.5-flash",
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Summarize"},
                    {
                        "type": "text",
                        "text": f"[File Attachment: name report.docx, path {docx_path}]",
                    },
                    {
                        "type": "file_url",
                        "file_url": {"url": str(docx_path), "name": "report.docx"},
                    },
                ],
            }
        ],
    }

    expected = (
        nullcontext()
        if expect_fallback
        else pytest.raises(APIError, match=error_message)
    )
    with expected:
        if error_stage != "generate":
            responses = [
                resp
                async for resp in provider._query_stream(payloads=payloads, tools=None)
            ]
            final = responses[-1]
        else:
            final = await provider._query(payloads=payloads, tools=None)

    if not expect_fallback:
        assert len(seen_contents) == 1
        return

    assert final.completion_text == "ok via tool hint"
    assert len(seen_contents) == 2
    assert any(p.inline_data is not None for p in seen_contents[0][0].parts or [])
    assert all(p.inline_data is None for p in seen_contents[1][0].parts or [])
    assert any(
        "[File Attachment: name report.docx" in (p.text or "")
        for p in seen_contents[1][0].parts or []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_config", "expected"),
    [
        ({"gm_media_resolution": "LOW"}, types.MediaResolution.MEDIA_RESOLUTION_LOW),
        (
            {"gm_media_resolution": "MEDIUM"},
            types.MediaResolution.MEDIA_RESOLUTION_MEDIUM,
        ),
        ({"gm_media_resolution": "HIGH"}, types.MediaResolution.MEDIA_RESOLUTION_HIGH),
        ({"gm_media_resolution": "AUTO"}, None),
        ({}, None),
        ({"gm_media_resolution": "INVALID"}, None),
    ],
)
async def test_gemini_media_resolution_config_and_default_omission(
    provider_config, expected
):
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = provider_config
    provider.provider_settings = {}
    provider.model_name = "gemini-4-hydrogen"
    provider.safety_settings = []

    config = await provider._prepare_query_config({"model": "gemini-4-hydrogen"})
    dumped = config.model_dump(exclude_none=True)

    if expected is None:
        assert "media_resolution" not in dumped
    else:
        assert dumped["media_resolution"] == expected


@pytest.mark.asyncio
async def test_gemini_media_resolution_extra_body_override():
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.provider_config = {
        "gm_media_resolution": "LOW",
        "custom_extra_body": {"mediaResolution": "HIGH"},
    }
    provider.provider_settings = {}
    provider.model_name = "gemini-4-hydrogen"
    provider.safety_settings = []

    config = await provider._prepare_query_config({"model": "gemini-4-hydrogen"})
    assert config.media_resolution == types.MediaResolution.MEDIA_RESOLUTION_HIGH

    provider.provider_config = {
        "gm_media_resolution": "HIGH",
        "custom_extra_body": {"media_resolution": "AUTO"},
    }
    cleared = await provider._prepare_query_config({"model": "gemini-4-hydrogen"})
    assert "media_resolution" not in cleared.model_dump(exclude_none=True)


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
        },
        client=Mock(spec=AsyncClient),
    )
    assert [p.text for p in contents[0].parts or []] == ["keep"]
    assert [p.text for p in contents[2].parts or []] == [" "]
    with pytest.raises(RuntimeError, match="boom"):
        await provider._prepare_conversation(
            {"messages": [{"role": "user", "content": [img]}]},
            client=Mock(spec=AsyncClient),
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
        },
        client=Mock(spec=AsyncClient),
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
        },
        client=Mock(spec=AsyncClient),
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
        },
        client=Mock(spec=AsyncClient),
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
