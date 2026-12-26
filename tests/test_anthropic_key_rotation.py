"""Regression tests for Anthropic/Kimi Code API key rotation.

Previously the adapter built its SDK client once with ``api_keys[0]`` and
``set_key()`` only updated a string attribute, so every remaining key in the
provider config was ignored even after an authentication failure.
"""

import asyncio
import inspect
from types import SimpleNamespace

import pytest
from anthropic import (
    AuthenticationError,
    BadRequestError,
    PermissionDeniedError,
    RateLimitError,
)
from anthropic import _base_client as anthropic_base_client
from anthropic.types import Message, MessageDeltaUsage, TextBlock, Usage

import astrbot.core.provider.sources.anthropic_source as anthropic_source
import astrbot.core.provider.sources.kimi_code_source as kimi_code_source
import astrbot.core.provider.sources.minimax_token_plan_source as minimax_source
import astrbot.core.provider.sources.request_retry as request_retry
import astrbot.core.provider.sources.xiaomi_token_plan_source as xiaomi_source
from astrbot.core import db_helper

sdk_httpx = getattr(
    anthropic_base_client, "httpx", getattr(anthropic_base_client, "httpx2", None)
)


@pytest.fixture(autouse=True)
def _isolate_usage_writer(monkeypatch):
    """Keep request accounting away from the global sqlite writer."""
    monkeypatch.setattr(
        db_helper, "chat_usage_writer", SimpleNamespace(enqueue=lambda record: None)
    )


def _status_error(exc_type, status_code: int):
    request = sdk_httpx.Request("POST", "https://api.anthropic.test/v1/messages")
    response = sdk_httpx.Response(status_code, request=request)
    return exc_type(f"status {status_code}", response=response, body=None)


def _message(text: str = "ok") -> Message:
    return Message(
        id="msg_1",
        content=[TextBlock(text=text, type="text")],
        model="claude-test",
        role="assistant",
        stop_reason="end_turn",
        stop_sequence=None,
        type="message",
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def _sse_events(text: str) -> list[SimpleNamespace]:
    """Minimal raw-SSE event sequence accepted by the real stream parser."""
    return [
        SimpleNamespace(
            type="message_start",
            message=SimpleNamespace(
                id="msg_stream", usage=Usage(input_tokens=1, output_tokens=1)
            ),
        ),
        SimpleNamespace(
            type="content_block_start",
            index=0,
            content_block=SimpleNamespace(type="text"),
        ),
        SimpleNamespace(
            type="content_block_delta",
            index=0,
            delta=SimpleNamespace(type="text_delta", text=text),
        ),
        SimpleNamespace(type="content_block_stop", index=0),
        SimpleNamespace(
            type="message_delta",
            delta=SimpleNamespace(stop_reason="end_turn"),
            usage=MessageDeltaUsage(output_tokens=1),
        ),
        SimpleNamespace(type="message_stop"),
    ]


def _make_provider(
    monkeypatch,
    behavior,
    keys=("bad-key", "good-key"),
    cls=None,
    models_behavior=None,
    custom_headers=None,
):
    """Create a provider whose fake SDK clients apply ``behavior(api_key)``."""
    created = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.closed = False
            self.messages = SimpleNamespace(create=self._create)
            self.models = SimpleNamespace(list=self._list)
            created.append(self)

        async def close(self):
            self.closed = True

        @staticmethod
        async def _resolve(result):
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, Exception):
                raise result
            return result

        async def _create(self, **kwargs):
            if "stream" in inspect.signature(behavior).parameters:
                result = behavior(self.kwargs["api_key"], stream=kwargs.get("stream"))
            else:
                result = behavior(self.kwargs["api_key"])
            return await self._resolve(result)

        async def _list(self):
            if models_behavior is None:
                return SimpleNamespace(data=[])
            return await self._resolve(models_behavior(self.kwargs["api_key"]))

    monkeypatch.setattr(anthropic_source, "AsyncAnthropic", FakeClient)
    provider_cls = cls or anthropic_source.ProviderAnthropic
    provider = provider_cls(
        provider_config={
            "id": "anthropic-test",
            "type": "anthropic_chat_completion",
            "model": "claude-test",
            "key": list(keys),
            "api_base": "https://api.anthropic.test",
            **({"custom_headers": custom_headers} if custom_headers else {}),
        },
        provider_settings={},
    )
    return provider, created


@pytest.mark.asyncio
async def test_set_key_rebuilds_client_and_api_key_header(monkeypatch):
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    old_client = provider.client

    provider.set_key("good-key")
    # Let the scheduled close of the replaced client run.
    await asyncio.sleep(0)

    assert provider.chosen_api_key == "good-key"
    assert provider.get_current_key() == "good-key"
    assert provider.client is not old_client
    assert provider.client.kwargs["api_key"] == "good-key"
    assert provider.client.kwargs["default_headers"]["X-Api-Key"] == "good-key"
    assert old_client.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc_type", "status_code"),
    [
        (AuthenticationError, 401),
        (PermissionDeniedError, 403),
        (RateLimitError, 429),
    ],
)
async def test_query_rotates_to_remaining_key_on_key_error(
    monkeypatch, exc_type, status_code
):
    calls = []

    def behavior(key):
        calls.append(key)
        if key == "bad-key":
            return _status_error(exc_type, status_code)
        return _message("recovered")

    provider, _ = _make_provider(monkeypatch, behavior)

    response = await provider._query(
        {"model": "claude-test", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "recovered"
    assert calls == ["bad-key", "good-key"]
    assert provider.chosen_api_key == "good-key"
    assert provider.client.kwargs["api_key"] == "good-key"


@pytest.mark.asyncio
async def test_query_raises_after_every_key_is_rejected(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(AuthenticationError, 401)

    provider, _ = _make_provider(monkeypatch, behavior)

    with pytest.raises(AuthenticationError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["bad-key", "good-key"]


@pytest.mark.asyncio
async def test_query_does_not_rotate_on_non_credential_error(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(BadRequestError, 400)

    provider, _ = _make_provider(monkeypatch, behavior)

    with pytest.raises(BadRequestError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["bad-key"]
    assert provider.chosen_api_key == "bad-key"


@pytest.mark.asyncio
async def test_query_with_single_key_does_not_rebuild_client(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(AuthenticationError, 401)

    provider, _ = _make_provider(monkeypatch, behavior, keys=["only-key"])
    client = provider.client

    with pytest.raises(AuthenticationError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["only-key"]
    assert provider.client is client


@pytest.mark.asyncio
async def test_query_stream_rotates_key_before_first_chunk(monkeypatch):
    """Real SSE parsing path: a rejected key is swapped before any chunk."""
    seen = []

    def behavior(key, stream=False):
        seen.append(key)
        if key == "bad-key":
            return _status_error(AuthenticationError, 401)

        async def events():
            for event in _sse_events("recovered"):
                yield event

        return events()

    provider, _ = _make_provider(monkeypatch, behavior)

    responses = [
        response
        async for response in provider._query_stream(
            {"model": "claude-test", "messages": []}, None
        )
    ]

    assert seen == ["bad-key", "good-key"]
    assert responses[-1].completion_text == "recovered"
    assert provider.chosen_api_key == "good-key"


@pytest.mark.asyncio
async def test_query_stream_never_replays_partial_answer_with_new_key(monkeypatch):
    """A mid-stream failure after a text chunk must not rotate and replay."""
    seen = []

    def behavior(key, stream=False):
        seen.append(key)

        async def events():
            for event in _sse_events("part")[:3]:  # includes one text_delta chunk
                yield event
            raise _status_error(AuthenticationError, 401)

        return events()

    provider, _ = _make_provider(monkeypatch, behavior)

    with pytest.raises(AuthenticationError):
        async for _ in provider._query_stream(
            {"model": "claude-test", "messages": []}, None
        ):
            pass

    assert seen == ["bad-key"]
    assert provider.chosen_api_key == "bad-key"


@pytest.mark.asyncio
async def test_kimi_code_provider_rotates_keys_like_anthropic(monkeypatch):
    """The Kimi Code adapter inherits rotation from the Anthropic adapter."""
    calls = []

    def behavior(key):
        calls.append(key)
        if key == "sk-qq":
            return _status_error(AuthenticationError, 401)
        return _message("recovered")

    provider, _ = _make_provider(
        monkeypatch,
        behavior,
        keys=["sk-qq", "sk-kimi-valid"],
        cls=kimi_code_source.ProviderKimiCode,
    )

    response = await provider._query(
        {"model": "kimi-for-coding", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "recovered"
    assert calls == ["sk-qq", "sk-kimi-valid"]
    assert provider.client.kwargs["default_headers"]["X-Api-Key"] == "sk-kimi-valid"


@pytest.mark.asyncio
async def test_failed_client_rebuild_keeps_previous_key_and_client(monkeypatch):
    """A failed rebuild must not split the stored key from the live client."""
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    old_client = provider.client

    def failing_factory(**kwargs):
        raise RuntimeError("invalid replacement key")

    monkeypatch.setattr(anthropic_source, "AsyncAnthropic", failing_factory)

    with pytest.raises(RuntimeError, match="invalid replacement key"):
        provider.set_key("good-key")

    assert provider.chosen_api_key == "bad-key"
    assert provider.client is old_client


@pytest.mark.asyncio
async def test_rotation_preserves_request_error_when_client_rebuild_fails(monkeypatch):
    """A replacement construction error must not mask the request failure."""
    provider, _ = _make_provider(
        monkeypatch,
        lambda key: (
            _status_error(AuthenticationError, 401) if key == "bad-key" else _message()
        ),
    )
    old_client = provider.client

    def failing_factory(**kwargs):
        raise RuntimeError("construction failed")

    monkeypatch.setattr(anthropic_source, "AsyncAnthropic", failing_factory)

    with pytest.raises(AuthenticationError) as exc_info:
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert exc_info.value.status_code == 401
    assert provider.chosen_api_key == "bad-key"
    assert provider.client is old_client


@pytest.mark.asyncio
async def test_concurrent_requests_rotate_with_their_own_failed_key(monkeypatch):
    """Two overlapping requests reject the same first key exactly once each."""
    calls = []

    def behavior(key):
        async def run():
            await asyncio.sleep(0)  # let both requests overlap on the old client
            calls.append(key)
            if key == "bad-key":
                raise _status_error(AuthenticationError, 401)
            return _message(f"ok:{key}")

        return run()

    provider, created = _make_provider(monkeypatch, behavior)

    responses = await asyncio.gather(
        provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        ),
        provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        ),
    )

    assert [r.completion_text for r in responses] == ["ok:good-key"] * 2
    # Each request drops the key its own attempt used; neither revives it, and
    # the second request adopts the key the first one already rotated to.
    assert calls.count("bad-key") == 2
    assert "bad-key" not in calls[2:]
    assert provider.chosen_api_key == "good-key"
    assert len(created) == 2  # initial client + a single shared rebuild


@pytest.mark.asyncio
async def test_replaced_client_closes_only_after_inflight_request_finishes(monkeypatch):
    release_first = asyncio.Event()
    first_started = asyncio.Event()
    state = {"bad_calls": 0}

    def behavior(key):
        async def run():
            if key == "bad-key":
                state["bad_calls"] += 1
                if state["bad_calls"] == 1:
                    first_started.set()
                    await release_first.wait()  # keep the old client busy
                    return _message("slow-ok")
                raise _status_error(AuthenticationError, 401)
            return _message("ok:good-key")

        return run()

    provider, _ = _make_provider(monkeypatch, behavior)
    old_client = provider.client
    slow_request = asyncio.create_task(
        provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )
    )
    await first_started.wait()

    # A second request rotates away while the first still uses the old client.
    response = await provider._query(
        {"model": "claude-test", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "ok:good-key"
    assert not old_client.closed  # in-flight work must not be interrupted

    release_first.set()
    assert (await slow_request).completion_text == "slow-ok"
    for _ in range(3):
        await asyncio.sleep(0)
    assert old_client.closed  # the last release closes the retired client


@pytest.mark.asyncio
async def test_get_models_rotates_to_remaining_key(monkeypatch):
    seen = []

    def models_behavior(key):
        seen.append(key)
        if key == "bad-key":
            return _status_error(AuthenticationError, 401)
        return SimpleNamespace(
            data=[SimpleNamespace(id="claude-b"), SimpleNamespace(id="claude-a")]
        )

    provider, _ = _make_provider(
        monkeypatch, lambda key: _message(), models_behavior=models_behavior
    )

    assert await provider.get_models() == ["claude-a", "claude-b"]
    assert seen == ["bad-key", "good-key"]
    assert provider.chosen_api_key == "good-key"


@pytest.mark.asyncio
async def test_get_models_rate_limit_rotates_immediately_with_spare_key(monkeypatch):
    """Model listing must not retry one throttled key when a spare exists."""
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    seen = []

    def models_behavior(key):
        seen.append(key)
        if key == "bad-key":
            return _status_error(RateLimitError, 429)
        return SimpleNamespace(data=[SimpleNamespace(id="claude-a")])

    provider, _ = _make_provider(
        monkeypatch, lambda key: _message(), models_behavior=models_behavior
    )

    assert await provider.get_models() == ["claude-a"]
    assert seen == ["bad-key", "good-key"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_cls",
    [minimax_source.ProviderMiniMaxTokenPlan, xiaomi_source.ProviderXiaomiTokenPlan],
)
async def test_token_plan_subclasses_rotate_bearer_header(monkeypatch, provider_cls):
    """Token Plan Bearer headers must follow the rotated key, not keys[0]."""

    def behavior(key):
        if key == "bad-key":
            return _status_error(AuthenticationError, 401)
        return _message("recovered")

    provider, created = _make_provider(
        monkeypatch, behavior, cls=provider_cls, keys=["bad-key", "good-key"]
    )

    assert created[0].kwargs["default_headers"]["Authorization"] == "Bearer bad-key"
    response = await provider._query(
        {"model": "claude-test", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "recovered"
    assert provider.chosen_api_key == "good-key"
    assert created[-1].kwargs["default_headers"]["Authorization"] == "Bearer good-key"


@pytest.mark.asyncio
async def test_rotation_warning_does_not_leak_key_material(monkeypatch):
    """CodeQL: no configured key value may reach the rotation warning log."""

    class FakeLogger:
        def __init__(self):
            self.warnings = []

        def warning(self, *args):
            self.warnings.append(args)

        def debug(self, *args):
            pass

        def info(self, *args):
            pass

        def error(self, *args):
            pass

    fake_logger = FakeLogger()
    monkeypatch.setattr(anthropic_source, "logger", fake_logger)

    def behavior(key):
        if key == "bad-key":
            return _status_error(AuthenticationError, 401)
        return _message("recovered")

    provider, _ = _make_provider(monkeypatch, behavior)
    await provider._query(
        {"model": "claude-test", "messages": []}, None, request_max_retries=1
    )

    assert fake_logger.warnings  # the rotation was actually logged
    rendered = " ".join(str(part) for args in fake_logger.warnings for part in args)
    assert "bad-key" not in rendered
    assert "good-key" not in rendered


def test_remaining_api_keys_filters_blank_and_duplicate_entries(monkeypatch):
    provider, _ = _make_provider(
        monkeypatch,
        lambda key: _message(),
        keys=["bad-key", "", "bad-key", "   ", "good-key"],
    )

    assert provider._remaining_api_keys() == ["bad-key", "good-key"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "provider_cls",
    [
        None,
        minimax_source.ProviderMiniMaxTokenPlan,
        xiaomi_source.ProviderXiaomiTokenPlan,
    ],
)
async def test_custom_headers_keep_their_semantics_after_rotation(
    monkeypatch, provider_cls
):
    """Custom X-Api-Key still wins; lowercase authorization cannot duplicate."""

    def behavior(key):
        if key == "bad-key":
            return _status_error(AuthenticationError, 401)
        return _message("recovered")

    provider, created = _make_provider(
        monkeypatch,
        behavior,
        cls=provider_cls,
        custom_headers={"x-api-key": "custom-x", "authorization": "Bearer stale"},
    )

    response = await provider._query(
        {"model": "claude-test", "messages": []}, None, request_max_retries=1
    )

    assert response.completion_text == "recovered"
    headers = created[-1].kwargs["default_headers"]
    assert headers["X-Api-Key"] == "custom-x"  # user override is preserved
    assert "x-api-key" not in headers
    if provider_cls is None:
        # The base adapter keeps the user's custom Authorization value as-is.
        assert {k.lower(): v for k, v in headers.items()}["authorization"] == (
            "Bearer stale"
        )
    else:
        assert "authorization" not in headers  # normalized, no duplicate header
        assert headers["Authorization"] == "Bearer good-key"


@pytest.mark.asyncio
async def test_single_effective_key_after_filtering_does_not_rebuild(monkeypatch):
    calls = []

    def behavior(key):
        calls.append(key)
        return _status_error(AuthenticationError, 401)

    provider, created = _make_provider(
        monkeypatch, behavior, keys=["only-key", "", "only-key", "   "]
    )

    with pytest.raises(AuthenticationError):
        await provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        )

    assert calls == ["only-key"]
    assert len(created) == 1
    assert provider.chosen_api_key == "only-key"


@pytest.mark.asyncio
async def test_close_tasks_are_drained_after_set_key(monkeypatch):
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    old_client = provider.client

    provider.set_key("good-key")
    for _ in range(3):
        await asyncio.sleep(0)

    assert old_client.closed
    assert provider._close_tasks == set()
    await provider.terminate()


@pytest.mark.asyncio
async def test_concurrent_adopt_with_three_keys_rebuilds_only_once(monkeypatch):
    """With 3 keys, the second request adopts instead of picking a third client."""
    calls = []

    def behavior(key):
        async def run():
            await asyncio.sleep(0)
            calls.append(key)
            if key == "bad-key":
                raise _status_error(AuthenticationError, 401)
            return _message(f"ok:{key}")

        return run()

    provider, created = _make_provider(
        monkeypatch, behavior, keys=["bad-key", "good-key", "third-key"]
    )

    responses = await asyncio.gather(
        provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        ),
        provider._query(
            {"model": "claude-test", "messages": []}, None, request_max_retries=1
        ),
    )

    assert all(r.completion_text.startswith("ok:") for r in responses)
    assert provider.chosen_api_key in {"good-key", "third-key"}
    assert len(created) == 2  # initial client + one shared rotation, no extra rebuild


@pytest.mark.asyncio
async def test_rate_limit_rotates_immediately_with_spare_key(monkeypatch):
    """With a spare key, 429 must not burn the in-place retry budget first."""
    calls = []

    def behavior(key):
        calls.append(key)
        if key == "bad-key":
            return _status_error(RateLimitError, 429)
        return _message("recovered")

    provider, _ = _make_provider(monkeypatch, behavior)

    # No explicit retry cap: the in-place default is 5 attempts. Rotation must
    # happen after the first 429 instead of retrying the throttled key.
    response = await provider._query({"model": "claude-test", "messages": []}, None)

    assert response.completion_text == "recovered"
    assert calls == ["bad-key", "good-key"]


@pytest.mark.asyncio
async def test_rate_limit_single_key_still_retries_in_place(monkeypatch):
    """Single-key providers keep the original in-place 429 backoff behavior."""
    calls = []

    def behavior(key):
        calls.append(key)
        if len(calls) < 3:
            return _status_error(RateLimitError, 429)
        return _message("recovered")

    provider, _ = _make_provider(monkeypatch, behavior, keys=["only-key"])

    response = await provider._query({"model": "claude-test", "messages": []}, None)

    assert response.completion_text == "recovered"
    assert len(calls) == 3  # retried the same key in place instead of rotating
    assert provider.chosen_api_key == "only-key"


@pytest.mark.asyncio
async def test_minimax_get_models_rotates_keys(monkeypatch):
    """MiniMax's own HTTP model listing also follows rejected-key rotation."""

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self):
            if self.status_code >= 400:
                request = minimax_source.httpx.Request(
                    "GET", "https://api.minimaxi.com/v1/models"
                )
                response = minimax_source.httpx.Response(
                    self.status_code, request=request
                )
                raise minimax_source.httpx.HTTPStatusError(
                    "rejected", request=request, response=response
                )

        def json(self):
            return self._payload

    class FakeAsyncClient:
        def __init__(self, headers=None):
            self.headers = headers

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None, timeout=None):
            if headers["Authorization"] == "Bearer bad-key":
                return FakeResponse(401, {})
            return FakeResponse(200, {"data": [{"id": "MiniMax-M3"}]})

    monkeypatch.setattr(minimax_source.httpx, "AsyncClient", FakeAsyncClient)
    provider, _ = _make_provider(
        monkeypatch, lambda key: _message(), cls=minimax_source.ProviderMiniMaxTokenPlan
    )

    assert await provider.get_models() == ["MiniMax-M3"]
    assert provider.chosen_api_key == "good-key"


@pytest.mark.asyncio
async def test_failed_construction_closes_proxy_http_client(monkeypatch):
    """A failed SDK construction must not leak a freshly built proxy client."""
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    old_client = provider.client
    closed = []

    class FakeHttpClient:
        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(
        anthropic_source.ProviderAnthropic,
        "_create_http_client",
        lambda self, config: FakeHttpClient(),
    )

    def failing_factory(**kwargs):
        raise RuntimeError("construction failed")

    monkeypatch.setattr(anthropic_source, "AsyncAnthropic", failing_factory)

    with pytest.raises(RuntimeError, match="construction failed"):
        provider.set_key("good-key")
    for _ in range(3):
        await asyncio.sleep(0)

    assert closed == [True]
    assert provider.client is old_client
    assert provider.chosen_api_key == "bad-key"


def test_set_key_without_running_loop_retires_client_for_terminate(monkeypatch):
    """Synchronous set_key must not drop the old client without closing it."""
    provider, _ = _make_provider(monkeypatch, lambda key: _message())
    old_client = provider.client

    provider.set_key("good-key")

    # No running loop here: the old client is kept for terminate(), not dropped.
    assert provider._retired_clients.get(id(old_client)) is old_client
