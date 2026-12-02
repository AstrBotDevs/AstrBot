import asyncio
import json
import logging
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.decision import DecisionService
from astrbot.core.provider.entities import (
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    ProviderType,
)
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.provider import DecisionProvider, Provider
from astrbot.core.provider.sources.system_one_decision_source import (
    SystemOneDecisionProvider,
)


def _provider(handler, **overrides) -> SystemOneDecisionProvider:
    config = {
        "id": "decision_test",
        "type": "system_one_decision",
        "api_base": "https://decision.test/v1/systemone",
        "model": "jev-latest",
        "key": "sk-test",
        "timeout": 5,
        "custom_headers": {"X-Test": "yes"},
    }
    config.update(overrides)
    return SystemOneDecisionProvider(
        config,
        {},
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_system_one_decisions_share_one_request_and_parse_all_heads():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers["authorization"]
        captured["custom"] = request.headers["x-test"]
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "jev-latest",
                "answers": {
                    "decision": {
                        "type": "choice",
                        "choice": "respond",
                        "confidence": 0.9,
                        "probabilities": {"respond": 0.8, "ignore": 0.2},
                    },
                    "available": {"type": "noul", "noul": 0.73},
                },
            },
        )

    provider = _provider(handler)
    try:
        answers = await provider.ask(
            {
                "decision": DecisionChoiceQuestion(
                    instructions="Should the assistant reply?",
                    criteria={"respond": "Reply now", "ignore": "Stay silent"},
                ),
                "available": DecisionBooleanQuestion("Is the endpoint available?"),
            },
            {"message": "hello"},
        )
    finally:
        await provider.terminate()

    assert captured["authorization"] == "Bearer sk-test"
    assert captured["custom"] == "yes"
    assert captured["body"] == {
        "model": "jev-latest",
        "state": {"message": "hello"},
        "questions": {
            "decision": {
                "type": "choice",
                "instructions": "Should the assistant reply?",
                "criteria": {"respond": "Reply now", "ignore": "Stay silent"},
            },
            "available": {
                "type": "noul",
                "instructions": "Is the endpoint available?",
            },
        },
    }
    assert answers["decision"].choice == "respond"
    assert answers["decision"].probability == 0.8
    assert answers["decision"].confidence == 0.9
    assert answers["decision"].probabilities == {"respond": 0.8, "ignore": 0.2}
    assert isinstance(answers["available"], DecisionBooleanAnswer)
    assert answers["available"].probability == 0.73


@pytest.mark.asyncio
async def test_system_one_connection_test_accepts_endpoint_requiring_noul_criteria():
    def handler(request: httpx.Request) -> httpx.Response:
        question = json.loads(request.content)["questions"]["test"]
        if set(question.get("criteria", {})) != {"true", "false"}:
            return httpx.Response(400, json={"error": "Missing boolean criteria"})
        return httpx.Response(
            200, json={"answers": {"test": {"type": "noul", "noul": 0.9}}}
        )

    provider = _provider(handler)
    try:
        await provider.test()
    finally:
        await provider.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "criteria",
    [
        {"true": "", "false": ""},
        {"false": "The user did not ask to cancel."},
    ],
)
async def test_system_one_sends_caller_supplied_noul_criteria(criteria):
    def handler(request: httpx.Request) -> httpx.Response:
        question = json.loads(request.content)["questions"]["cancel"]
        assert question["criteria"] == criteria
        return httpx.Response(
            200, json={"answers": {"cancel": {"type": "noul", "noul": 0.8}}}
        )

    provider = _provider(handler)
    try:
        answers = await provider.ask(
            {"cancel": DecisionBooleanQuestion("Cancel?", criteria=criteria)}
        )
    finally:
        await provider.terminate()

    assert answers["cancel"] == DecisionBooleanAnswer(probability=0.8)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("api_base", "expected_url"),
    [
        ("https://decision.test/v1", "https://decision.test/v1/systemone"),
        ("https://decision.test/v1/", "https://decision.test/v1"),
        (
            "https://decision.test/v1/systemone",
            "https://decision.test/v1/systemone",
        ),
    ],
)
async def test_system_one_resolves_api_base(api_base, expected_url):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        return httpx.Response(
            200,
            json={"answers": {"available": {"type": "noul", "noul": 1.0}}},
        )

    provider = _provider(handler, api_base=api_base)
    try:
        await provider.ask(
            {"available": DecisionBooleanQuestion("Is the endpoint available?")}
        )
    finally:
        await provider.terminate()

    assert captured["url"] == expected_url


def test_system_one_templates_expose_required_defaults():
    templates = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"][
        "config_template"
    ]
    for name in (
        "TypeSafe System One",
        "OpenRouter System One",
        "Vercel System One",
        "Custom System One",
    ):
        template = templates[name]
        assert template["key"] == ""
        assert template["timeout"] == 2
        assert template["total_timeout"] == 5
        assert template["max_concurrency"] == 4


@pytest.mark.asyncio
async def test_system_one_provider_defaults_to_two_second_timeout():
    provider = SystemOneDecisionProvider(
        {
            "id": "decision_test",
            "type": "system_one_decision",
            "api_base": "https://decision.test/v1/systemone",
        },
        {},
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
    )
    try:
        assert provider.timeout == 2
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_system_one_total_timeout_caps_the_request():
    async def post(*args, **kwargs):
        await asyncio.sleep(1)
        return httpx.Response(200, json={"answers": {}})

    provider = _provider(lambda request: httpx.Response(500), total_timeout=0.05)
    provider.client.post = AsyncMock(side_effect=post)
    try:
        with pytest.raises(DecisionError, match="total request timed out after 0.05s"):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")}
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_system_one_limits_concurrent_requests():
    in_flight = 0
    peak = 0

    async def post(*args, **kwargs):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.03)
            return httpx.Response(
                200,
                json={"answers": {"available": {"type": "noul", "noul": 1.0}}},
                request=httpx.Request("POST", provider.base_url),
            )
        finally:
            in_flight -= 1

    provider = _provider(lambda request: httpx.Response(500), max_concurrency=2)
    provider.client.post = AsyncMock(side_effect=post)
    try:
        await asyncio.gather(
            *(
                provider.ask({"available": DecisionBooleanQuestion("Is it available?")})
                for _ in range(6)
            )
        )
    finally:
        await provider.terminate()

    assert peak == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice_answer",
    [
        {
            "choice": "other",
            "confidence": 0.9,
            "probabilities": {"respond": 0.8, "ignore": 0.2},
        },
        {
            "choice": "respond",
            "confidence": 0.9,
            "probabilities": {"respond": 0.8, "ignore": 0.3},
        },
        {
            "choice": "respond",
            "confidence": 0.9,
            "probabilities": {"respond": 0.2, "ignore": 0.8},
        },
    ],
)
async def test_system_one_rejects_invalid_choice_answers(choice_answer):
    provider = _provider(
        lambda request: httpx.Response(
            200,
            json={"answers": {"decision": choice_answer}},
        )
    )
    try:
        with pytest.raises(DecisionError):
            await provider.ask(
                {
                    "decision": DecisionChoiceQuestion(
                        "Choose one",
                        {"respond": "Reply", "ignore": "Ignore"},
                    )
                }
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_system_one_invalid_choice_reports_response_summary(caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    provider = _provider(
        lambda request: httpx.Response(
            200,
            json={
                "answers": {
                    "decision": {
                        "choice": "respond",
                        "confidence": 0.9,
                        "probabilities": {"respond": 0.2, "ignore": 0.8},
                        "reason": "jitter-observed",
                    }
                }
            },
        )
    )
    try:
        with pytest.raises(DecisionError) as exc_info:
            await provider.ask(
                {
                    "decision": DecisionChoiceQuestion(
                        "Choose one",
                        {"respond": "Reply", "ignore": "Ignore"},
                    )
                }
            )
    finally:
        await provider.terminate()

    assert "jitter-observed" in str(exc_info.value)
    assert "jitter-observed" in caplog.text


@pytest.mark.asyncio
async def test_system_one_normalizes_http_errors_and_closes_client(caplog):
    caplog.set_level(logging.ERROR, logger="astrbot")
    provider = _provider(
        lambda request: httpx.Response(
            400,
            json={"state": "private-conversation"},
        )
    )
    try:
        with pytest.raises(DecisionError, match="HTTP 400"):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")}
            )
    finally:
        await provider.terminate()

    assert provider.client.is_closed
    assert "HTTP 400" in caplog.text
    assert "private-conversation" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ReadTimeout("read timeout"), "timed out after 5s"),
        (httpx.ConnectError("connection refused"), "unable to connect"),
    ],
)
async def test_system_one_normalizes_network_errors(error, message):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    provider = _provider(handler)
    try:
        with pytest.raises(DecisionError, match=message):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")}
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_system_one_rejects_invalid_json():
    provider = _provider(
        lambda request: httpx.Response(
            200,
            content=b"<html>bad gateway</html>",
            headers={"Content-Type": "text/html"},
        )
    )
    try:
        with pytest.raises(DecisionError, match="invalid JSON"):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")}
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_system_one_rejects_invalid_utf8():
    provider = _provider(lambda request: httpx.Response(200, content=b"\xff"))
    try:
        with pytest.raises(DecisionError, match="text encoding"):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")}
            )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_decision_provider_test_does_not_retry():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "unavailable"})

    provider = _provider(handler)
    try:
        with pytest.raises(DecisionError, match="HTTP 503"):
            await provider.test()
    finally:
        await provider.terminate()

    assert attempts == 1


@pytest.mark.asyncio
async def test_system_one_ask_does_not_retry_by_default():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "unavailable"})

    provider = _provider(handler)
    try:
        with pytest.raises(DecisionError, match="HTTP 503"):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")}
            )
    finally:
        await provider.terminate()

    assert attempts == 1


@pytest.mark.asyncio
async def test_system_one_retries_only_after_the_initial_request():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "unavailable"})

    provider = _provider(handler)
    try:
        with pytest.raises(DecisionError, match="HTTP 503"):
            await provider.ask(
                {"available": DecisionBooleanQuestion("Is it available?")},
                request_max_retries=1,
            )
    finally:
        await provider.terminate()

    assert attempts == 2


@pytest.mark.asyncio
async def test_decision_service_maps_choice_ids_and_applies_threshold():
    provider = MagicMock(spec=DecisionProvider)
    provider.ask = AsyncMock(
        side_effect=[
            {
                "answer": DecisionChoiceAnswer(
                    choice="o2",
                    probability=0.75,
                    probabilities={"o1": 0.25, "o2": 0.75},
                    confidence=0.8,
                )
            },
            {
                "answer": DecisionBooleanAnswer(probability=0.6)
            },
        ]
    )
    manager = MagicMock()
    manager.get_using_provider_async = AsyncMock(return_value=provider)
    service = DecisionService(manager)

    choice = await service.choose("Pick one", ["wait", "reply"])
    result = await service.yes_no("Continue?", threshold=0.5)

    assert choice.choice == "reply"
    assert choice.probability == 0.75
    assert choice.probabilities == {"wait": 0.25, "reply": 0.75}
    assert result is True
    assert manager.get_using_provider_async.await_args.args == (ProviderType.DECISION,)


@pytest.mark.asyncio
async def test_decision_service_yes_no_uses_default_on_provider_failure(caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    provider = MagicMock(spec=DecisionProvider)
    provider.ask = AsyncMock(side_effect=DecisionError("upstream failed"))
    manager = MagicMock()
    manager.get_using_provider_async = AsyncMock(return_value=provider)

    result = await DecisionService(manager).yes_no("Continue?", default=True)

    assert result is True
    assert "upstream failed" in caplog.text


@pytest.mark.asyncio
async def test_decision_service_yes_no_reraises_without_default():
    provider = MagicMock(spec=DecisionProvider)
    provider.ask = AsyncMock(side_effect=DecisionError("upstream failed"))
    manager = MagicMock()
    manager.get_using_provider_async = AsyncMock(return_value=provider)

    with pytest.raises(DecisionError, match="upstream failed"):
        await DecisionService(manager).yes_no("Continue?")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        DecisionChoiceAnswer(
            choice="o3",
            probability=0.6,
            probabilities={"o1": 0.4, "o2": 0.6},
            confidence=0.8,
        ),
        DecisionChoiceAnswer(
            choice="o2",
            probability=0.6,
            probabilities={"o1": 0.4, "o3": 0.6},
            confidence=0.8,
        ),
    ],
)
async def test_decision_service_rejects_unknown_provider_option_keys(answer):
    provider = MagicMock(spec=DecisionProvider)
    provider.ask = AsyncMock(return_value={"answer": answer})
    manager = MagicMock()
    manager.get_using_provider_async = AsyncMock(return_value=provider)

    with pytest.raises(DecisionError, match="invalid choice"):
        await DecisionService(manager).choose("Pick one", ["wait", "reply"])


@pytest.mark.asyncio
async def test_decision_service_rejects_non_decision_provider():
    manager = MagicMock()
    manager.get_using_provider_async = AsyncMock(return_value=MagicMock(spec=Provider))

    with pytest.raises(DecisionError):
        await DecisionService(manager).yes_no("Continue?")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "expected_key"),
    [
        ("", ""),
        ("sk-direct", "sk-direct"),
        ("$ASTRBOT_TEST_DECISION_KEY", "sk-env"),
        ("${ASTRBOT_TEST_DECISION_KEY}", "sk-env"),
        ("$ASTRBOT_TEST_MISSING_DECISION_KEY", ""),
    ],
)
async def test_provider_manager_loads_decision_provider(monkeypatch, key, expected_key):
    monkeypatch.setenv("ASTRBOT_TEST_DECISION_KEY", "sk-env")
    monkeypatch.delenv("ASTRBOT_TEST_MISSING_DECISION_KEY", raising=False)
    config = {
        "provider": [],
        "provider_sources": [],
        "provider_settings": {},
    }
    acm = MagicMock()
    acm.confs = {"default": config}
    acm.get_conf.return_value = config
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    manager = ProviderManager(acm, MagicMock(), persona_manager)

    await manager.load_provider(
        {
            "id": "decision_test",
            "type": "system_one_decision",
            "provider_type": "decision",
            "api_base": "https://decision.test/v1/systemone",
            "model": "jev-latest",
            "key": key,
            "enable": True,
        }
    )

    loaded = manager.inst_map["decision_test"]
    assert isinstance(loaded, SystemOneDecisionProvider)
    assert manager.decision_provider_insts == [loaded]
    assert manager.curr_decision_provider_inst is loaded
    assert loaded.api_key == expected_key
    assert loaded.client.headers.get("Authorization") == (
        f"Bearer {expected_key}" if expected_key else None
    )
    await loaded.terminate()


@pytest.mark.asyncio
async def test_provider_manager_uses_selected_decision_provider():
    config = {
        "provider": [],
        "provider_sources": [],
        "provider_settings": {},
    }
    acm = MagicMock()
    acm.confs = {"default": config}
    acm.get_conf.return_value = config
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    manager = ProviderManager(acm, MagicMock(), persona_manager)

    provider_configs = [
        {
            "id": f"decision_{index}",
            "type": "system_one_decision",
            "provider_type": "decision",
            "api_base": f"https://decision{index}.test/v1/systemone",
            "model": "jev-latest",
            "key": "",
            "enable": True,
        }
        for index in range(2)
    ]
    for provider_config in provider_configs:
        await manager.load_provider(provider_config)

    second = manager.inst_map["decision_1"]
    await manager.set_provider("decision_1", ProviderType.DECISION)

    assert await manager.get_using_provider_async(ProviderType.DECISION) is second

    await manager.terminate_provider("decision_0")
    await manager.terminate_provider("decision_1")


@pytest.mark.asyncio
async def test_provider_manager_ignores_unknown_provider_id():
    config = {
        "provider": [],
        "provider_sources": [],
        "provider_settings": {},
    }
    acm = MagicMock()
    acm.confs = {"default": config}
    acm.get_conf.return_value = config
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    manager = ProviderManager(acm, MagicMock(), persona_manager)

    assert manager.inst_map == {}
    await manager.terminate_provider("missing")
    assert manager.inst_map == {}


@pytest.mark.asyncio
async def test_create_provider_rolls_back_when_loading_fails():
    config = MagicMock()
    providers = []
    config.__getitem__.side_effect = lambda key: {
        "provider": providers,
        "provider_settings": {},
    }[key]
    acm = MagicMock()
    acm.default_conf = config
    acm.confs = {
        "default": {
            "provider": [],
            "provider_sources": [],
            "provider_settings": {},
        }
    }
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    manager = ProviderManager(acm, MagicMock(), persona_manager)
    manager.load_provider = AsyncMock(side_effect=ValueError("api_base is required"))

    with pytest.raises(ValueError, match="api_base is required"):
        await manager.create_provider(
            {
                "id": "invalid_decision",
                "type": "system_one_decision",
                "provider_type": "decision",
                "api_base": "",
                "enable": True,
            }
        )

    assert providers == []
    config.save_config.assert_not_called()


def _gemini_provider(handler, **overrides):
    from astrbot.core.provider.sources.gemini_decision_source import (
        GeminiDecisionProvider,
    )

    config = {
        "id": "gemini_decision_test",
        "type": "gemini_decision",
        "api_base": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-decision-1",
        "key": "AIza-test-key",
        "timeout": 5,
        "custom_headers": {"X-Test": "yes"},
    }
    config.update(overrides)
    return GeminiDecisionProvider(
        config,
        {},
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_gemini_decision_batch_noul_choice_score_and_float32_tolerance():
    from astrbot.core.provider.entities import (
        DecisionScoreAnswer,
        DecisionScoreQuestion,
    )

    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "x_goog": request.headers.get("x-goog-api-key"),
                "auth": request.headers.get("authorization"),
                "custom": request.headers.get("x-test"),
                "body": json.loads(request.content),
            }
        )
        body = captured[-1]["body"]
        if "test" in body["questions"]:
            return httpx.Response(
                200,
                json={"answers": {"test": {"type": "noul", "noul": 0.99, "confidence": 0.99}}},
            )
        return httpx.Response(
            200,
            json={
                "answers": {
                    "is_damaged": {"type": "noul", "noul": 0.94, "confidence": 0.94},
                    "queue": {
                        "type": "choice",
                        "choice": "replacements",
                        "confidence": 0.85,
                        "probabilities": {
                            "billing": 0.1500000143423677,
                            "replacements": 0.8499999642372131,
                        },
                    },
                    "severity": {
                        "type": "score",
                        "score": 0.9999,
                        "confidence": 0.3333,
                        "legend": {"0": "low", "1": "medium", "2": "high"},
                        "probabilities": {"0": 0.3333, "1": 0.3333, "2": 0.3333},
                    },
                }
            },
        )

    provider = _gemini_provider(handler)
    try:
        answers = await provider.ask(
            {
                "is_damaged": DecisionBooleanQuestion(
                    "Did the item arrive damaged?",
                    criteria={"true": "Physical damage", "false": "No damage"},
                ),
                "queue": DecisionChoiceQuestion(
                    instructions="Which queue should handle this?",
                    criteria={"billing": "Invoices", "replacements": "Damaged items"},
                ),
                "severity": DecisionScoreQuestion(
                    instructions="How severe is this issue?",
                    criteria=["low", "medium", "high"],
                ),
            },
            "The blue mug arrived cracked.",
        )
        await provider.test()
    finally:
        await provider.terminate()

    assert captured[0]["url"] == "https://generativelanguage.googleapis.com/v1beta/decisions"
    assert captured[0]["x_goog"] == "AIza-test-key"
    assert captured[0]["auth"] is None
    assert captured[0]["custom"] == "yes"
    assert captured[0]["body"] == {
        "model": "gemini-decision-1",
        "input": "The blue mug arrived cracked.",
        "questions": {
            "is_damaged": {
                "type": "noul",
                "instructions": "Did the item arrive damaged?",
                "criteria": {
                    "true_description": "Physical damage",
                    "false_description": "No damage",
                },
            },
            "queue": {
                "type": "choice",
                "instructions": "Which queue should handle this?",
                "criteria": {"billing": "Invoices", "replacements": "Damaged items"},
            },
            "severity": {
                "type": "score",
                "instructions": "How severe is this issue?",
                "criteria": ["low", "medium", "high"],
            },
        },
    }
    assert captured[1]["body"]["input"] == "{}"
    assert "criteria" not in captured[1]["body"]["questions"]["test"]

    assert answers["is_damaged"] == DecisionBooleanAnswer(probability=0.94)
    assert isinstance(answers["queue"], DecisionChoiceAnswer)
    assert answers["queue"].choice == "replacements"
    assert answers["queue"].probability == pytest.approx(0.8499999642372131)
    assert isinstance(answers["severity"], DecisionScoreAnswer)
    assert answers["severity"].score == pytest.approx(0.9999)
    assert answers["severity"].legend == {"0": "low", "1": "medium", "2": "high"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("api_base", "auth_mode", "expected_url", "expected_x_goog", "expected_auth"),
    [
        (
            "https://generativelanguage.googleapis.com",
            "auto",
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            "k1",
            None,
        ),
        (
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            "auto",
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            "k1",
            None,
        ),
        (
            "https://openrouter.ai/api/v1",
            "auto",
            "https://openrouter.ai/api/v1/decisions",
            None,
            "Bearer k1",
        ),
        (
            "https://relay.example.com/v1beta",
            "auto",
            "https://relay.example.com/v1beta/decisions",
            None,
            "Bearer k1",
        ),
        (
            "https://relay.example.com/v1beta",
            "x-goog-api-key",
            "https://relay.example.com/v1beta/decisions",
            "k1",
            None,
        ),
        (
            "https://generativelanguage.googleapis.com/v1beta",
            "bearer",
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            None,
            "Bearer k1",
        ),
    ],
)
async def test_gemini_decision_endpoint_and_auth_modes(
    api_base, auth_mode, expected_url, expected_x_goog, expected_auth
):
    provider = _gemini_provider(
        lambda request: httpx.Response(200, json={"answers": {}}),
        api_base=api_base,
        auth_mode=auth_mode,
        key="k1",
    )
    try:
        assert provider.endpoint == expected_url
        assert provider.client.headers.get("x-goog-api-key") == expected_x_goog
        assert provider.client.headers.get("authorization") == expected_auth
    finally:
        await provider.terminate()

    with pytest.raises(ValueError, match="auth_mode"):
        _gemini_provider(
            lambda request: httpx.Response(200, json={"answers": {}}),
            auth_mode="invalid",
        )


@pytest.mark.asyncio
async def test_gemini_decision_multimodal_input_and_plain_business_dict():
    sent_bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"answers": {"ok": {"type": "noul", "noul": 0.8, "confidence": 0.8}}},
        )

    provider = _gemini_provider(handler)
    try:
        await provider.ask(
            {"ok": DecisionBooleanQuestion("Visible damage in attachment?")},
            [
                "Customer photo and voice note",
                {"type": "image", "data": b"\x89PNG", "mime_type": "image/png"},
                {"type": "image", "data": "data:image/jpeg;base64,QUJD"},
                {"type": "audio", "data": "UklGRg==", "mime_type": "audio/wav"},
            ],
        )
        await provider.ask(
            {"ok": DecisionBooleanQuestion("Needs escalation?")},
            {"type": "refund", "amount": 42},
        )
    finally:
        await provider.terminate()

    assert sent_bodies[0]["input"] == [
        {"type": "text", "text": "Customer photo and voice note"},
        {"type": "image", "data": "iVBORw==", "mime_type": "image/png"},
        {"type": "image", "data": "QUJD", "mime_type": "image/jpeg"},
        {"type": "audio", "data": "UklGRg==", "mime_type": "audio/wav"},
    ]
    assert sent_bodies[1]["input"] == '{"type": "refund", "amount": 42}'


@pytest.mark.asyncio
async def test_gemini_decision_rejects_blocked_and_malformed_answers():
    from astrbot.core.provider.entities import DecisionScoreQuestion

    provider = _gemini_provider(
        lambda request: httpx.Response(
            200,
            json={
                "prompt_feedback": {
                    "block_reason": "safety",
                    "block_reason_message": "Unsafe content",
                }
            },
        )
    )
    try:
        with pytest.raises(DecisionError, match="blocked \\(safety\\): Unsafe content"):
            await provider.ask({"flag": DecisionBooleanQuestion("Safe?")}, "input")
    finally:
        await provider.terminate()

    bad_payloads = [
        {
            "answers": {
                "c": {
                    "type": "choice",
                    "choice": "a",
                    "confidence": 0.4,
                    "probabilities": {"a": 0.4, "b": 0.1},
                }
            }
        },
        {
            "answers": {
                "c": {
                    "type": "choice",
                    "choice": "a",
                    "confidence": 0.9,
                    "probabilities": {"a": float("nan"), "b": 1.0},
                }
            }
        },
        {
            "answers": {
                "c": {
                    "type": "choice",
                    "choice": "a",
                    "confidence": 1.0,
                    "probabilities": {"a": 1.0, "b": -0.0001},
                }
            }
        },
    ]
    for payload in bad_payloads:
        bad_provider = _gemini_provider(
            lambda request, p=payload: httpx.Response(
                200,
                content=json.dumps(p, allow_nan=True).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
        )
        try:
            with pytest.raises(DecisionError, match="invalid choice answer"):
                await bad_provider.ask(
                    {"c": DecisionChoiceQuestion("Pick?", {"a": "A", "b": "B"})},
                    "text",
                )
        finally:
            await bad_provider.terminate()

    bad_score_provider = _gemini_provider(
        lambda request: httpx.Response(
            200,
            json={
                "answers": {
                    "s": {
                        "type": "score",
                        "score": 1.9,
                        "confidence": 0.8,
                        "legend": {"0": "low", "1": "mid", "2": "high"},
                        "probabilities": {"0": 0.8, "1": 0.1, "2": 0.1},
                    }
                }
            },
        )
    )
    try:
        with pytest.raises(DecisionError, match="invalid score answer"):
            await bad_score_provider.ask(
                {"s": DecisionScoreQuestion("Rate?", ["low", "mid", "high"])},
                "text",
            )
    finally:
        await bad_score_provider.terminate()


@pytest.mark.asyncio
async def test_gemini_decision_template_config_validation_and_provider_manager(
    monkeypatch,
):
    from astrbot.core.provider.sources.gemini_decision_source import (
        GeminiDecisionProvider,
    )
    from astrbot.dashboard.services.config_service import validate_config

    monkeypatch.setenv("ASTRBOT_TEST_GEMINI_DECISION_KEY", "AIza-env")
    metadata = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"]
    template = metadata["config_template"]["Gemini Decisions"]
    assert template["type"] == "gemini_decision"
    assert template["provider"] == "google"
    assert template["provider_type"] == "decision"
    assert template["api_base"] == "https://generativelanguage.googleapis.com/v1beta"
    assert template["model"] == "gemini-decision-1"
    assert template["auth_mode"] == "auto"
    assert metadata["items"]["auth_mode"]["condition"] == {"type": "gemini_decision"}

    errors, saved = validate_config(
        {"provider": [{**template, "key": "$ASTRBOT_TEST_GEMINI_DECISION_KEY"}]},
        CONFIG_METADATA_2,
        is_core=True,
    )
    assert errors == []
    assert saved["provider"][0]["key"] == "$ASTRBOT_TEST_GEMINI_DECISION_KEY"

    config = {
        "provider": [],
        "provider_sources": [],
        "provider_settings": {},
    }
    acm = MagicMock()
    acm.confs = {"default": config}
    acm.get_conf.return_value = config
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    manager = ProviderManager(acm, MagicMock(), persona_manager)

    await manager.load_provider(
        {
            **template,
            "id": "gemini_dec",
            "key": "$ASTRBOT_TEST_GEMINI_DECISION_KEY",
        }
    )
    loaded = manager.inst_map["gemini_dec"]
    try:
        assert isinstance(loaded, GeminiDecisionProvider)
        assert loaded.meta().provider_type == ProviderType.DECISION
        assert loaded.meta().model == "gemini-decision-1"
        assert loaded.client.headers.get("x-goog-api-key") == "AIza-env"
        assert manager.curr_decision_provider_inst is loaded
    finally:
        await manager.terminate_provider("gemini_dec")

    assert loaded.client.is_closed
