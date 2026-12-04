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
        },
        client=Mock(spec=AsyncClient),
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
        },
        client=Mock(spec=AsyncClient),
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
        },
        client=Mock(spec=AsyncClient),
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
async def test_gemini_prepare_conversation_uploads_large_office_file_via_files_api(
    tmp_path,
    monkeypatch,
):
    xlsx_path = tmp_path / "budget.xlsx"
    xlsx_path.write_bytes(b"0" * 64)
    monkeypatch.setattr(gemini_source, "GEMINI_INLINE_FILE_MAX_BYTES", 32)
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    monkeypatch.setattr(gemini_source.asyncio, "sleep", fake_sleep)

    upload_calls: list[tuple] = []
    get_calls: list[str] = []

    async def fake_upload(*, file, config):
        upload_calls.append((file, config))
        return SimpleNamespace(
            name="files/abc123",
            uri="https://generativelanguage.googleapis.com/v1beta/files/abc123",
            mime_type=config.mime_type,
            state=types.FileState.PROCESSING,
        )

    async def fake_get(*, name):
        get_calls.append(name)
        return SimpleNamespace(
            name=name,
            uri="https://generativelanguage.googleapis.com/v1beta/files/abc123",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            state=types.FileState.ACTIVE,
        )

    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.timeout = 30
    request_client = SimpleNamespace(
        files=SimpleNamespace(upload=fake_upload, get=fake_get),
    )

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Analyze sheet"},
                        {
                            "type": "file_url",
                            "file_url": {
                                "url": str(xlsx_path),
                                "name": "budget.xlsx",
                            },
                        },
                    ],
                }
            ]
        },
        client=request_client,
    )

    assert len(upload_calls) == 1
    assert upload_calls[0][0] == xlsx_path
    assert (
        upload_calls[0][1].mime_type
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert get_calls == ["files/abc123"]
    assert sleep_calls == [1]
    assert contents[0].parts is not None
    file_part = contents[0].parts[1]
    assert file_part.file_data is not None
    assert (
        file_part.file_data.file_uri
        == "https://generativelanguage.googleapis.com/v1beta/files/abc123"
    )
    assert (
        file_part.file_data.mime_type
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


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

    contents = await provider._prepare_conversation(
        {"messages": messages}, client=Mock(spec=AsyncClient)
    )
    for i, name in ((1, "first"), (3, "second")):
        server, call = contents[i].parts
        assert server.text == "server output"
        assert call.thought_signature == b"sig"
        assert (call.function_call.name, call.function_call.id) == (name, "call_0")
        response = contents[i + 1].parts[0].function_response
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
        ("generate", "Unable to process input: file data and URI are both empty.", True),
        ("generate", GEMINI_CORRUPT_FILE_ERROR, True),
        ("first_chunk", GEMINI_CORRUPT_FILE_ERROR, True),
        ("generate", "Invalid generation_config.response_mime_type", False),
        ("first_chunk", "Invalid generation_config.response_mime_type", False),
        ("after_chunk", "Unsupported MIME type", False),
    ],
)
async def test_gemini_only_falls_back_on_file_input_errors(
    tmp_path, error_stage, error_message, expect_fallback
):
    docx_path = tmp_path / "report.docx"
    docx_path.write_bytes(b"PK\x03\x04fake-docx")
    provider = _gemini_stream_provider()
    seen_contents: list[list[types.Content]] = []

    async def fake_generate_content(*, model, contents, config):
        seen_contents.append(contents)
        if len(seen_contents) == 1:
            raise APIError(400, {"error": {"message": error_message}})
        return SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[SimpleNamespace(text="ok via tool hint", thought=False, function_call=None, inline_data=None, thought_signature=None)]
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
                    yield _gemini_stream_chunk(text="partial")
                raise APIError(400, {"error": {"message": error_message}})
            yield _gemini_stream_chunk(text="ok via tool hint")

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
        nullcontext() if expect_fallback else pytest.raises(APIError, match=error_message)
    )
    with expected:
        if error_stage != "generate":
            responses = [
                resp async for resp in provider._query_stream(payloads=payloads, tools=None)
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
async def test_gemini_prepare_conversation_handles_video_inline_and_files_api(
    tmp_path,
    monkeypatch,
):
    mp4_path = tmp_path / "clip.mp4"
    mp4_bytes = b"\x00\x00\x00\x18ftypmp42"
    mp4_path.write_bytes(mp4_bytes)
    mov_path = tmp_path / "large.mov"
    mov_path.write_bytes(b"0" * 128)

    monkeypatch.setattr(gemini_source, "GEMINI_INLINE_FILE_MAX_BYTES", 32)
    monkeypatch.setattr(gemini_source, "GEMINI_FILE_MAX_BYTES", 64)
    monkeypatch.setattr(gemini_source, "GEMINI_VIDEO_MAX_BYTES", 256)

    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(gemini_source.asyncio, "sleep", fake_sleep)

    async def fake_upload(*, file, config):
        assert file == mov_path
        assert config.mime_type == "video/mov"
        return SimpleNamespace(
            name="files/vid-1",
            uri="https://generativelanguage.googleapis.com/v1beta/files/vid-1",
            mime_type=config.mime_type,
            state=types.FileState.PROCESSING,
        )

    async def fake_get(*, name):
        assert name == "files/vid-1"
        return SimpleNamespace(
            name=name,
            uri="https://generativelanguage.googleapis.com/v1beta/files/vid-1",
            mime_type="video/mov",
            state=types.FileState.ACTIVE,
        )

    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    provider.timeout = 30
    request_client = SimpleNamespace(
        files=SimpleNamespace(upload=fake_upload, get=fake_get),
    )

    contents = await provider._prepare_conversation(
        {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Describe these videos"},
                        {
                            "type": "file_url",
                            "file_url": {"url": str(mp4_path), "name": "clip.mp4"},
                        },
                        {
                            "type": "file_url",
                            "file_url": {"url": str(mov_path), "name": "large.mov"},
                        },
                    ],
                }
            ]
        },
        client=request_client,
    )

    assert contents[0].parts is not None
    assert len(contents[0].parts) == 3
    assert contents[0].parts[1].inline_data is not None
    assert contents[0].parts[1].inline_data.mime_type == "video/mp4"
    assert contents[0].parts[1].inline_data.data == mp4_bytes
    assert contents[0].parts[2].file_data is not None
    assert (
        contents[0].parts[2].file_data.file_uri
        == "https://generativelanguage.googleapis.com/v1beta/files/vid-1"
    )
    assert contents[0].parts[2].file_data.mime_type == "video/mov"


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
