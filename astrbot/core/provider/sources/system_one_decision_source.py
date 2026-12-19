from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Mapping
from typing import Any

import httpx

from astrbot import logger
from astrbot.core.utils.network_utils import log_connection_failure

from ..entities import (
    DecisionAnswer,
    DecisionBooleanAnswer,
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

_DEFAULT_TOTAL_TIMEOUT = 5.0
_DEFAULT_MAX_CONCURRENCY = 4
_RESPONSE_SUMMARY_CHARS = 500
# Allow half a six-decimal unit per probability and one ULP for the floating-point sum.
_PROBABILITY_ROUNDING_ERROR = 0.5e-6
_MAX_PROBABILITY_SUM_TOLERANCE = 0.1


def _parse_probability_sum_tolerance(value: Any) -> float | None:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or value <= 0
        or value > _MAX_PROBABILITY_SUM_TOLERANCE
        or not math.isfinite(value)
    ):
        raise ValueError(
            "probability_sum_tolerance must be a finite number greater than 0 "
            "and at most 0.1"
        )
    return float(value)


def _summarize_response(value: Any) -> str:
    summary = json.dumps(value, ensure_ascii=False, default=str)
    if len(summary) <= _RESPONSE_SUMMARY_CHARS:
        return summary
    return f"{summary[: _RESPONSE_SUMMARY_CHARS - 3]}..."


@register_provider_adapter(
    "system_one_decision",
    "System One / Jev decision provider",
    provider_type=ProviderType.DECISION,
)
class SystemOneDecisionProvider(DecisionProvider):
    """System One compatible provider for structured decisions."""

    def __init__(
        self,
        provider_config: dict,
        provider_settings: dict,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(provider_config, provider_settings)
        raw_base_url = str(provider_config.get("api_base") or "").strip()
        exact_endpoint = raw_base_url.endswith("/")
        base_url = raw_base_url.rstrip("/")
        if not base_url:
            raise ValueError("System One decision provider requires api_base")
        self.base_url = (
            base_url
            if exact_endpoint or base_url.endswith("/systemone")
            else f"{base_url}/systemone"
        )
        self.model = str(provider_config.get("model") or "jev-latest")
        self.api_key = provider_config.get("key", "")
        if not isinstance(self.api_key, str):
            raise ValueError("System One API key must be a string")
        headers = dict(self.request_headers)
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        self.proxy = str(provider_config.get("proxy") or "").strip() or None
        self.timeout = float(provider_config.get("timeout", 2))
        self.total_timeout = float(
            provider_config.get("total_timeout", _DEFAULT_TOTAL_TIMEOUT)
        )
        if self.total_timeout <= 0:
            raise ValueError("total_timeout must be greater than 0")
        self.max_concurrency = int(
            provider_config.get("max_concurrency", _DEFAULT_MAX_CONCURRENCY)
        )
        if self.max_concurrency <= 0:
            raise ValueError("max_concurrency must be greater than 0")
        self.probability_sum_tolerance = _parse_probability_sum_tolerance(
            provider_config.get("probability_sum_tolerance")
        )
        self.request_semaphore = asyncio.Semaphore(self.max_concurrency)
        self.client = httpx.AsyncClient(
            timeout=self.timeout,
            proxy=self.proxy,
            transport=transport,
            headers=headers,
        )
        self.set_model(self.model)

    def _probability_sum_error_bound(self, probability_count: int) -> float:
        default_bound = probability_count * _PROBABILITY_ROUNDING_ERROR + math.ulp(1.0)
        if self.probability_sum_tolerance is None:
            return default_bound
        return max(default_bound, self.probability_sum_tolerance + math.ulp(1.0))

    async def ask(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None = None,
        *,
        request_max_retries: int = 0,
    ) -> Mapping[str, DecisionAnswer]:
        """Answer multiple questions through one System One request.

        Args:
            questions: Question heads keyed by caller-defined identifiers.
            state: Context forwarded to the model as the request state.
            request_max_retries: Number of retries after the initial request.

        Returns:
            Validated answers keyed by the same identifiers as ``questions``.

        Raises:
            ValueError: A question is empty or its criteria are unusable.
            DecisionError: The request fails or the response violates the
                decision contract.
        """
        if not questions:
            raise ValueError("questions must not be empty")

        payload_questions: dict[str, dict[str, Any]] = {}
        for head, question in questions.items():
            instructions = question.instructions.strip()
            if not instructions:
                raise ValueError(f"question {head} must not be empty")
            if isinstance(question, DecisionChoiceQuestion):
                if len(question.criteria) < 2:
                    raise ValueError(
                        f"question {head} requires at least two criteria entries"
                    )
                payload_questions[head] = {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": dict(question.criteria),
                }
            elif isinstance(question, DecisionScoreQuestion):
                if (
                    not isinstance(question.criteria, list)
                    or not 2 <= len(question.criteria) <= 10
                    or not all(
                        isinstance(level, str) and level.strip()
                        for level in question.criteria
                    )
                ):
                    raise ValueError(
                        f"question {head} requires 2 to 10 non-empty criteria entries"
                    )
                payload_questions[head] = {
                    "type": "score",
                    "instructions": instructions,
                    "criteria": list(question.criteria),
                }
            else:
                payload_questions[head] = {
                    "type": "noul",
                    "instructions": instructions,
                }
                if question.criteria is not None:
                    if not isinstance(question.criteria, Mapping) or any(
                        key not in {"true", "false"} or not isinstance(description, str)
                        for key, description in question.criteria.items()
                    ):
                        raise ValueError(
                            f"question {head} criteria must map true or false to strings"
                        )
                    payload_questions[head]["criteria"] = dict(question.criteria)

        async def _post() -> Any:
            response = await self.client.post(
                self.base_url,
                json={
                    "model": self.model,
                    "state": {} if state is None else state,
                    "questions": payload_questions,
                },
            )
            response.raise_for_status()
            return response.json()

        async def _request() -> Any:
            async with self.request_semaphore:
                return await retry_provider_request(
                    "System One Decision",
                    _post,
                    max_attempts=request_max_retries + 1,
                )

        try:
            body = await asyncio.wait_for(_request(), timeout=self.total_timeout)
        except TimeoutError as exc:
            logger.warning(
                f"[System One Decision] Total request timed out after "
                f"{self.total_timeout:g}s"
            )
            raise DecisionError(
                f"System One total request timed out after {self.total_timeout:g}s"
            ) from exc
        except httpx.TimeoutException as exc:
            log_connection_failure("System One Decision", exc, self.proxy)
            raise DecisionError(
                f"System One attempt timed out after {self.timeout:g}s"
            ) from exc
        except httpx.HTTPStatusError as exc:
            logger.error(
                f"[System One Decision] HTTP {exc.response.status_code} from "
                f"{self.base_url}"
            )
            raise DecisionError(
                f"System One endpoint returned HTTP {exc.response.status_code}"
            ) from exc
        except httpx.RequestError as exc:
            log_connection_failure("System One Decision", exc, self.proxy)
            raise DecisionError(
                "System One request failed: unable to connect (check network or proxy)"
            ) from exc
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.error(
                f"[System One Decision] Invalid JSON or text encoding from "
                f"{self.base_url}: {exc}"
            )
            raise DecisionError(
                "System One endpoint returned invalid JSON or text encoding"
            ) from exc
        raw_answers = body.get("answers") if isinstance(body, Mapping) else None
        if not isinstance(raw_answers, Mapping):
            summary = _summarize_response(body)
            logger.warning(f"[System One Decision] Invalid response: {summary}")
            raise DecisionError(
                f"System One endpoint returned an invalid response: {summary}"
            )

        answers: dict[str, DecisionAnswer] = {}
        for head, question in questions.items():
            raw_answer = raw_answers.get(head)
            if not isinstance(raw_answer, Mapping):
                summary = _summarize_response(raw_answers)
                logger.warning(
                    f"[System One Decision] Missing answer for {head}: {summary}"
                )
                raise DecisionError(
                    f"System One endpoint returned no answer for {head}: {summary}"
                )

            if isinstance(question, DecisionScoreQuestion):
                score = raw_answer.get("score")
                probabilities = raw_answer.get("probabilities")
                confidence = raw_answer.get("confidence")
                legend = raw_answer.get("legend")
                expected_legend = {
                    str(index): level for index, level in enumerate(question.criteria)
                }
                valid_score = (
                    isinstance(score, (int, float))
                    and not isinstance(score, bool)
                    and math.isfinite(score)
                    and 0 <= score <= len(question.criteria) - 1
                )
                valid_probabilities = isinstance(probabilities, Mapping) and all(
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and math.isfinite(value)
                    and 0 <= value <= 1
                    for value in [confidence, *probabilities.values()]
                )
                if not (
                    valid_score
                    and valid_probabilities
                    and isinstance(legend, Mapping)
                    and dict(legend) == expected_legend
                    and set(probabilities) == set(expected_legend)
                    and abs(math.fsum(probabilities.values()) - 1.0)
                    <= self._probability_sum_error_bound(len(probabilities))
                ):
                    summary = _summarize_response(raw_answer)
                    logger.warning(
                        f"[System One Decision] Invalid score answer for {head}: {summary}"
                    )
                    raise DecisionError(
                        f"System One endpoint returned an invalid score answer "
                        f"for {head}: {summary}"
                    )
                answers[head] = DecisionScoreAnswer(
                    probabilities={
                        level: float(probability)
                        for level, probability in probabilities.items()
                    },
                    confidence=float(confidence),
                    score=float(score),
                    legend=dict(legend),
                )
                continue

            if isinstance(question, DecisionChoiceQuestion):
                choice = raw_answer.get("choice")
                probabilities = raw_answer.get("probabilities")
                confidence = raw_answer.get("confidence")
                valid_numbers = isinstance(confidence, (int, float)) and not isinstance(
                    confidence, bool
                )
                if isinstance(probabilities, Mapping) and valid_numbers:
                    numbers = [*probabilities.values(), confidence]
                    valid_numbers = all(
                        isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and math.isfinite(value)
                        and 0 <= value <= 1
                        for value in numbers
                    )
                if not (
                    isinstance(choice, str)
                    and isinstance(probabilities, Mapping)
                    and valid_numbers
                    and set(probabilities) == set(question.criteria)
                    and choice in question.criteria
                    and abs(math.fsum(probabilities.values()) - 1.0)
                    <= self._probability_sum_error_bound(len(probabilities))
                    and math.isclose(probabilities[choice], max(probabilities.values()))
                ):
                    summary = _summarize_response(raw_answer)
                    logger.warning(
                        f"[System One Decision] Invalid choice answer for "
                        f"{head}: {summary}"
                    )
                    raise DecisionError(
                        f"System One endpoint returned an invalid choice answer "
                        f"for {head}: {summary}"
                    )
                answers[head] = DecisionChoiceAnswer(
                    choice=choice,
                    probability=float(probabilities[choice]),
                    probabilities={
                        option_id: float(probability)
                        for option_id, probability in probabilities.items()
                    },
                    confidence=float(confidence),
                )
                continue

            probability = raw_answer.get("noul")
            if not (
                isinstance(probability, (int, float))
                and not isinstance(probability, bool)
                and math.isfinite(probability)
                and 0 <= probability <= 1
            ):
                summary = _summarize_response(raw_answer)
                logger.warning(
                    f"[System One Decision] Invalid boolean answer for "
                    f"{head}: {summary}"
                )
                raise DecisionError(
                    f"System One endpoint returned an invalid boolean answer "
                    f"for {head}: {summary}"
                )
            answers[head] = DecisionBooleanAnswer(probability=float(probability))

        return answers

    async def terminate(self) -> None:
        """Close the HTTP client."""
        await self.client.aclose()
