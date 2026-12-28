import logging
from unittest.mock import MagicMock

import httpx
import openai
import pytest

import astrbot.core.core_lifecycle  # noqa: F401
import astrbot.core.provider.sources.request_retry as request_retry
from astrbot.core.config.runtime import MessageConfig, current_message_config
from astrbot.core.knowledge_base.kb_helper import (
    RateLimiter,
    _repair_and_translate_chunk_with_retry,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial
from astrbot.core.provider.sources.request_retry import retry_provider_request


def _make_503_error() -> openai.InternalServerError:
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(503, request=request)
    return openai.InternalServerError(
        "No available accounts",
        response=response,
        body={"error": {"message": "No available accounts", "type": "api_error"}},
    )


def _make_openai_provider() -> ProviderOpenAIOfficial:
    return ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["test-key"],
        },
        provider_settings={},
    )


@pytest.mark.asyncio
async def test_retry_provider_request_uses_configured_max_retries(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    calls = 0

    async def request():
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("temporary connection failure")

    with pytest.raises(httpx.ConnectError):
        await retry_provider_request(
            "Test",
            request,
            max_attempts=2,
        )

    assert calls == 2

    assert "temporary connection failure" in caplog.text


@pytest.mark.asyncio
async def test_provider_test_does_not_retry_on_retryable_error(monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_openai_provider()
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_503_error()

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    token = current_message_config.set(
        MessageConfig(
            umo="test:FriendMessage:1",
            config={"agent": {"config": {"model": {"request_max_retries": 5}}}},  # type: ignore[arg-type]
            context=MagicMock(),
            override_paths=frozenset(),
        )
    )
    try:
        with pytest.raises(openai.InternalServerError):
            await provider.test()
    finally:
        current_message_config.reset(token)
        await provider.terminate()

    assert calls == 1
    assert "retrying" not in caplog.text


@pytest.mark.asyncio
async def test_kb_chunk_repair_does_not_stack_transport_retries(monkeypatch):
    from astrbot.core.exceptions import KnowledgeBaseUploadError

    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_openai_provider()
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_503_error()

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    try:
        with pytest.raises(KnowledgeBaseUploadError) as exc_info:
            await _repair_and_translate_chunk_with_retry(
                "raw chunk",
                provider,
                RateLimiter(0),
                max_retries=2,
            )
    finally:
        await provider.terminate()

    assert exc_info.value.stage == "cleaning"
    assert calls == 3


def _make_kb_provider(reply_or_side_effect) -> MagicMock:
    from unittest.mock import AsyncMock

    from astrbot.core.provider.entities import LLMResponse
    from astrbot.core.provider.provider import Provider as LLMProvider

    provider = MagicMock(spec=LLMProvider)
    if callable(reply_or_side_effect):
        provider.text_chat = AsyncMock(side_effect=reply_or_side_effect)
    else:
        provider.text_chat = AsyncMock(
            return_value=LLMResponse(
                role="assistant", completion_text=reply_or_side_effect
            )
        )
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_output",
    [
        "plain text without tags",
        "<repaired_text>partial chunk without closing tag",
        "<repaired_text>   </repaired_text>",
        "<discard_chunk /><repaired_text>mixed</repaired_text>",
        "<repaired_text>ok</repaired_text><repaired_text>truncated",
        "<repaired_text>ok</repaired_text><repaired_text",
        "<repaired_text>body</discard_chunk></repaired_text>",
        "<repaired_text>body<repaired_text /></repaired_text>",
        "<repaired_text>body<discard_chunk /></repaired_text>",
    ],
)
async def test_kb_chunk_repair_retries_invalid_format_and_recovers(bad_output):
    from astrbot.core.provider.entities import LLMResponse

    prompts: list[str] = []

    async def fake_text_chat(*, prompt, **kwargs):
        prompts.append(prompt)
        text = (
            bad_output
            if len(prompts) == 1
            else "<repaired_text>cleaned body</repaired_text>"
        )
        return LLMResponse(role="assistant", completion_text=text)

    result = await _repair_and_translate_chunk_with_retry(
        "raw chunk", _make_kb_provider(fake_text_chat), RateLimiter(0)
    )
    assert result == ["cleaned body"]
    assert len(prompts) == 2
    assert "FORMAT ERROR" in prompts[1]


@pytest.mark.asyncio
async def test_kb_chunk_repair_default_five_attempts_and_sole_discard():
    from unittest.mock import AsyncMock

    from astrbot.core.exceptions import KnowledgeBaseUploadError
    from astrbot.core.knowledge_base.kb_helper import KBHelper

    assert (
        await _repair_and_translate_chunk_with_retry(
            "ads only", _make_kb_provider("  <discard_chunk />  "), RateLimiter(0)
        )
        == []
    )

    bad_provider = _make_kb_provider("no tags at all")
    with pytest.raises(KnowledgeBaseUploadError) as exc_info:
        await _repair_and_translate_chunk_with_retry(
            "raw chunk", bad_provider, RateLimiter(0)
        )
    assert exc_info.value.stage == "cleaning"
    assert bad_provider.text_chat.await_count == 5

    helper = KBHelper.__new__(KBHelper)
    helper.prov_mgr = MagicMock()
    helper.chunker = MagicMock()
    helper.chunker.chunk = AsyncMock(return_value=["fallback"])
    for provider_id, mock_provider in [
        ("clean-model", _make_kb_provider("no tags at all")),
        (None, None),
    ]:
        helper.prov_mgr.get_provider_by_id = AsyncMock(return_value=mock_provider)
        with pytest.raises(KnowledgeBaseUploadError) as outer_exc:
            await helper._clean_and_rechunk_content(
                content="hello world",
                url="https://example.com",
                enable_cleaning=True,
                cleaning_provider_id=provider_id,
                repair_max_rpm=0,
            )
        assert outer_exc.value.stage == "cleaning"
        helper.chunker.chunk.assert_not_awaited()


@pytest.mark.asyncio
async def test_kb_cleaning_cancels_sibling_chunks_on_failure():
    import asyncio
    from unittest.mock import AsyncMock

    from astrbot.core.exceptions import KnowledgeBaseUploadError
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.provider.entities import LLMResponse

    helper = KBHelper.__new__(KBHelper)
    helper.prov_mgr = MagicMock()
    helper.chunker = MagicMock()
    helper.chunker.chunk = AsyncMock(return_value=["fallback"])
    sibling_cancelled = asyncio.Event()

    async def slow_or_fail_chat(*, prompt, **kwargs):
        if "first chunk" in prompt:
            return LLMResponse(role="assistant", completion_text="bad format")
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            sibling_cancelled.set()
            raise
        return LLMResponse(
            role="assistant", completion_text="<repaired_text>late</repaired_text>"
        )

    helper.prov_mgr.get_provider_by_id = AsyncMock(
        return_value=_make_kb_provider(slow_or_fail_chat)
    )
    with pytest.raises(KnowledgeBaseUploadError) as cancel_exc:
        await helper._clean_and_rechunk_content(
            content="first chunk\n\nsecond chunk",
            url="https://example.com",
            enable_cleaning=True,
            cleaning_provider_id="clean-model",
            repair_max_rpm=0,
            chunk_size=12,
            chunk_overlap=0,
        )
    assert cancel_exc.value.stage == "cleaning"
    assert sibling_cancelled.is_set()


@pytest.mark.asyncio
async def test_chat_request_uses_active_message_config_retry_limit(monkeypatch):
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    provider = _make_openai_provider()
    calls = 0

    async def failing_create(**kwargs):
        nonlocal calls
        calls += 1
        raise _make_503_error()

    monkeypatch.setattr(provider.client.chat.completions, "create", failing_create)
    token = current_message_config.set(
        MessageConfig(
            umo="test:FriendMessage:1",
            config={"agent": {"config": {"model": {"request_max_retries": 2}}}},  # type: ignore[arg-type]
            context=MagicMock(),
            override_paths=frozenset(),
        )
    )
    try:
        with pytest.raises(openai.InternalServerError):
            await provider.text_chat(prompt="hi")
        assert calls == 2

        with pytest.raises(openai.InternalServerError):
            await provider.text_chat(prompt="hi", request_max_retries=1)
        assert calls == 3
    finally:
        current_message_config.reset(token)
        await provider.terminate()
