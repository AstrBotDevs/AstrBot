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
    DecisionInput,
    DecisionScoreAnswer,
    DecisionScoreQuestion,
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
        criteria = question.get("criteria", {})
        if set(criteria) != {"true", "false"} or any(
            not description.strip() for description in criteria.values()
        ):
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
    ("questions", "state"),
    [
        ({"a": DecisionBooleanQuestion("Is it ok?")}, DecisionInput(["text"])),
        ({"a": DecisionBooleanQuestion(DecisionInput(["Is it ok?"]))}, None),
    ],
)
async def test_system_one_rejects_explicit_decision_input(questions, state):
    handler = MagicMock(side_effect=AssertionError("no request expected"))
    provider = _provider(handler)
    try:
        with pytest.raises(ValueError):
            await provider.ask(questions, state)
    finally:
        await provider.terminate()

    handler.assert_not_called()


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
@pytest.mark.parametrize(
    "remote_legend",
    [
        {"0": "Wrong", "1": "High"},
        None,
    ],
)
async def test_system_one_score_uses_local_legend_regardless_of_remote_legend(
    remote_legend,
):
    rating_answer = {
        "score": 1.0,
        "probabilities": {"0": 0.0, "1": 1.0},
        "confidence": 0.9,
    }
    if remote_legend is not None:
        rating_answer["legend"] = remote_legend
    provider = _provider(
        lambda request: httpx.Response(200, json={"answers": {"rating": rating_answer}})
    )
    try:
        answers = await provider.ask(
            {"rating": DecisionScoreQuestion("Rate it", ["Low", "High"])}
        )
    finally:
        await provider.terminate()

    assert answers["rating"] == DecisionScoreAnswer(
        score=1.0,
        legend={"0": "Low", "1": "High"},
        probabilities={"0": 0.0, "1": 1.0},
        confidence=0.9,
    )


@pytest.mark.asyncio
async def test_system_one_invalid_choice_sanitizes_response_content(caplog):
    caplog.set_level(logging.WARNING, logger="astrbot")
    provider = _provider(
        lambda request: httpx.Response(
            200,
            json={
                "answers": {
                    "decision": {
                        "choice": "other",
                        "confidence": 0.9,
                        "probabilities": {"respond": 0.8, "ignore": 0.2},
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

    assert "jitter-observed" not in str(exc_info.value)
    assert "jitter-observed" not in caplog.text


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
            {"answer": DecisionBooleanAnswer(probability=0.6)},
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


def _manager(default_conf: object = None) -> ProviderManager:
    config = {"provider": [], "provider_sources": [], "provider_settings": {}}
    acm = MagicMock()
    acm.confs = {"default": config}
    acm.get_conf.return_value = config
    if default_conf is not None:
        acm.default_conf = default_conf
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    return ProviderManager(acm, MagicMock(), persona_manager)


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
    manager = _manager()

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
    manager = _manager()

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
    manager = _manager()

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
    manager = _manager(default_conf=config)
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
