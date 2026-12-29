from __future__ import annotations

import asyncio
import logging
import traceback
from typing import Any

import httpx
import pytest

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.entities import (
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionError,
    DecisionScoreAnswer,
    ProviderType,
)
from astrbot.core.provider.headers import DEFAULT_USER_AGENT
from astrbot.core.provider.sources import request_retry
from astrbot.core.provider.sources.decision_common import (
    build_boolean_answer,
    build_choice_answer,
    build_score_answer,
    normalize_decision_endpoint,
    validate_choice_criteria,
    validate_probability_map,
)
from astrbot.core.provider.sources.gemini_decision_source import GeminiDecisionProvider
from astrbot.core.provider.sources.openai_decision_source import OpenAIDecisionProvider
from astrbot.core.provider.sources.system_one_decision_source import (
    SystemOneDecisionProvider,
)
from astrbot.dashboard.services.config_service import validate_config


def _provider(
    handler: Any,
    *,
    api_base: str = "https://decision.test/v1",
    custom_headers: dict[str, str] | None = None,
    **overrides: Any,
) -> OpenAIDecisionProvider:
    config: dict[str, Any] = {
        "id": "openai_decision",
        "type": "openai_decision",
        "provider_type": ProviderType.DECISION.value,
        "model": "gpt-6-luna",
        "key": "sk-secret",
        "api_base": api_base,
        "custom_headers": dict(custom_headers or {}),
    }
    config.update(overrides)
    return OpenAIDecisionProvider(
        config,
        {},
        transport=httpx.MockTransport(handler) if handler is not None else None,
    )


def _ok_predicate(probability: float = 0.5) -> dict[str, Any]:
    return {
        "answers": [
            {"type": "predicate", "name": "q0", "probability": probability},
        ]
    }


@pytest.mark.parametrize(
    ("api_base", "expected"),
    [
        ("", "https://api.example.test/v1/decisions"),
        ("https://proxy.test/custom/", "https://proxy.test/custom/decisions"),
        (
            "https://proxy.test/custom/decisions?api-version=1",
            "https://proxy.test/custom/decisions?api-version=1",
        ),
        (
            "https://proxy.test/tenant%2Fname/v1?api-key=token",
            "https://proxy.test/tenant%2Fname/v1/decisions?api-key=token",
        ),
        (
            "https://proxy.test/tenant%3Fname/v1",
            "https://proxy.test/tenant%3Fname/v1/decisions",
        ),
    ],
)
def test_normalize_decision_endpoint(api_base: str, expected: str) -> None:
    assert (
        normalize_decision_endpoint(
            api_base,
            default_base="https://api.example.test/v1",
        )
        == expected
    )


def test_invalid_api_base_url_raises_sanitized_value_error() -> None:
    for call in (
        lambda: normalize_decision_endpoint(
            "http://user:secret",
            default_base="https://api.example.test/v1",
        ),
        lambda: SystemOneDecisionProvider(
            {
                "id": "s1",
                "type": "system_one_decision",
                "api_base": "http://user:secret",
            },
            {},
        ),
    ):
        with pytest.raises(ValueError, match="api_base URL is invalid") as exc_info:
            call()
        message = str(exc_info.value)
        assert "user" not in message
        assert "secret" not in message


@pytest.mark.parametrize(
    "overrides",
    [
        {"model": ""},
        {"model": "   "},
        {"key": ["not-a-string"]},
        {"timeout": 0},
        {"timeout": -1},
        {"timeout": float("nan")},
        {"timeout": float("inf")},
        {"timeout": True},
        {"total_timeout": 0},
        {"total_timeout": -2},
        {"total_timeout": float("nan")},
        {"total_timeout": float("-inf")},
        {"total_timeout": False},
        {"max_concurrency": 0},
        {"max_concurrency": -1},
        {"max_concurrency": 1.5},
        {"max_concurrency": True},
    ],
)
def test_config_rejects_invalid_settings(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _provider(lambda request: httpx.Response(200), **overrides)


@pytest.mark.parametrize(
    "proxy",
    [
        "socks4://user:password@proxy.test?token=secret",
        "http://[::1",
    ],
)
def test_invalid_proxy_url_does_not_leak_credentials(proxy: str) -> None:
    with pytest.raises(ValueError, match="proxy URL is invalid") as exc_info:
        _provider(None, proxy=proxy)
    message = str(exc_info.value)
    assert "user" not in message
    assert "password" not in message
    assert "token=secret" not in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cls", "auth_header", "expected_auth", "response_body"),
    [
        (
            SystemOneDecisionProvider,
            "Authorization",
            "Bearer sk-secret",
            {"answers": {"a": {"type": "noul", "noul": 0.5}}},
        ),
        (
            OpenAIDecisionProvider,
            "Authorization",
            "Bearer sk-secret",
            _ok_predicate(0.5),
        ),
        (
            GeminiDecisionProvider,
            "x-goog-api-key",
            "sk-secret",
            {"answers": {"q0": {"type": "noul", "noul": 0.5}}},
        ),
    ],
)
@pytest.mark.parametrize("custom_headers", [{}, {"user-agent": "   "}])
async def test_all_adapters_inherit_default_user_agent_and_override_auth(
    cls: type[
        SystemOneDecisionProvider | OpenAIDecisionProvider | GeminiDecisionProvider
    ],
    auth_header: str,
    expected_auth: str,
    response_body: dict[str, Any],
    custom_headers: dict[str, str],
) -> None:
    captured: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.headers)
        return httpx.Response(200, json=response_body)

    headers = {**custom_headers, auth_header.upper(): "stale"}
    provider = cls(
        {
            "id": "decision_test",
            "type": "decision_test",
            "provider_type": ProviderType.DECISION.value,
            "api_base": "https://decision.test/v1",
            "model": "test-model",
            "key": "sk-secret",
            "custom_headers": headers,
        },
        {},
        transport=httpx.MockTransport(handler),
    )
    try:
        await provider.ask({"a": DecisionBooleanQuestion("Ok?")})
    finally:
        await provider.terminate()

    assert captured[0].get_list("user-agent") == [DEFAULT_USER_AGENT]
    assert captured[0].get_list(auth_header) == [expected_auth]


@pytest.mark.asyncio
async def test_retries_only_transient_errors_and_respects_attempt_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)

    attempts = 0
    always_fail = True

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if always_fail or attempts == 1:
            return httpx.Response(503)
        return httpx.Response(200, json=_ok_predicate(0.4))

    provider = _provider(flaky)
    try:
        with pytest.raises(DecisionError, match="HTTP 503"):
            await provider.ask({"a": DecisionBooleanQuestion("Ok?")})
        assert attempts == 1

        with pytest.raises(DecisionError, match="HTTP 503"):
            await provider.test()
        assert attempts == 2

        attempts = 0
        with pytest.raises(DecisionError, match="HTTP 503"):
            await provider.ask(
                {"a": DecisionBooleanQuestion("Ok?")},
                request_max_retries=2,
            )
        assert attempts == 3

        attempts = 0
        always_fail = False
        answers = await provider.ask(
            {"a": DecisionBooleanQuestion("Ok?")},
            request_max_retries=1,
        )
        assert attempts == 2
        assert answers["a"] == DecisionBooleanAnswer(probability=0.4)
    finally:
        await provider.terminate()

    bad_calls = 0

    def bad_request(request: httpx.Request) -> httpx.Response:
        nonlocal bad_calls
        bad_calls += 1
        return httpx.Response(400)

    client_err_provider = _provider(bad_request)
    try:
        with pytest.raises(DecisionError, match="HTTP 400"):
            await client_err_provider.ask(
                {"a": DecisionBooleanQuestion("Ok?")},
                request_max_retries=3,
            )
    finally:
        await client_err_provider.terminate()
    assert bad_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_text", "expects_retry_log"),
    [
        ("status", "HTTP 503", True),
        ("network", "unable to connect", True),
        ("timeout", "attempt timed out after 5s", True),
        ("json", "invalid JSON", False),
        ("utf8", "text encoding", False),
        ("contract", "invalid boolean answer", False),
    ],
)
async def test_failure_logs_and_errors_omit_urls_and_secrets(
    failure: str,
    expected_text: str,
    expects_retry_log: bool,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(request_retry, "REQUEST_RETRY_WAIT_MAX_S", 0)
    caplog.set_level(logging.WARNING, logger="astrbot")
    secret = "sensitive-credential"

    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "network":
            raise httpx.ConnectError(secret)
        if failure == "timeout":
            raise httpx.ReadTimeout(secret)
        if failure == "json":
            return httpx.Response(200, content=secret.encode())
        if failure == "utf8":
            return httpx.Response(200, content=b"\xff")
        if failure == "contract":
            return httpx.Response(
                200,
                json={"answers": [{"type": "predicate", "name": "q0", "x": secret}]},
            )
        return httpx.Response(503, json={"error": {"message": secret}})

    provider = _provider(
        handler,
        api_base=f"https://user:{secret}@decision.test/v1/decisions?token={secret}",
    )
    try:
        with pytest.raises(DecisionError, match=expected_text) as exc_info:
            await provider.ask(
                {"a": DecisionBooleanQuestion("Ok?")},
                request_max_retries=1,
            )
    finally:
        await provider.terminate()

    assert provider.client.is_closed
    combined = (
        str(exc_info.value)
        + "".join(traceback.format_exception(exc_info.value))
        + caplog.text
    )
    assert secret not in combined
    assert ("retrying" in caplog.text) is expects_retry_log


@pytest.mark.asyncio
async def test_concurrency_queue_inflight_timeout_and_cancellation() -> None:
    in_flight = 0
    peak = 0

    async def limited_handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.02)
            return httpx.Response(200, json=_ok_predicate(1.0))
        finally:
            in_flight -= 1

    limited = _provider(limited_handler, max_concurrency=2)
    try:
        await asyncio.gather(
            *(limited.ask({"a": DecisionBooleanQuestion("Ok?")}) for _ in range(6))
        )
    finally:
        await limited.terminate()
    assert peak == 2

    async def hanging_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        return httpx.Response(200, json=_ok_predicate(1.0))

    inflight = _provider(hanging_handler, total_timeout=0.02, max_concurrency=1)
    try:
        with pytest.raises(DecisionError, match="total request timed out after 0.02s"):
            await inflight.ask({"a": DecisionBooleanQuestion("?")})
        assert not inflight.request_semaphore.locked()
    finally:
        await inflight.terminate()

    started = asyncio.Event()
    calls = 0

    async def blocking_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await asyncio.Event().wait()
        return httpx.Response(200, json=_ok_predicate(0.75))

    queued = _provider(blocking_handler, max_concurrency=1, total_timeout=1.0)
    first = asyncio.create_task(queued.ask({"a": DecisionBooleanQuestion("?")}))
    try:
        await asyncio.wait_for(started.wait(), 1.0)
        queued.total_timeout = 0.02
        with pytest.raises(DecisionError, match="total request timed out after 0.02s"):
            await queued.ask({"a": DecisionBooleanQuestion("Ok?")})
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert not queued.request_semaphore.locked()
        answers = await queued.ask({"a": DecisionBooleanQuestion("Retry?")})
        assert answers["a"] == DecisionBooleanAnswer(probability=0.75)
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        await queued.terminate()


@pytest.mark.parametrize(
    ("raw_probabilities", "accepted"),
    [
        ({"0": 0.1, "1": 0.2}, True),
        ({"0": 0.1, "1": 0.2, "2": 0.3, "3": 0.9}, True),
        ({"0": 0.1, "1": 0.2, "2": 0.3, "3": True}, False),
        ({"0": 0.1, "1": 0.2, "2": 0.3, "3": -0.1}, False),
        ({"0": 0.1, "1": 1.1}, False),
        ({"0": 0.1, "1": float("nan")}, False),
        ({"0": 1.0}, False),
        ({"0": 0.5, "other": 0.5}, False),
    ],
)
def test_validate_probability_map_keys_and_bounds(
    raw_probabilities: dict[str, object],
    accepted: bool,
) -> None:
    expected = {"0", "1", "2", "3"} if "3" in raw_probabilities else {"0", "1"}
    result = validate_probability_map(raw_probabilities, expected)
    assert (result is not None) is accepted


@pytest.mark.parametrize(
    "criteria",
    [
        None,
        ["a", "b"],
        {"only": "A"},
        {1: "a", 2: "b"},
        {" ": "a", "b": "b"},
        {"a": None, "b": "b"},
    ],
)
def test_validate_choice_criteria_rejects_invalid_mappings(criteria: object) -> None:
    with pytest.raises(ValueError):
        validate_choice_criteria("choice", criteria)


def test_validate_choice_criteria_returns_copied_string_mapping() -> None:
    raw = {"a": "A", "b": ""}
    validated = validate_choice_criteria("choice", raw)
    assert validated == {"a": "A", "b": ""}
    raw["a"] = "mutated"
    assert validated["a"] == "A"


def test_answer_builders_enforce_boolean_and_choice_contracts() -> None:
    assert build_boolean_answer(0.5) == DecisionBooleanAnswer(probability=0.5)
    assert build_boolean_answer(True) is None
    assert build_boolean_answer(float("nan")) is None
    assert build_boolean_answer(-0.1) is None
    assert build_boolean_answer(1.01) is None

    probs = validate_probability_map({"yes": 0.8, "no": 0.2}, {"yes", "no"})
    assert build_choice_answer("yes", 0.9, probs) == DecisionChoiceAnswer(
        choice="yes",
        probability=0.8,
        probabilities={"yes": 0.8, "no": 0.2},
        confidence=0.9,
    )
    assert build_choice_answer("other", 0.9, probs) is None
    assert build_choice_answer(True, 0.9, probs) is None
    assert build_choice_answer("yes", float("nan"), probs) is None
    assert build_choice_answer("yes", 1.1, probs) is None
    assert build_choice_answer("no", 0.9, probs) == DecisionChoiceAnswer(
        choice="no",
        probability=0.2,
        probabilities={"yes": 0.8, "no": 0.2},
        confidence=0.9,
    )

    close = validate_probability_map({"a": 0.4996, "b": 0.5004}, {"a", "b"})
    assert build_choice_answer("a", 0.9, close) == DecisionChoiceAnswer(
        choice="a",
        probability=0.4996,
        probabilities={"a": 0.4996, "b": 0.5004},
        confidence=0.9,
    )
    assert build_choice_answer("b", 0.9, close) is not None

    tie = validate_probability_map({"a": 0.5, "b": 0.5}, {"a", "b"})
    assert build_choice_answer("a", 0.5, tie) is not None


@pytest.mark.parametrize(
    ("distribution", "score", "confidence", "accepted"),
    [
        ([0.0, 0.0, 1.0], 0.0, 0.75, True),
        ([0.33, 0.67], 0.666, 0.75, True),
        ([0.2, 0.3, 0.5], 1.3, 0.75, True),
        ([0.5, 0.5], -0.01, 0.75, False),
        ([0.5, 0.5], 1.5, 0.75, False),
        ([0.5, 0.5], 10**400, 0.75, False),
        ([0.5, 0.5], float("nan"), 0.75, False),
        ([0.5, 0.5], float("inf"), 0.75, False),
        ([0.5, 0.5], True, 0.75, False),
        ([0.5, 0.5], "0.5", 0.75, False),
        ([0.5, 0.5], 0.5, 1.1, False),
        ([0.5, 0.5], 0.5, float("nan"), False),
    ],
)
def test_build_score_answer_validates_bounds_without_expectation_check(
    distribution: list[float],
    score: object,
    confidence: object,
    accepted: bool,
) -> None:
    legend = {str(i): f"Level {i}" for i in range(len(distribution))}
    probabilities = {str(i): p for i, p in enumerate(distribution)}
    validated = validate_probability_map(probabilities, set(legend))
    result = build_score_answer(score, confidence, legend, validated)
    assert (isinstance(result, DecisionScoreAnswer)) is accepted


def test_build_score_answer_rejects_missing_probabilities() -> None:
    assert build_score_answer(0.5, 0.75, {"0": "Low", "1": "High"}, None) is None


def test_validate_config_accepts_single_key_for_any_decision_provider_type() -> None:
    payload = {
        "provider": [
            {
                "id": "future_decision",
                "type": "future_vendor_decision",
                "provider_type": ProviderType.DECISION.value,
                "enable": True,
                "key": "$FUTURE_DECISION_KEY",
                "api_base": "https://future.test/v1",
                "model": "future-1",
            }
        ]
    }
    errors, saved = validate_config(payload, CONFIG_METADATA_2, is_core=True)
    assert errors == []
    assert saved["provider"][0]["key"] == "$FUTURE_DECISION_KEY"
