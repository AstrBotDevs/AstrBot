from __future__ import annotations

import asyncio
import base64
import json
import math
from collections.abc import Mapping
from typing import Any, TypeGuard

import httpx

from astrbot import logger

from ..entities import (
    DecisionAnswer,
    DecisionBooleanAnswer,
    DecisionBooleanQuestion,
    DecisionChoiceAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionQuestion,
    DecisionScoreAnswer,
    DecisionScoreQuestion,
    DecisionState,
    ProviderType,
)
from ..provider import DecisionProvider
from ..register import register_provider_adapter
from .request_retry import retry_provider_request

_DEFAULT_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_DEFAULT_MODEL = "gemini-decision-1"
_DEFAULT_TIMEOUT = 5.0
_DEFAULT_TOTAL_TIMEOUT = 10.0
_DEFAULT_MAX_CONCURRENCY = 4
_MAX_QUESTIONS = 1000
# Probabilities arrive as JSON floats (often from float32 softmax); allow
# rounding drift when checking that a distribution sums to one.
_PROBABILITY_SUM_TOLERANCE = 1e-3

_AUTH_MODES = {"auto", "x-goog-api-key", "google", "bearer"}
_MULTIMODAL_ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "text": frozenset({"type", "text", "annotations"}),
    "image": frozenset({"type", "data", "mime_type", "resolution", "uri"}),
    "audio": frozenset(
        {"type", "data", "mime_type", "uri", "channels", "sample_rate", "processing"}
    ),
    "document": frozenset(
        {"type", "data", "mime_type", "resolution", "uri", "processing"}
    ),
    "video": frozenset(
        {"type", "data", "mime_type", "resolution", "uri", "processing", "name"}
    ),
}
_NOUL_CRITERIA_KEY_MAP = {
    "true": "true_description",
    "false": "false_description",
    "true_description": "true_description",
    "false_description": "false_description",
}


def _is_finite_number(value: Any) -> TypeGuard[float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_unit_number(value: Any) -> TypeGuard[float]:
    return _is_finite_number(value) and 0 <= value <= 1


def _is_google_native_host(host: str | None) -> bool:
    normalized = (host or "").strip().lower().rstrip(".")
    return normalized == "generativelanguage.googleapis.com" or normalized.endswith(
        ".googleapis.com"
    )


def _coerce_positive_float(value: Any, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be finite and greater than 0")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        raise ValueError(f"{field_name} must be finite and greater than 0")
    return parsed


def _coerce_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be greater than 0")
    parsed = int(value)
    if parsed <= 0:
        raise ValueError(f"{field_name} must be greater than 0")
    return parsed


def _normalize_multimodal_part(item: Any) -> dict[str, Any] | None:
    """Recognize and normalize a Gemini Decisions multimodal content block.

    Returns None for arbitrary business dicts so user JSON payloads are not
    reinterpreted as multimodal content blocks.
    """
    if not isinstance(item, Mapping):
        return None
    part_type = item.get("type")
    if not isinstance(part_type, str) or part_type not in _MULTIMODAL_ALLOWED_KEYS:
        return None
    if not set(item).issubset(_MULTIMODAL_ALLOWED_KEYS[part_type]):
        return None

    if part_type == "text":
        if not isinstance(item.get("text"), str):
            return None
        return dict(item)

    data = item.get("data")
    uri = item.get("uri")
    has_data = isinstance(data, (str, bytes, bytearray)) and len(data) > 0
    has_uri = isinstance(uri, str) and bool(uri.strip())
    if not (has_data or has_uri):
        return None

    normalized = dict(item)
    if isinstance(data, (bytes, bytearray)):
        normalized["data"] = base64.b64encode(bytes(data)).decode("ascii")
    elif isinstance(data, str) and data.startswith("data:") and ";base64," in data:
        header, b64_payload = data.split(";base64,", 1)
        normalized["data"] = b64_payload
        inferred_mime = header[len("data:") :].strip()
        if inferred_mime and not normalized.get("mime_type"):
            normalized["mime_type"] = inferred_mime
    return normalized


def _format_decision_input(state: DecisionState | None) -> str | list[dict[str, Any]]:
    if state is None:
        return ""
    if isinstance(state, str):
        return state
    if isinstance(state, dict):
        part = _normalize_multimodal_part(state)
        if part is not None:
            return [part]
        return json.dumps(state, ensure_ascii=False, allow_nan=False)
    if isinstance(state, list):
        candidates = [_normalize_multimodal_part(item) for item in state]
        if any(part is not None for part in candidates):
            parts: list[dict[str, Any]] = []
            for item, part in zip(state, candidates, strict=True):
                if part is not None:
                    parts.append(part)
                elif isinstance(item, str):
                    parts.append({"type": "text", "text": item})
                else:
                    parts.append(
                        {
                            "type": "text",
                            "text": json.dumps(
                                item, ensure_ascii=False, allow_nan=False
                            ),
                        }
                    )
            return parts
        return json.dumps(state, ensure_ascii=False, allow_nan=False)
    raise ValueError("Gemini decision state must be a string, a dict, or a list")


def _format_noul_criteria(head: str, criteria: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(criteria, Mapping):
        raise ValueError(f"question {head} criteria must map true or false to strings")
    mapped: dict[str, str] = {}
    for key, description in criteria.items():
        if key not in _NOUL_CRITERIA_KEY_MAP or not isinstance(description, str):
            raise ValueError(
                f"question {head} criteria must map true or false to strings"
            )
        target_key = _NOUL_CRITERIA_KEY_MAP[key]
        if description.strip():
            mapped[target_key] = description
    return mapped


@register_provider_adapter(
    "gemini_decision",
    "Google Gemini Decisions API provider",
    provider_type=ProviderType.DECISION,
)
class GeminiDecisionProvider(DecisionProvider):
    """Decision provider backed by the Google Gemini Decisions API
    (``POST /v1beta/decisions``).

    The adapter is independent of chat providers: it never joins the main agent
    flow and only answers questions sent through ``DecisionService``.
    """

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        base_url = httpx.URL(
            str(provider_config.get("api_base") or "").strip() or _DEFAULT_API_BASE
        )
        if base_url.scheme not in {"http", "https"} or not base_url.host:
            raise ValueError("Gemini decision provider requires a valid api_base URL")
        endpoint_path, separator, query = base_url.raw_path.partition(b"?")
        endpoint_path = endpoint_path.rstrip(b"/")
        if not endpoint_path:
            endpoint_path = b"/v1beta/decisions"
        elif not endpoint_path.endswith(b"/decisions"):
            endpoint_path += b"/decisions"
        self.endpoint = str(
            base_url.copy_with(raw_path=endpoint_path + separator + query)
        )
        self.model = str(provider_config.get("model") or "").strip() or _DEFAULT_MODEL
        self.api_key = provider_config.get("key", "")
        if not isinstance(self.api_key, str):
            raise ValueError("Gemini decision API key must be a string")

        raw_auth_mode = str(provider_config.get("auth_mode") or "auto").strip().lower()
        if raw_auth_mode not in _AUTH_MODES:
            raise ValueError(
                "Gemini decision auth_mode must be one of: auto, x-goog-api-key, bearer"
            )
        self.auth_mode = (
            "x-goog-api-key" if raw_auth_mode == "google" else raw_auth_mode
        )
        use_bearer = self.auth_mode == "bearer" or (
            self.auth_mode == "auto" and not _is_google_native_host(base_url.host)
        )
        headers = httpx.Headers(self.request_headers)
        if self.api_key:
            if use_bearer:
                headers["Authorization"] = f"Bearer {self.api_key}"
            else:
                headers["x-goog-api-key"] = self.api_key

        self.proxy = str(provider_config.get("proxy") or "").strip() or None
        self.timeout = _coerce_positive_float(
            provider_config.get("timeout", _DEFAULT_TIMEOUT), "timeout"
        )
        self.total_timeout = _coerce_positive_float(
            provider_config.get("total_timeout", _DEFAULT_TOTAL_TIMEOUT),
            "total_timeout",
        )
        self.max_concurrency = _coerce_positive_int(
            provider_config.get("max_concurrency", _DEFAULT_MAX_CONCURRENCY),
            "max_concurrency",
        )
        self.request_semaphore = asyncio.Semaphore(self.max_concurrency)
        self.client = httpx.AsyncClient(
            timeout=self.timeout,
            proxy=self.proxy,
            transport=transport,
            headers=headers,
        )
        self.set_model(self.model)

    async def ask(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None = None,
        *,
        request_max_retries: int = 0,
    ) -> Mapping[str, DecisionAnswer]:
        """Answer multiple questions through one Gemini Decisions request.

        String state is forwarded directly as text ``input``. Dict or list state
        is serialized as JSON text unless it contains Gemini multimodal content
        blocks (``text``, ``image``, ``audio``, ``document``, ``video``), in
        which case ``input`` is sent as a multimodal content block list.

        Args:
            questions: Question heads keyed by caller-defined identifiers.
            state: Context evaluated by the model.
            request_max_retries: Number of retries after the initial request.

        Returns:
            Validated answers keyed by the same identifiers as ``questions``.

        Raises:
            ValueError: A question or the state cannot be expressed by the API.
            DecisionError: The request fails, the input is blocked, or the
                response violates the decision contract.
        """
        if not 1 <= len(questions) <= _MAX_QUESTIONS:
            raise ValueError(
                f"Gemini decision requests require 1 to {_MAX_QUESTIONS} questions"
            )

        payload_questions: dict[str, dict[str, Any]] = {}
        for head, question in questions.items():
            if not isinstance(head, str) or not head.strip():
                raise ValueError("question head must be a non-empty string")
            if not isinstance(
                question,
                (
                    DecisionBooleanQuestion,
                    DecisionChoiceQuestion,
                    DecisionScoreQuestion,
                ),
            ):
                raise ValueError(
                    f"question {head} has unsupported type {type(question).__name__}"
                )
            if not isinstance(question.instructions, str):
                raise ValueError(f"question {head} instructions must be a string")
            instructions = question.instructions.strip()
            if not instructions:
                raise ValueError(f"question {head} must not be empty")

            if isinstance(question, DecisionChoiceQuestion):
                if not isinstance(question.criteria, Mapping):
                    raise ValueError(f"question {head} criteria must be a mapping")
                if not 2 <= len(question.criteria) <= 255:
                    raise ValueError(
                        f"question {head} requires 2 to 255 criteria entries"
                    )
                normalized_criteria: dict[str, str] = {}
                for option_id, description in question.criteria.items():
                    if (
                        not isinstance(option_id, str)
                        or not option_id
                        or option_id != option_id.strip()
                        or any(ord(ch) < 32 for ch in option_id)
                    ):
                        raise ValueError(
                            f"question {head} choice option IDs must be non-empty "
                            "strings without control characters or surrounding whitespace"
                        )
                    normalized_criteria[option_id] = str(description)
                payload_questions[head] = {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": normalized_criteria,
                }
            elif isinstance(question, DecisionScoreQuestion):
                if (
                    not isinstance(question.criteria, list)
                    or not 2 <= len(question.criteria) <= 255
                    or not all(
                        isinstance(level, str) and level.strip()
                        for level in question.criteria
                    )
                ):
                    raise ValueError(
                        f"question {head} requires 2 to 255 non-empty criteria entries"
                    )
                payload_questions[head] = {
                    "type": "score",
                    "instructions": instructions,
                    "criteria": list(question.criteria),
                }
            else:
                payload_question: dict[str, Any] = {
                    "type": "noul",
                    "instructions": instructions,
                }
                if question.criteria is not None:
                    noul_criteria = _format_noul_criteria(head, question.criteria)
                    if noul_criteria:
                        payload_question["criteria"] = noul_criteria
                payload_questions[head] = payload_question

        try:
            request_input = _format_decision_input(state)
            request_body = json.dumps(
                {
                    "model": self.model,
                    "input": request_input,
                    "questions": payload_questions,
                },
                ensure_ascii=False,
                allow_nan=False,
            ).encode()
        except ValueError as exc:
            if "Gemini decision state" in str(exc):
                raise
            raise ValueError(
                f"Gemini decision state is not JSON serializable: {exc}"
            ) from exc
        except TypeError as exc:
            raise ValueError(
                f"Gemini decision state is not JSON serializable: {exc}"
            ) from exc

        async def _post() -> Any:
            response = await self.client.post(
                self.endpoint,
                content=request_body,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            return response.json()

        async def _request() -> Any:
            async with self.request_semaphore:
                return await retry_provider_request(
                    "Gemini Decision",
                    _post,
                    max_attempts=request_max_retries + 1,
                    log_error_details=False,
                )

        try:
            body = await asyncio.wait_for(_request(), timeout=self.total_timeout)
        except TimeoutError:
            logger.warning(
                f"[Gemini Decision] Total request timed out after "
                f"{self.total_timeout:g}s"
            )
            raise DecisionError(
                f"Gemini decision total request timed out after {self.total_timeout:g}s"
            ) from None
        except httpx.TimeoutException as exc:
            logger.warning(f"[Gemini Decision] Request failed ({type(exc).__name__})")
            raise DecisionError(
                f"Gemini decision attempt timed out after {self.timeout:g}s"
            ) from None
        except httpx.HTTPStatusError as exc:
            logger.error(f"[Gemini Decision] HTTP {exc.response.status_code}")
            raise DecisionError(
                f"Gemini decision endpoint returned HTTP {exc.response.status_code}"
            ) from None
        except httpx.RequestError as exc:
            logger.warning(f"[Gemini Decision] Request failed ({type(exc).__name__})")
            raise DecisionError(
                "Gemini decision request failed: unable to connect "
                "(check network or proxy)"
            ) from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.error("[Gemini Decision] Invalid JSON or text encoding")
            raise DecisionError(
                "Gemini decision endpoint returned invalid JSON or text encoding"
            ) from None

        if isinstance(body, Mapping):
            prompt_feedback = body.get("prompt_feedback")
            if isinstance(prompt_feedback, Mapping):
                block_reason = prompt_feedback.get("block_reason")
                if block_reason:
                    block_message = prompt_feedback.get("block_reason_message")
                    detail = (
                        f": {block_message}"
                        if isinstance(block_message, str) and block_message.strip()
                        else ""
                    )
                    logger.warning(
                        f"[Gemini Decision] Request blocked ({block_reason}){detail}"
                    )
                    raise DecisionError(
                        f"Gemini decision request blocked ({block_reason}){detail}"
                    )

        raw_answers = body.get("answers") if isinstance(body, Mapping) else None
        if not isinstance(raw_answers, Mapping):
            logger.warning("[Gemini Decision] Invalid response")
            raise DecisionError("Gemini decision endpoint returned an invalid response")

        def invalid_answer(kind: str, head: str) -> DecisionError:
            logger.warning(f"[Gemini Decision] Invalid {kind} answer for {head}")
            return DecisionError(
                f"Gemini decision endpoint returned an invalid {kind} answer for {head}"
            )

        answers: dict[str, DecisionAnswer] = {}
        for head, question in questions.items():
            raw_answer = raw_answers.get(head)
            if not isinstance(raw_answer, Mapping):
                logger.warning(f"[Gemini Decision] Missing answer for {head}")
                raise DecisionError(
                    f"Gemini decision endpoint returned no answer for {head}"
                )
            answer_type = raw_answer.get("type")

            if isinstance(question, DecisionScoreQuestion):
                score = raw_answer.get("score")
                confidence = raw_answer.get("confidence")
                probabilities = raw_answer.get("probabilities")
                legend = raw_answer.get("legend")
                expected_legend = {
                    str(index): level for index, level in enumerate(question.criteria)
                }
                valid_legend = legend is None or (
                    isinstance(legend, Mapping) and dict(legend) == expected_legend
                )
                valid_probabilities = isinstance(probabilities, Mapping) and all(
                    _is_unit_number(value) for value in probabilities.values()
                )
                if not (
                    answer_type in (None, "score")
                    and _is_finite_number(score)
                    and 0 <= score <= len(question.criteria) - 1
                    and _is_unit_number(confidence)
                    and valid_legend
                    and valid_probabilities
                    and set(probabilities) == set(expected_legend)
                    and math.isclose(
                        sum(probabilities.values()),
                        1.0,
                        rel_tol=_PROBABILITY_SUM_TOLERANCE,
                        abs_tol=_PROBABILITY_SUM_TOLERANCE,
                    )
                ):
                    raise invalid_answer("score", head)
                normalized_probs = {
                    level: float(probability)
                    for level, probability in probabilities.items()
                }
                weighted_score = sum(
                    int(level) * probability
                    for level, probability in normalized_probs.items()
                )
                if not math.isclose(
                    score,
                    weighted_score,
                    rel_tol=0.0,
                    abs_tol=_PROBABILITY_SUM_TOLERANCE * (len(question.criteria) - 1),
                ):
                    raise invalid_answer("score", head)
                answers[head] = DecisionScoreAnswer(
                    score=float(score),
                    legend=dict(expected_legend),
                    probabilities=normalized_probs,
                    confidence=float(confidence),
                )
                continue

            if isinstance(question, DecisionChoiceQuestion):
                choice = raw_answer.get("choice")
                confidence = raw_answer.get("confidence")
                probabilities = raw_answer.get("probabilities")
                option_ids = set(question.criteria)
                valid_probabilities = isinstance(probabilities, Mapping) and all(
                    _is_unit_number(value) for value in probabilities.values()
                )
                if not (
                    answer_type in (None, "choice")
                    and isinstance(choice, str)
                    and choice in option_ids
                    and _is_unit_number(confidence)
                    and valid_probabilities
                    and set(probabilities) == option_ids
                    and math.isclose(
                        sum(probabilities.values()),
                        1.0,
                        rel_tol=_PROBABILITY_SUM_TOLERANCE,
                        abs_tol=_PROBABILITY_SUM_TOLERANCE,
                    )
                    and math.isclose(
                        probabilities[choice],
                        max(probabilities.values()),
                        rel_tol=_PROBABILITY_SUM_TOLERANCE,
                        abs_tol=_PROBABILITY_SUM_TOLERANCE,
                    )
                ):
                    raise invalid_answer("choice", head)
                normalized_probs = {
                    option_id: float(probability)
                    for option_id, probability in probabilities.items()
                }
                answers[head] = DecisionChoiceAnswer(
                    choice=choice,
                    probability=normalized_probs[choice],
                    probabilities=normalized_probs,
                    confidence=float(confidence),
                )
                continue

            probability = raw_answer.get("noul")
            confidence = raw_answer.get("confidence")
            valid_confidence = confidence is None or _is_unit_number(confidence)
            if not (
                answer_type in (None, "noul")
                and _is_unit_number(probability)
                and valid_confidence
            ):
                raise invalid_answer("boolean", head)
            answers[head] = DecisionBooleanAnswer(probability=float(probability))

        return answers

    async def terminate(self) -> None:
        """Close the HTTP client."""
        await self.client.aclose()
