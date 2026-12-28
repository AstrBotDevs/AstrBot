from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx

from astrbot import logger

from ..entities import (
    DecisionAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionInput,
    DecisionMedia,
    DecisionQuestion,
    DecisionScoreQuestion,
    DecisionState,
    ProviderType,
)
from ..register import register_provider_adapter
from .decision_common import (
    DecisionQuestionSpec,
    HttpDecisionProvider,
    encode_json_body,
    normalize_decision_endpoint,
    validate_probability_map,
    validate_question_type,
    validate_score_criteria,
)

_DEFAULT_API_BASE = "https://api.openai.com/v1"
_MAX_QUESTIONS = 400
_MAX_SCORE_LEVELS = 10
# Decisions API schema limit for input_image.image_url.
_MAX_IMAGE_URL_LENGTH = 1_073_741_824


def _input_parts(decision_input: DecisionInput) -> list[dict[str, object]]:
    """Convert explicit DecisionInput into OpenAI input_text and input_image parts.

    Args:
        decision_input: Ordered text strings and image media.

    Returns:
        OpenAI content parts in the original order.

    Raises:
        ValueError: The content is empty or holds media the API cannot express.
    """
    if not isinstance(decision_input.content, list) or not decision_input.content:
        raise ValueError("DecisionInput requires a non-empty content list")
    content: list[dict[str, object]] = []
    for part in decision_input.content:
        if isinstance(part, str):
            content.append({"type": "input_text", "text": part})
            continue
        if not isinstance(part, DecisionMedia):
            raise ValueError("DecisionInput requires text or DecisionMedia")
        if part.type != "image":
            raise ValueError("OpenAI decision media supports images only")
        # Decisions docs list no image formats; OpenAI validates the file.
        if not isinstance(part.mime_type, str):
            raise ValueError("OpenAI decision images require an image/* MIME type")
        mime_type = part.mime_type.strip()
        subtype = mime_type.removeprefix("image/")
        if (
            not mime_type.startswith("image/")
            or not subtype
            or any(ch.isspace() or ch in ";," for ch in subtype)
        ):
            raise ValueError("OpenAI decision images require an image/* MIME type")
        # OpenAI image detail uses a different enum; never map or drop it.
        if part.resolution is not None:
            raise ValueError(
                "OpenAI decision images do not support resolution; "
                "image detail uses the API default"
            )
        if (part.data is None) == (part.uri is None):
            raise ValueError("DecisionMedia requires exactly one of data or uri")
        if part.data is not None:
            if not isinstance(part.data, str) or not part.data:
                raise ValueError("DecisionMedia data must be non-empty base64")
            if part.data[:5].lower() == "data:":
                raise ValueError(
                    "DecisionMedia data must be raw base64 without a data URI prefix"
                )
            # Check the API URL limit before allocating the concatenated data URI.
            if (
                len("data:") + len(mime_type) + len(";base64,") + len(part.data)
                > _MAX_IMAGE_URL_LENGTH
            ):
                raise ValueError("OpenAI decision image exceeds the 1 GiB URL limit")
            image_url = f"data:{mime_type};base64,{part.data}"
        else:
            # The API pattern ^(data:|https?://) is case-sensitive.
            if not isinstance(part.uri, str) or not part.uri.startswith(
                ("http://", "https://")
            ):
                raise ValueError("OpenAI decision image uri must be an HTTP(S) URL")
            try:
                uri_host = httpx.URL(part.uri).host
            except httpx.InvalidURL:
                uri_host = ""
            if not uri_host:
                raise ValueError("OpenAI decision image uri must be an HTTP(S) URL")
            if len(part.uri) > _MAX_IMAGE_URL_LENGTH:
                raise ValueError("OpenAI decision image exceeds the 1 GiB URL limit")
            image_url = part.uri
        content.append({"type": "input_image", "image_url": image_url})
    return content


def _extract_list_probabilities(
    raw_probabilities: object,
    *,
    expect_int_label: bool = False,
) -> dict[str, object] | None:
    if not isinstance(raw_probabilities, list):
        return None
    mapped: dict[str, object] = {}
    for entry in raw_probabilities:
        if not isinstance(entry, Mapping):
            return None
        value = entry.get("value")
        if expect_int_label:
            if not isinstance(value, int) or isinstance(value, bool):
                return None
            key = str(value)
            if entry.get("label") != key:
                return None
        elif not isinstance(value, str):
            return None
        else:
            key = value
        if key in mapped:
            return None
        mapped[key] = entry.get("probability")
    return mapped


@register_provider_adapter(
    "openai_decision",
    "OpenAI Decisions API provider",
    provider_type=ProviderType.DECISION,
)
class OpenAIDecisionProvider(HttpDecisionProvider):
    """Decision provider backed by the OpenAI Decisions API (``POST /decisions``).

    The adapter is independent of chat providers: it never joins the main agent
    flow and only answers questions sent through ``DecisionService``.
    """

    def __init__(
        self,
        provider_config: dict[str, Any],
        provider_settings: dict[str, Any],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(
            provider_config,
            provider_settings,
            endpoint=normalize_decision_endpoint(
                provider_config.get("api_base"),
                default_base=_DEFAULT_API_BASE,
            ),
            vendor_name="OpenAI",
            auth_header="Authorization",
            auth_scheme="Bearer ",
            transport=transport,
        )

    def _prepare_request(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None,
    ) -> tuple[bytes, dict[str, DecisionQuestionSpec]]:
        if not 1 <= len(questions) <= _MAX_QUESTIONS:
            raise ValueError("OpenAI decision requests require 1 to 400 questions")

        specs: dict[str, DecisionQuestionSpec] = {}
        payload_questions: list[dict[str, object]] = []
        for index, (head, raw_question) in enumerate(questions.items()):
            name = f"q{index}"
            question = validate_question_type(head, raw_question)
            if isinstance(question.instructions, DecisionInput):
                parts = _input_parts(question.instructions)
                if not any(
                    part["type"] == "input_image" or str(part["text"]).strip()
                    for part in parts
                ):
                    raise ValueError(f"question {head} must not be empty")
                instructions: object = parts
            elif isinstance(question.instructions, str):
                instructions_text = question.instructions.strip()
                if not instructions_text:
                    raise ValueError(f"question {head} must not be empty")
                instructions = instructions_text
            else:
                raise ValueError(
                    f"question {head} instructions must be a string or DecisionInput"
                )

            if isinstance(question, DecisionChoiceQuestion):
                if not isinstance(question.criteria, Mapping):
                    raise ValueError(f"question {head} criteria must be a mapping")
                if not 2 <= len(question.criteria) <= 255:
                    raise ValueError(
                        f"question {head} requires 2 to 255 criteria entries"
                    )
                choices = [
                    {"value": str(option_id), "description": str(description)}
                    for option_id, description in question.criteria.items()
                ]
                payload_questions.append(
                    {
                        "type": "choice",
                        "name": name,
                        "instructions": instructions,
                        "choices": choices,
                    }
                )
                specs[name] = DecisionQuestionSpec(
                    head=head,
                    kind="choice",
                    expected_keys=frozenset(item["value"] for item in choices),
                )
            elif isinstance(question, DecisionScoreQuestion):
                levels, legend = validate_score_criteria(
                    head,
                    question.criteria,
                    max_levels=_MAX_SCORE_LEVELS,
                )
                # Labels are the 0-based level indices, matching the legend keys.
                payload_questions.append(
                    {
                        "type": "score",
                        "name": name,
                        "instructions": instructions,
                        "levels": [
                            {"label": str(level_index), "description": level}
                            for level_index, level in enumerate(levels)
                        ],
                    }
                )
                specs[name] = DecisionQuestionSpec(
                    head=head,
                    kind="score",
                    legend=legend,
                )
            else:
                payload_questions.append(
                    {"type": "predicate", "name": name, "instructions": instructions}
                )
                specs[name] = DecisionQuestionSpec(head=head, kind="boolean")

        if isinstance(state, DecisionInput):
            request_input: object = [
                {"type": "message", "role": "user", "content": _input_parts(state)}
            ]
        elif state is None or isinstance(state, str):
            request_input = state or ""
        elif isinstance(state, (dict, list)):
            if isinstance(state, dict) or all(isinstance(item, dict) for item in state):
                request_input = [
                    {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_json", "data": state}],
                    }
                ]
            else:
                try:
                    request_input = json.dumps(
                        state, ensure_ascii=False, allow_nan=False
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        f"OpenAI decision state is not JSON serializable: {exc}"
                    ) from exc
        else:
            raise ValueError(
                "OpenAI decision state must be a string, a dict, a list, "
                "or DecisionInput"
            )

        body = encode_json_body(
            {
                "model": self.model,
                "input": request_input,
                "questions": payload_questions,
            },
            error_message="OpenAI decision state is not JSON serializable",
        )
        return body, specs

    def _parse_response(
        self,
        body: object,
        specs: dict[str, DecisionQuestionSpec],
    ) -> Mapping[str, DecisionAnswer]:
        raw_answers = body.get("answers") if isinstance(body, Mapping) else None
        if not isinstance(raw_answers, list):
            logger.warning("[OpenAI Decision] Invalid response")
            raise DecisionError("OpenAI decision endpoint returned an invalid response")

        # Answers are matched by name, never by position.
        answers_by_name: dict[str, Mapping[str, object]] = {}
        for raw_answer in raw_answers:
            name = raw_answer.get("name") if isinstance(raw_answer, Mapping) else None
            if (
                not isinstance(name, str)
                or name not in specs
                or name in answers_by_name
            ):
                logger.warning("[OpenAI Decision] Unknown or duplicate answer name")
                raise DecisionError(
                    "OpenAI decision endpoint returned an unknown or duplicate "
                    "answer name"
                )
            answers_by_name[name] = raw_answer

        answers: dict[str, DecisionAnswer] = {}
        for name, spec in specs.items():
            raw_answer = answers_by_name.get(name)
            if raw_answer is None:
                logger.warning(f"[OpenAI Decision] Missing answer for {spec.head}")
                raise DecisionError(
                    f"OpenAI decision endpoint returned no answer for {spec.head}"
                )
            answer_type = raw_answer.get("type")
            if answer_type == "refusal":
                logger.warning(f"[OpenAI Decision] Model refused question {spec.head}")
                raise DecisionError(
                    f"OpenAI decision model refused question {spec.head}"
                )

            if spec.kind == "boolean":
                answers[spec.head] = self._require_boolean(
                    raw_answer.get("probability")
                    if answer_type == "predicate"
                    else None
                )
                continue

            expected_keys = (
                spec.legend.keys()
                if spec.kind == "score" and spec.legend is not None
                else spec.expected_keys
            )
            prob_map = (
                _extract_list_probabilities(
                    raw_answer.get("probabilities"),
                    expect_int_label=spec.kind == "score",
                )
                if answer_type == spec.kind
                else None
            )
            probabilities = (
                validate_probability_map(prob_map, expected_keys)
                if prob_map is not None
                else None
            )
            if spec.kind == "score" and spec.legend is not None:
                answers[spec.head] = self._require_score(
                    raw_answer.get("score"),
                    raw_answer.get("confidence"),
                    spec.legend,
                    probabilities,
                )
            else:
                answers[spec.head] = self._require_choice(
                    raw_answer.get("choice"),
                    raw_answer.get("confidence"),
                    probabilities,
                )

        return answers
