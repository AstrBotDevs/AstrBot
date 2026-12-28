import base64
import copy
import json
import logging
import traceback
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import pytest_asyncio

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.decision import DecisionService
from astrbot.core.provider.entities import (
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionInput,
    DecisionMedia,
    DecisionScoreAnswer,
    DecisionScoreQuestion,
    ProviderType,
)
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.sources.gemini_decision_source import GeminiDecisionProvider
from astrbot.dashboard.services.config_service import validate_config

ENDPOINT = "https://gemini.test/v1beta/decisions"
BOOLEAN = DecisionBooleanQuestion("Is it urgent?")
CHOICE = DecisionChoiceQuestion(
    "What should support do?", {"reply": "Reply", "wait": ""}
)
SCORE = DecisionScoreQuestion("How severe is it?", ["None", "Degraded", "Down"])
BOOL_ANSWER = {"type": "noul", "noul": 0.05, "confidence": 0.95}
CHOICE_ANSWER = {
    "type": "choice",
    "choice": "reply",
    "confidence": 0.8,
    "probabilities": {"reply": 0.8, "wait": 0.2},
}
SCORE_ANSWER = {
    "type": "score",
    "score": 1.35,
    "confidence": 0.72,
    "probabilities": {"2": 0.45, "0": 0.1, "1": 0.45},
    "legend": {"2": "Down", "0": "None", "1": "Degraded"},
}


@pytest_asyncio.fixture
async def provider_factory():
    """Create mock providers and close their clients after each test.

    Yields:
        A factory accepting an HTTP handler and provider configuration overrides.
    """
    providers = []

    def create(handler, **overrides):
        config = {
            "id": "gemini_decision_test",
            "type": "gemini_decision",
            "provider_type": "decision",
            "api_base": "https://gemini.test/v1beta",
            "model": "gemini-decision-2",
            "key": "test-key",
            "custom_headers": {"X-Test": "yes", "X-Goog-Api-Key": "old-key"},
        }
        config.update(overrides)
        provider = GeminiDecisionProvider(
            config, {}, transport=httpx.MockTransport(handler)
        )
        providers.append(provider)
        return provider

    try:
        yield create
    finally:
        for provider in providers:
            await provider.terminate()
            assert provider.client.is_closed


def _manager():
    config = {"provider": [], "provider_sources": [], "provider_settings": {}}
    acm = MagicMock()
    acm.confs = {"default": config}
    acm.get_conf.return_value = config
    persona_manager = MagicMock()
    persona_manager.default_persona = ""
    return ProviderManager(acm, MagicMock(), persona_manager)


@pytest.mark.asyncio
@pytest.mark.parametrize("probability", [0.0, 1.0])
async def test_noul_accepts_full_probability_range(provider_factory, probability):
    def handler(request):
        answer = {"type": "noul", "noul": probability, "confidence": 1.0}
        return httpx.Response(200, json={"answers": {"q0": answer}})

    provider = provider_factory(handler)
    answers = await provider.ask({"answer": BOOLEAN})
    assert answers["answer"].probability == probability


@pytest.mark.asyncio
async def test_mixed_questions_match_names_and_preserve_answer_semantics(
    provider_factory,
):
    sent = []
    choice_criteria = dict(CHOICE.criteria)
    score_criteria = list(SCORE.criteria)
    questions = {
        "需要回复？": BOOLEAN,
        "action": DecisionChoiceQuestion(" Pick ", MappingProxyType(choice_criteria)),
        "severity": DecisionScoreQuestion(SCORE.instructions, score_criteria),
    }

    def handler(request):
        sent.append(request)
        choice_criteria.clear()
        score_criteria.clear()
        questions.clear()
        return httpx.Response(
            200,
            json={
                "answers": {
                    "q2": SCORE_ANSWER,
                    "q0": BOOL_ANSWER,
                    "q1": CHOICE_ANSWER,
                }
            },
        )

    provider = provider_factory(handler)
    answers = await provider.ask(questions, "The service is down.")
    assert len(sent) == 1
    request = sent[0]
    assert str(request.url) == ENDPOINT
    assert request.headers["x-goog-api-key"] == "test-key"
    assert "authorization" not in request.headers
    assert request.headers["x-test"] == "yes"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "model": "gemini-decision-2",
        "input": "The service is down.",
        "questions": {
            "q0": {"type": "noul", "instructions": BOOLEAN.instructions},
            "q1": {
                "type": "choice",
                "instructions": "Pick",
                "criteria": CHOICE.criteria,
            },
            "q2": {
                "type": "score",
                "instructions": SCORE.instructions,
                "criteria": SCORE.criteria,
            },
        },
    }
    assert answers["需要回复？"] == DecisionBooleanAnswer(probability=0.05)
    assert answers["action"] == DecisionChoiceAnswer(
        "reply", 0.8, {"reply": 0.8, "wait": 0.2}, 0.8
    )
    assert answers["severity"] == DecisionScoreAnswer(
        1.35, SCORE_ANSWER["legend"], SCORE_ANSWER["probabilities"], 0.72
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    [
        None,
        "",
        "中文",
        {},
        [1, "text"],
        {"role": "system", "type": "image", "image_url": "https://private.test/a"},
        [
            {
                "type": "image",
                "uri": "https://example.com/a.png",
                "mime_type": "image/png",
            }
        ],
    ],
)
async def test_state_remains_plain_text_or_business_json(provider_factory, state):
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"answers": {"q0": BOOL_ANSWER}})

    provider = provider_factory(handler)
    await provider.ask({"answer": BOOLEAN}, state)
    value = sent[0]["input"]
    assert isinstance(value, str)
    if isinstance(state, (dict, list)):
        assert json.loads(value) == state
    else:
        assert value == (state or "{}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    [42, [object()], {"x": float("nan")}, [float("inf")], "\ud800"],
)
async def test_invalid_state_never_sends_a_request(provider_factory, state):
    handler = MagicMock(side_effect=AssertionError("No request expected"))
    provider = provider_factory(handler)
    with pytest.raises(ValueError):
        await provider.ask({"answer": BOOLEAN}, state)
    handler.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question",
    [
        object(),
        DecisionBooleanQuestion(" "),
        DecisionChoiceQuestion("Pick", ["a", "b"]),
        DecisionChoiceQuestion("Pick", {"a": "one"}),
        DecisionChoiceQuestion("Pick", {str(i): "" for i in range(256)}),
        DecisionChoiceQuestion("Pick", {"": "", "b": ""}),
        DecisionChoiceQuestion("Pick", {"a": None, "b": ""}),
        DecisionScoreQuestion("Rate", ["one"]),
        DecisionScoreQuestion("Rate", ["low", " "]),
        DecisionScoreQuestion("Rate", [str(i) for i in range(256)]),
    ],
)
async def test_invalid_questions_never_send_a_request(provider_factory, question):
    handler = MagicMock(side_effect=AssertionError("No request expected"))
    provider = provider_factory(handler)
    with pytest.raises(ValueError):
        await provider.ask({"answer": question})
    handler.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 1000, 1001])
async def test_question_count_boundaries(provider_factory, count):
    def handler(request):
        payload = json.loads(request.content)
        assert len(payload["questions"]) == count
        return httpx.Response(
            200, json={"answers": dict.fromkeys(payload["questions"], BOOL_ANSWER)}
        )

    transport = MagicMock(side_effect=handler)
    provider = provider_factory(transport)
    questions = dict.fromkeys((str(i) for i in range(count)), BOOLEAN)
    if 1 <= count <= 1000:
        assert set(await provider.ask(questions)) == set(questions)
        transport.assert_called_once()
    else:
        with pytest.raises(ValueError):
            await provider.ask(questions)
        transport.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "safety",
        "prohibited_content",
        "blocklist",
        "image_safety",
        "content_blocked",
    ],
)
async def test_http_safety_blocks_whole_batch_without_leaking_input(
    provider_factory, code, caplog
):
    private_state = "private-context"
    handler = MagicMock(
        return_value=httpx.Response(
            400,
            json={
                "error": {
                    "code": code,
                    "message": "test-key private-context",
                }
            },
        )
    )
    provider = provider_factory(handler)
    caplog.set_level(logging.WARNING, logger="astrbot")
    with pytest.raises(DecisionError, match="blocked") as exc:
        await provider.ask(
            {"a": BOOLEAN, "b": CHOICE}, private_state, request_max_retries=2
        )
    handler.assert_called_once()
    output = caplog.text + "".join(traceback.format_exception(exc.value))
    assert "private-context" not in output and "test-key" not in output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected_status"),
    [
        ({}, "HTTP 400"),
        (
            {"error": {"code": "private-context", "message": "private-context"}},
            "HTTP 400",
        ),
        (
            {"error": {"code": "invalid_request", "message": "private-context"}},
            "HTTP 400 (invalid_request)",
        ),
    ],
)
async def test_other_bad_requests_remain_http_errors(
    provider_factory, body, expected_status, caplog
):
    provider = provider_factory(lambda request: httpx.Response(400, json=body))
    caplog.set_level(logging.ERROR, logger="astrbot")
    with pytest.raises(DecisionError, match="HTTP 400") as exc:
        await provider.ask({"answer": BOOLEAN})
    assert str(exc.value) == f"Gemini decision endpoint returned {expected_status}"
    assert f"[Gemini Decision] {expected_status}" in caplog.text
    assert "private-context" not in caplog.text + "".join(
        traceback.format_exception(exc.value)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("question", "answer", "changes"),
    [
        (BOOLEAN, BOOL_ANSWER, {"type": "predicate"}),
        (SCORE, SCORE_ANSWER, {"legend": {"0": "Wrong", "1": "Degraded", "2": "Down"}}),
        (SCORE, SCORE_ANSWER, {"probabilities": {"1": 0.5, "2": 0.5}}),
    ],
)
async def test_rejects_invalid_answer_contract(
    provider_factory, question, answer, changes
):
    provider = provider_factory(
        lambda request: httpx.Response(
            200,
            content=json.dumps({"answers": {"q0": {**answer, **changes}}}),
        )
    )
    with pytest.raises(DecisionError, match="invalid"):
        await provider.ask({"answer": question})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        [],
        {"answers": []},
        {"answers": {}},
        {"answers": {"q0": BOOL_ANSWER, "extra": BOOL_ANSWER}},
        {"answers": {"q0": None}},
    ],
)
async def test_rejects_incomplete_or_malformed_batches(provider_factory, body):
    provider = provider_factory(lambda request: httpx.Response(200, json=body))
    with pytest.raises(DecisionError):
        await provider.ask({"answer": BOOLEAN})


@pytest.mark.asyncio
async def test_default_endpoint(provider_factory):
    expected = "https://generativelanguage.googleapis.com/v1beta/decisions"

    def handler(request):
        assert str(request.url) == expected
        return httpx.Response(200, json={"answers": {"q0": BOOL_ANSWER}})

    provider = provider_factory(handler, api_base="")
    await provider.ask({"q": BOOLEAN})


@pytest.mark.asyncio
async def test_service_integration_and_explicit_input_forwarding(provider_factory):
    from astrbot.api.provider import (
        DecisionInput as PublicInput,
    )
    from astrbot.api.provider import (
        DecisionMedia as PublicMedia,
    )

    received_inputs = []

    def handler(request):
        body = json.loads(request.content)
        assert body["input"], "Gemini requires non-empty input"
        received_inputs.append(body["input"])
        question = body["questions"]["q0"]
        if question["instructions"] == "Fail?":
            return httpx.Response(503)
        if question["type"] == "choice":
            answer = {
                "type": "choice",
                "choice": "o2",
                "confidence": 0.7,
                "probabilities": {"o1": 0.3, "o2": 0.7},
            }
        else:
            answer = BOOL_ANSWER
        return httpx.Response(200, json={"answers": {"q0": answer}})

    provider = provider_factory(handler)
    manager = _manager()
    manager.get_using_provider_async = AsyncMock(return_value=provider)
    service = DecisionService(manager)

    choice = await service.choose("Pick", {"short": "Brief", "long": "Detailed"})
    assert choice.choice == "long"
    assert choice.probabilities == {"short": 0.3, "long": 0.7}
    assert await service.yes_no("Urgent?", state="") is False
    assert await service.yes_no("Urgent?", threshold=0.05) is True
    assert await service.yes_no("Fail?", default=True) is True
    with pytest.raises(DecisionError):
        await service.yes_no("Fail?")

    media_state = PublicInput(
        ["Photo:", PublicMedia("image", "image/png", uri="https://example.com/a.png")]
    )
    assert await service.yes_no("Is it true?", state=media_state) is False
    assert received_inputs[-1][1]["type"] == "image"


@pytest.mark.asyncio
async def test_template_config_save_manager_reload_and_test(monkeypatch):
    template = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"][
        "config_template"
    ]["Gemini Decisions"]
    assert template["model"] == "gemini-decision-2"
    assert template["api_base"] == "https://generativelanguage.googleapis.com/v1beta"
    assert template["provider"] == "google"
    monkeypatch.setenv("ASTRBOT_TEST_GEMINI_DECISION_KEY", "env-key")
    errors, validated = validate_config(
        {"provider": [{**template, "key": "$ASTRBOT_TEST_GEMINI_DECISION_KEY"}]},
        CONFIG_METADATA_2,
        is_core=True,
    )
    assert errors == []
    assert validated["provider"][0]["key"] == "$ASTRBOT_TEST_GEMINI_DECISION_KEY"

    class SavedConfig(dict):
        save_config = MagicMock()

    saved = SavedConfig(provider=[], provider_sources=[], provider_settings={})
    manager = _manager()
    manager.acm.default_conf = saved
    await manager.create_provider(copy.deepcopy(validated["provider"][0]))
    first = manager.inst_map["gemini_decision"]
    try:
        assert isinstance(first, GeminiDecisionProvider)
        assert first.client.headers["x-goog-api-key"] == "env-key"
        assert first.meta().provider_type == ProviderType.DECISION
        assert manager.curr_decision_provider_inst is first
        await manager.update_provider("gemini_decision", {**template, "key": "new-key"})
        current = manager.inst_map["gemini_decision"]
        assert first.client.is_closed
        assert current.client.headers["x-goog-api-key"] == "new-key"
        assert await manager.get_using_provider_async(ProviderType.DECISION) is current
        current.client.post = AsyncMock(
            return_value=httpx.Response(
                200,
                json={"answers": {"q0": BOOL_ANSWER}},
                request=httpx.Request("POST", ENDPOINT),
            )
        )
        await current.test()
        sent = json.loads(current.client.post.call_args.kwargs["content"])
        assert sent["questions"]["q0"]["type"] == "noul"
        assert sent["input"] == "{}"
    finally:
        await manager.terminate_provider("gemini_decision")
    assert current.client.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("media", "expected_block"),
    [
        (
            DecisionMedia("image", "image/png", data="AA==", resolution="high"),
            {
                "type": "image",
                "mime_type": "image/png",
                "data": "AA==",
                "resolution": "high",
            },
        ),
        (
            DecisionMedia("audio", "audio/wav", uri="https://example.com/clip.wav"),
            {
                "type": "audio",
                "mime_type": "audio/wav",
                "uri": "https://example.com/clip.wav",
            },
        ),
        (
            DecisionMedia(
                "video", "video/mp4", uri="https://example.com/v.mp4", resolution="low"
            ),
            {
                "type": "video",
                "mime_type": "video/mp4",
                "uri": "https://example.com/v.mp4",
                "resolution": "low",
            },
        ),
        (
            DecisionMedia("document", "application/pdf", data="AA==", resolution="low"),
            {
                "type": "document",
                "mime_type": "application/pdf",
                "data": "AA==",
                "resolution": "low",
            },
        ),
    ],
)
async def test_explicit_media_preserves_wire_blocks_and_order(
    provider_factory, media, expected_block
):
    state = DecisionInput(content=["Context:\n", media, "\nEnd."])
    original = copy.deepcopy(state)

    def handler(request):
        assert json.loads(request.content)["input"] == [
            {"type": "text", "text": "Context:\n"},
            expected_block,
            {"type": "text", "text": "\nEnd."},
        ]
        return httpx.Response(200, json={"answers": {"q0": BOOL_ANSWER}})

    provider = provider_factory(handler)
    await provider.ask({"answer": BOOLEAN}, state)
    assert state == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "message"),
    [
        (DecisionInput([]), "non-empty content list"),
        (DecisionInput([""]), "text must not be empty"),
        (
            DecisionInput([{"type": "image", "uri": "https://example.com/a"}]),
            "DecisionMedia",
        ),
        (DecisionInput(["\ud800"]), "request is not JSON serializable"),
        (
            DecisionInput([DecisionMedia("image", "image/png")]),
            "exactly one of data or uri",
        ),
        (
            DecisionInput(
                [
                    DecisionMedia(
                        "image",
                        "image/png",
                        data="AA==",
                        uri="https://example.com/private-context",
                    )
                ]
            ),
            "exactly one of data or uri",
        ),
        (
            DecisionInput([DecisionMedia("image", "image/png", data="")]),
            "non-empty base64",
        ),
        (
            DecisionInput(
                [DecisionMedia("image", "image/png", uri="http://example.com/a.png")]
            ),
            "requires an HTTPS URI",
        ),
        (
            DecisionInput(
                [
                    DecisionMedia(
                        "image",
                        "image/png",
                        uri="https://example.com:bad/private-context",
                    )
                ]
            ),
            "valid HTTPS URI",
        ),
        (
            DecisionInput([DecisionMedia("thought", "image/png", data="AA==")]),
            "media type or MIME type",
        ),
        (
            DecisionInput([DecisionMedia("image", " ", data="AA==")]),
            "media type or MIME type",
        ),
        (
            DecisionInput(
                [DecisionMedia("audio", "audio/wav", data="AA==", resolution="low")]
            ),
            "media resolution",
        ),
        (
            DecisionInput(
                [
                    DecisionMedia(
                        "video", "video/mp4", data="AA==", resolution="ultra_high"
                    )
                ]
            ),
            "media resolution",
        ),
        (
            DecisionInput(
                [DecisionMedia("image", "image/png", data="AA==", resolution="unknown")]
            ),
            "media resolution",
        ),
        ({"private-context": object()}, "state is not JSON serializable"),
    ],
)
async def test_invalid_input_is_rejected_without_exposing_data(
    provider_factory, state, message, caplog
):
    handler = MagicMock(side_effect=AssertionError("No request expected"))
    provider = provider_factory(handler)
    with pytest.raises(ValueError, match=message) as error:
        await provider.ask({"q": BOOLEAN}, state)
    handler.assert_not_called()
    assert "private-context" not in str(error.value) + caplog.text
    assert error.value.__suppress_context__ or error.value.__context__ is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["image", "document"])
@pytest.mark.parametrize("size", [3, 4])
async def test_inline_media_size_limits(provider_factory, monkeypatch, kind, size):
    from astrbot.core.provider.sources import gemini_decision_source

    monkeypatch.setattr(gemini_decision_source, "_MAX_INLINE_MEDIA_BYTES", 6)
    monkeypatch.setattr(gemini_decision_source, "_MAX_INLINE_PDF_BYTES", 3)
    media = DecisionMedia(
        kind,
        "image/png" if kind == "image" else "application/pdf",
        data=base64.b64encode(b"x" * size).decode("ascii"),
    )
    state = DecisionInput([media, media] if kind == "image" else [media])
    handler = MagicMock(
        return_value=httpx.Response(200, json={"answers": {"q0": BOOL_ANSWER}})
    )
    provider = provider_factory(handler)
    if size == 4:
        with pytest.raises(ValueError, match="exceeds"):
            await provider.ask({"q": BOOLEAN}, state)
        handler.assert_not_called()
    else:
        assert (await provider.ask({"q": BOOLEAN}, state))["q"].probability == 0.05


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", ["=", "=="])
async def test_short_malformed_base64_does_not_undercount_media_bytes(
    provider_factory, monkeypatch, padding
):
    from astrbot.core.provider.sources import gemini_decision_source

    monkeypatch.setattr(gemini_decision_source, "_MAX_INLINE_MEDIA_BYTES", 3)
    oversized = DecisionMedia(
        "image",
        "image/png",
        data=base64.b64encode(b"x" * 4).decode("ascii"),
    )
    malformed = DecisionMedia("image", "image/png", data=padding)
    handler = MagicMock(side_effect=AssertionError("No request expected"))
    provider = provider_factory(handler)
    with pytest.raises(ValueError, match="exceeds"):
        await provider.ask({"q": BOOLEAN}, DecisionInput([malformed, oversized]))
    handler.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("count", "score_error", "valid"),
    [(255, 0.0, True), (255, 0.0005, True), (11, 0.002, False)],
)
async def test_score_levels_and_expectation_at_extended_boundaries(
    provider_factory, count, score_error, valid
):
    criteria = [f"Level {i}" for i in range(count)]

    def handler(request):
        assert json.loads(request.content)["questions"]["q0"]["criteria"] == criteria
        return httpx.Response(
            200,
            json={
                "answers": {
                    "q0": {
                        "type": "score",
                        "score": (0.25 + score_error) * (count - 1),
                        "confidence": 0.75,
                        "legend": {str(i): s for i, s in enumerate(criteria)},
                        "probabilities": {
                            str(i): (0.75 if i == 0 else 0.25 if i == count - 1 else 0)
                            for i in range(count)
                        },
                    }
                }
            },
        )

    provider = provider_factory(handler)
    if not valid:
        with pytest.raises(DecisionError):
            await provider.ask({"q": DecisionScoreQuestion("Rate", criteria)})
    else:
        answer = (await provider.ask({"q": DecisionScoreQuestion("Rate", criteria)}))[
            "q"
        ]
        assert answer.score == (0.25 + score_error) * (count - 1)
        assert len(answer.legend) == count
        assert len(answer.probabilities) == count
