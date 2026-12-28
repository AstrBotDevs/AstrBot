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

_DEFAULT_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_MAX_QUESTIONS = 1000
_MAX_SCORE_LEVELS = 255
_MAX_INLINE_MEDIA_BYTES = 100_000_000
_MAX_INLINE_PDF_BYTES = 50_000_000
_MEDIA_TYPES = ("image", "audio", "video", "document")
_MEDIA_RESOLUTIONS = ("low", "medium", "high", "ultra_high")
_SAFETY_ERROR_CODES = (
    "safety",
    "prohibited_content",
    "blocklist",
    "image_safety",
    "content_blocked",
)


def _build_input(state: DecisionState | None) -> str | list[dict[str, object]]:
    """Convert explicit media or business context to Gemini input.

    Args:
        state: Text, business JSON, or explicit text/media content.

    Returns:
        Non-empty text or ordered Gemini content blocks.

    Raises:
        ValueError: The input is unsupported, malformed, or not JSON serializable.
    """
    if state is None or isinstance(state, str):
        # Gemini rejects empty text; represent absent context as JSON text.
        return state or "{}"
    if isinstance(state, (dict, list)):
        try:
            return json.dumps(state, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("Gemini decision state is not JSON serializable") from None
    if not isinstance(state, DecisionInput):
        raise ValueError(
            "Gemini decision state must be a string, a dict, a list, or DecisionInput"
        )
    if not isinstance(state.content, list) or not state.content:
        raise ValueError("DecisionInput requires a non-empty content list")
    content: list[dict[str, object]] = []
    inline_bytes = 0
    for part in state.content:
        if isinstance(part, str):
            if not part:
                raise ValueError("DecisionInput text must not be empty")
            content.append({"type": "text", "text": part})
            continue
        if not isinstance(part, DecisionMedia):
            raise ValueError("DecisionInput requires text or DecisionMedia")
        if (
            part.type not in _MEDIA_TYPES
            or not isinstance(part.mime_type, str)
            or not part.mime_type.strip()
        ):
            raise ValueError("Unsupported Gemini decision media type or MIME type")
        if (part.data is None) == (part.uri is None):
            raise ValueError("DecisionMedia requires exactly one of data or uri")
        block: dict[str, object] = {
            "type": part.type,
            "mime_type": part.mime_type.strip(),
        }
        if part.data is not None:
            if not isinstance(part.data, str) or not part.data:
                raise ValueError("DecisionMedia data must be non-empty base64")
            # Estimate decoded size from encoded length without decoding into memory.
            media_bytes = max(
                0,
                len(part.data) // 4 * 3
                - (2 if part.data.endswith("==") else int(part.data.endswith("="))),
            )
            inline_bytes += media_bytes
            if part.type == "document" and media_bytes > _MAX_INLINE_PDF_BYTES:
                raise ValueError("Gemini inline PDF exceeds 50 MB")
            if inline_bytes > _MAX_INLINE_MEDIA_BYTES:
                raise ValueError("Gemini inline media exceeds 100 MB per request")
            block["data"] = part.data
        else:
            if not isinstance(part.uri, str) or not part.uri:
                raise ValueError("DecisionMedia uri must be a non-empty HTTPS URI")
            try:
                uri = httpx.URL(part.uri)
            except httpx.InvalidURL:
                raise ValueError(
                    "DecisionMedia uri must be a valid HTTPS URI"
                ) from None
            if uri.scheme != "https" or not uri.host:
                raise ValueError("Gemini decision media requires an HTTPS URI")
            block["uri"] = part.uri
        if part.resolution is not None:
            if (
                part.type == "audio"
                or part.resolution not in _MEDIA_RESOLUTIONS
                or (part.resolution == "ultra_high" and part.type != "image")
            ):
                raise ValueError("Unsupported Gemini decision media resolution")
            block["resolution"] = part.resolution
        content.append(block)
    return content


@register_provider_adapter(
    "gemini_decision",
    "Gemini Decisions API provider",
    provider_type=ProviderType.DECISION,
)
class GeminiDecisionProvider(HttpDecisionProvider):
    """Decision provider backed by the Gemini Decisions API (``POST /decisions``).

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
            vendor_name="Gemini",
            auth_header="x-goog-api-key",
            transport=transport,
        )

    def _prepare_request(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None,
    ) -> tuple[bytes, dict[str, DecisionQuestionSpec]]:
        if not 1 <= len(questions) <= _MAX_QUESTIONS:
            raise ValueError("Gemini decision requests require 1 to 1000 questions")

        # Generated names keep caller identifiers independent of wire constraints.
        specs: dict[str, DecisionQuestionSpec] = {}
        payload_questions: dict[str, dict[str, object]] = {}
        for index, (head, raw_question) in enumerate(questions.items()):
            name = f"q{index}"
            question = validate_question_type(head, raw_question)
            if (
                not isinstance(question.instructions, str)
                or not question.instructions.strip()
            ):
                raise ValueError(
                    f"question {head} requires non-empty string instructions"
                )
            payload: dict[str, object] = {"instructions": question.instructions.strip()}
            if isinstance(question, DecisionChoiceQuestion):
                if (
                    not isinstance(question.criteria, Mapping)
                    or not 2 <= len(question.criteria) <= 255
                ):
                    raise ValueError(
                        f"question {head} requires 2 to 255 criteria entries"
                    )
                criteria: dict[str, str] = {}
                for option_id, description in question.criteria.items():
                    if (
                        not isinstance(option_id, str)
                        or not option_id.strip()
                        or not isinstance(description, str)
                    ):
                        raise ValueError(f"question {head} has invalid choice criteria")
                    criteria[option_id] = description
                payload.update(type="choice", criteria=criteria)
                specs[name] = DecisionQuestionSpec(
                    head=head,
                    kind="choice",
                    expected_keys=frozenset(criteria),
                )
            elif isinstance(question, DecisionScoreQuestion):
                levels, legend = validate_score_criteria(
                    head,
                    question.criteria,
                    max_levels=_MAX_SCORE_LEVELS,
                )
                payload.update(type="score", criteria=levels)
                specs[name] = DecisionQuestionSpec(
                    head=head,
                    kind="score",
                    legend=legend,
                )
            else:
                payload["type"] = "noul"
                specs[name] = DecisionQuestionSpec(head=head, kind="boolean")
            payload_questions[name] = payload

        body = encode_json_body(
            {
                "model": self.model,
                "input": _build_input(state),
                "questions": payload_questions,
            },
            error_message="Gemini decision request is not JSON serializable",
        )
        return body, specs

    def _handle_http_status_error(
        self,
        exc: httpx.HTTPStatusError,
    ) -> DecisionError | None:
        if exc.response.status_code != 400:
            return None
        try:
            error_body = exc.response.json()
        except ValueError:
            error_body = None
        error = error_body.get("error") if isinstance(error_body, Mapping) else None
        if not isinstance(error, Mapping):
            return None
        code = error.get("code")
        if code in _SAFETY_ERROR_CODES:
            # Server error messages can contain private input.
            logger.warning("[Gemini Decision] Input blocked by content filters")
            return DecisionError("Gemini decision input was blocked by content filters")
        if code == "invalid_request":
            logger.error("[Gemini Decision] HTTP 400 (invalid_request)")
            return DecisionError(
                "Gemini decision endpoint returned HTTP 400 (invalid_request)"
            )
        return None

    def _parse_response(
        self,
        body: object,
        specs: dict[str, DecisionQuestionSpec],
    ) -> Mapping[str, DecisionAnswer]:
        if not isinstance(body, Mapping):
            raise DecisionError("Gemini decision endpoint returned an invalid response")
        raw_answers = body.get("answers")
        if not isinstance(raw_answers, Mapping) or set(raw_answers) != set(specs):
            raise DecisionError(
                "Gemini decision endpoint returned missing or unknown answers"
            )

        answers: dict[str, DecisionAnswer] = {}
        for name, spec in specs.items():
            raw_answer = raw_answers[name]
            if not isinstance(raw_answer, Mapping):
                raise self._invalid_answer("decision")
            if spec.kind == "boolean":
                answers[spec.head] = self._require_boolean(
                    raw_answer.get("noul") if raw_answer.get("type") == "noul" else None
                )
            elif spec.kind == "choice":
                probabilities = (
                    validate_probability_map(
                        raw_answer.get("probabilities"),
                        spec.expected_keys,
                    )
                    if raw_answer.get("type") == "choice"
                    else None
                )
                answers[spec.head] = self._require_choice(
                    raw_answer.get("choice"),
                    raw_answer.get("confidence"),
                    probabilities,
                )
            elif spec.legend is not None:
                raw_legend = raw_answer.get("legend")
                probabilities = (
                    validate_probability_map(
                        raw_answer.get("probabilities"),
                        spec.legend.keys(),
                    )
                    if raw_answer.get("type") == "score"
                    and isinstance(raw_legend, Mapping)
                    and raw_legend == spec.legend
                    else None
                )
                answers[spec.head] = self._require_score(
                    raw_answer.get("score"),
                    raw_answer.get("confidence"),
                    spec.legend,
                    probabilities,
                )

        return answers
