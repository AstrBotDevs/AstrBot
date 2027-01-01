from __future__ import annotations

import abc
import asyncio
import json
import math
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Literal, TypeGuard

import httpx

from astrbot import logger
from astrbot.core.utils.http_ssl import build_ssl_context_with_certifi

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
)
from ..provider import DecisionProvider
from .request_retry import retry_provider_request

DEFAULT_DECISION_TIMEOUT = 5.0
DEFAULT_DECISION_TOTAL_TIMEOUT = 10.0
DEFAULT_DECISION_MAX_CONCURRENCY = 4


@dataclass(frozen=True, slots=True)
class DecisionQuestionSpec:
    """Snapshotted question metadata used to validate a provider response."""

    head: str
    kind: Literal["boolean", "choice", "score"]
    expected_keys: frozenset[str] = frozenset()
    legend: Mapping[str, str] | None = None


def _parse_positive_number(
    value: object,
    *,
    field_name: str,
    integer: bool = False,
) -> int | float:
    kind = "an integer greater than 0" if integer else "finite and greater than 0"
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{field_name} must be {kind}")
    if integer and isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field_name} must be {kind}")
    try:
        parsed: int | float = int(value) if integer else float(value)
    except (ValueError, OverflowError):
        raise ValueError(f"{field_name} must be {kind}") from None
    if (isinstance(parsed, float) and not math.isfinite(parsed)) or parsed <= 0:
        raise ValueError(f"{field_name} must be {kind}")
    return parsed


def normalize_decision_endpoint(api_base: object, *, default_base: str) -> str:
    """Resolve a decision API base URL and append ``/decisions`` if absent.

    Args:
        api_base: Configured API base URL, or empty to use ``default_base``.
        default_base: Fallback API base URL.

    Returns:
        Normalized endpoint URL preserving query parameters.
    """
    try:
        base_url = httpx.URL(str(api_base or "").strip() or default_base)
    except httpx.InvalidURL:
        raise ValueError("decision api_base URL is invalid") from None
    endpoint_path, separator, query = base_url.raw_path.partition(b"?")
    endpoint_path = endpoint_path.rstrip(b"/")
    if not endpoint_path.endswith(b"/decisions"):
        endpoint_path += b"/decisions"
    return str(base_url.copy_with(raw_path=endpoint_path + separator + query))


def is_finite_number(value: object) -> TypeGuard[int | float]:
    """Return True for finite int/float values, excluding booleans."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and (isinstance(value, int) or math.isfinite(value))
    )


def is_unit_number(value: object) -> TypeGuard[int | float]:
    """Return True for finite numeric values within ``[0, 1]``."""
    return is_finite_number(value) and 0 <= value <= 1


def validate_question_type(head: str, question: object) -> DecisionQuestion:
    """Validate that a question object is one of the supported decision question types."""
    if isinstance(
        question,
        (DecisionBooleanQuestion, DecisionChoiceQuestion, DecisionScoreQuestion),
    ):
        return question
    raise ValueError(f"question {head} has unsupported type {type(question).__name__}")


def validate_choice_criteria(
    head: str,
    criteria: object,
) -> dict[str, str]:
    """Validate choice option IDs and descriptions and return a copied mapping."""
    if not isinstance(criteria, Mapping) or len(criteria) < 2:
        raise ValueError(f"question {head} requires at least two criteria entries")
    validated: dict[str, str] = {}
    for option_id, description in criteria.items():
        if (
            not isinstance(option_id, str)
            or not option_id.strip()
            or not isinstance(description, str)
        ):
            raise ValueError(f"question {head} has invalid choice criteria")
        validated[option_id] = description
    return validated


def validate_score_criteria(
    head: str,
    criteria: object,
) -> tuple[list[str], dict[str, str]]:
    """Validate ordered score level descriptions and return ``(levels, legend)``."""
    if (
        not isinstance(criteria, list)
        or len(criteria) < 2
        or not all(isinstance(level, str) and level.strip() for level in criteria)
    ):
        raise ValueError(
            f"question {head} requires at least two non-empty criteria entries"
        )
    levels = list(criteria)
    legend = {str(index): level for index, level in enumerate(levels)}
    return levels, legend


def encode_json_body(
    payload: Mapping[str, object],
    *,
    error_message: str,
) -> bytes:
    """Serialize a request payload as strict UTF-8 JSON bytes without NaN/Infinity."""
    try:
        return json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError):
        raise ValueError(error_message) from None


def validate_probability_map(
    raw_probabilities: object,
    expected_keys: AbstractSet[str],
) -> dict[str, float] | None:
    """Validate a probability mapping against exact expected keys and unit bounds."""
    if not isinstance(raw_probabilities, Mapping) or len(raw_probabilities) != len(
        expected_keys
    ):
        return None
    probabilities: dict[str, float] = {}
    for key, value in raw_probabilities.items():
        if (
            not isinstance(key, str)
            or key not in expected_keys
            or not is_unit_number(value)
        ):
            return None
        probabilities[key] = float(value)
    return probabilities


def build_boolean_answer(probability: object) -> DecisionBooleanAnswer | None:
    """Validate and construct a boolean answer from a probability value."""
    if not is_unit_number(probability):
        return None
    return DecisionBooleanAnswer(probability=float(probability))


def build_choice_answer(
    choice: object,
    confidence: object,
    probabilities: Mapping[str, float] | None,
) -> DecisionChoiceAnswer | None:
    """Validate and construct a choice answer."""
    if (
        not isinstance(choice, str)
        or not is_unit_number(confidence)
        or probabilities is None
        or choice not in probabilities
    ):
        return None
    return DecisionChoiceAnswer(
        choice=choice,
        probability=probabilities[choice],
        probabilities=probabilities,
        confidence=float(confidence),
    )


def build_score_answer(
    score: object,
    confidence: object,
    legend: Mapping[str, str],
    probabilities: Mapping[str, float] | None,
) -> DecisionScoreAnswer | None:
    """Validate and construct a score answer."""
    if (
        not is_finite_number(score)
        or not 0 <= score <= len(legend) - 1
        or not is_unit_number(confidence)
        or probabilities is None
    ):
        return None
    return DecisionScoreAnswer(
        score=float(score),
        legend=legend,
        probabilities=probabilities,
        confidence=float(confidence),
    )


class HttpDecisionProvider(DecisionProvider):
    """Shared HTTP transport, concurrency, retry, and error handling for decision APIs."""

    def __init__(
        self,
        provider_config: dict[str, Any],
        provider_settings: dict[str, Any],
        *,
        endpoint: str,
        vendor_name: str,
        auth_header: str,
        auth_scheme: str = "",
        default_model: str = "",
        default_timeout: float = DEFAULT_DECISION_TIMEOUT,
        default_total_timeout: float = DEFAULT_DECISION_TOTAL_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        try:
            httpx.URL(endpoint)
        except httpx.InvalidURL:
            raise ValueError(
                f"{vendor_name} decision api_base URL is invalid"
            ) from None
        self.endpoint = endpoint
        raw_model = provider_config.get("model")
        self.model = (
            str(raw_model if raw_model is not None else "").strip() or default_model
        )
        if not self.model:
            raise ValueError(f"{vendor_name} decision provider requires model")
        api_key = provider_config.get("key", "")
        if not isinstance(api_key, str):
            raise ValueError(f"{vendor_name} decision API key must be a string")
        self.api_key = api_key
        headers = httpx.Headers(self.request_headers)
        if self.api_key:
            headers[auth_header] = f"{auth_scheme}{self.api_key}"
        self.proxy = str(provider_config.get("proxy") or "").strip() or None
        self.timeout = float(
            _parse_positive_number(
                provider_config.get("timeout", default_timeout),
                field_name="timeout",
            )
        )
        self.total_timeout = float(
            _parse_positive_number(
                provider_config.get("total_timeout", default_total_timeout),
                field_name="total_timeout",
            )
        )
        self.max_concurrency = int(
            _parse_positive_number(
                provider_config.get(
                    "max_concurrency",
                    DEFAULT_DECISION_MAX_CONCURRENCY,
                ),
                field_name="max_concurrency",
                integer=True,
            )
        )
        self.request_semaphore = asyncio.Semaphore(self.max_concurrency)
        try:
            self.client = httpx.AsyncClient(
                timeout=self.timeout,
                proxy=self.proxy,
                transport=transport,
                headers=headers,
                verify=build_ssl_context_with_certifi(),
            )
        except (ValueError, httpx.InvalidURL):
            raise ValueError(f"{vendor_name} decision proxy URL is invalid") from None
        self._log_tag = f"{vendor_name} Decision"
        self._error_prefix = f"{vendor_name} decision"
        self.set_model(self.model)

    async def ask(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None = None,
        *,
        request_max_retries: int = 0,
    ) -> Mapping[str, DecisionAnswer]:
        """Validate, send, and verify one batch decision request.

        Args:
            questions: Question heads keyed by caller-defined identifiers.
            state: Context evaluated by the provider.
            request_max_retries: Number of retries after the initial request.

        Returns:
            Validated answers keyed by the original question identifiers.

        Raises:
            ValueError: A question or state cannot be expressed by this adapter.
            DecisionError: The request fails or the response violates the contract.
        """
        request_body, specs = self._prepare_request(questions, state)
        body = await self._post_json(
            request_body,
            request_max_retries=request_max_retries,
        )
        return self._parse_response(body, specs)

    @abc.abstractmethod
    def _prepare_request(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None,
    ) -> tuple[bytes, dict[str, DecisionQuestionSpec]]:
        """Encode the request body and snapshot question specs before awaiting I/O."""
        ...

    @abc.abstractmethod
    def _parse_response(
        self,
        body: object,
        specs: dict[str, DecisionQuestionSpec],
    ) -> Mapping[str, DecisionAnswer]:
        """Validate the decoded JSON payload against the snapshotted question specs."""
        ...

    def _handle_http_status_error(
        self,
        exc: httpx.HTTPStatusError,
    ) -> DecisionError | None:
        """Allow subclasses to map provider-specific HTTP errors without leaking details."""
        return None

    async def _post_json(
        self,
        request_body: bytes,
        *,
        request_max_retries: int,
    ) -> object:
        async def _post() -> object:
            response = await self.client.post(
                self.endpoint,
                content=request_body,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            return response.json()

        try:
            async with asyncio.timeout(self.total_timeout):
                async with self.request_semaphore:
                    return await retry_provider_request(
                        self._log_tag,
                        _post,
                        max_attempts=request_max_retries + 1,
                        log_error_details=False,
                    )
        except TimeoutError:
            logger.warning(
                f"[{self._log_tag}] Total request timed out after "
                f"{self.total_timeout:g}s"
            )
            raise DecisionError(
                f"{self._error_prefix} total request timed out after "
                f"{self.total_timeout:g}s"
            ) from None
        except httpx.TimeoutException as exc:
            logger.warning(f"[{self._log_tag}] Request failed ({type(exc).__name__})")
            raise DecisionError(
                f"{self._error_prefix} attempt timed out after {self.timeout:g}s"
            ) from None
        except httpx.HTTPStatusError as exc:
            handled = self._handle_http_status_error(exc)
            if handled is not None:
                raise handled from None
            logger.error(f"[{self._log_tag}] HTTP {exc.response.status_code}")
            raise DecisionError(
                f"{self._error_prefix} endpoint returned HTTP {exc.response.status_code}"
            ) from None
        except httpx.RequestError as exc:
            logger.warning(f"[{self._log_tag}] Request failed ({type(exc).__name__})")
            raise DecisionError(
                f"{self._error_prefix} request failed: unable to connect "
                "(check network or proxy)"
            ) from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.error(f"[{self._log_tag}] Invalid JSON or text encoding")
            raise DecisionError(
                f"{self._error_prefix} endpoint returned invalid JSON or text encoding"
            ) from None

    def _invalid_answer(self, kind: str) -> DecisionError:
        logger.warning(f"[{self._log_tag}] Invalid {kind} answer")
        return DecisionError(
            f"{self._error_prefix} endpoint returned an invalid {kind} answer"
        )

    def _require_boolean(self, probability: object) -> DecisionBooleanAnswer:
        answer = build_boolean_answer(probability)
        if answer is None:
            raise self._invalid_answer("boolean")
        return answer

    def _require_choice(
        self,
        choice: object,
        confidence: object,
        probabilities: Mapping[str, float] | None,
    ) -> DecisionChoiceAnswer:
        answer = build_choice_answer(choice, confidence, probabilities)
        if answer is None:
            raise self._invalid_answer("choice")
        return answer

    def _require_score(
        self,
        score: object,
        confidence: object,
        legend: Mapping[str, str],
        probabilities: Mapping[str, float] | None,
    ) -> DecisionScoreAnswer:
        answer = build_score_answer(score, confidence, legend, probabilities)
        if answer is None:
            raise self._invalid_answer("score")
        return answer

    async def terminate(self) -> None:
        """Close the HTTP client."""
        await self.client.aclose()
