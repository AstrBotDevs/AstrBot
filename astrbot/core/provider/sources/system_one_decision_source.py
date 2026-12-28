from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from ..entities import (
    DecisionAnswer,
    DecisionChoiceQuestion,
    DecisionError,
    DecisionInput,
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
    validate_probability_map,
    validate_question_type,
    validate_score_criteria,
)

_DEFAULT_MODEL = "jev-latest"
_DEFAULT_TIMEOUT = 2.0
_DEFAULT_TOTAL_TIMEOUT = 5.0
_MAX_SCORE_LEVELS = 10


@register_provider_adapter(
    "system_one_decision",
    "System One / Jev decision provider",
    provider_type=ProviderType.DECISION,
)
class SystemOneDecisionProvider(HttpDecisionProvider):
    """System One compatible provider for structured decisions."""

    def __init__(
        self,
        provider_config: dict[str, Any],
        provider_settings: dict[str, Any],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        raw_base_url = str(provider_config.get("api_base") or "").strip()
        exact_endpoint = raw_base_url.endswith("/")
        base_url = raw_base_url.rstrip("/")
        if not base_url:
            raise ValueError("System One decision provider requires api_base")
        endpoint = (
            base_url
            if exact_endpoint or base_url.endswith("/systemone")
            else f"{base_url}/systemone"
        )
        super().__init__(
            provider_config,
            provider_settings,
            endpoint=endpoint,
            vendor_name="System One",
            auth_header="Authorization",
            auth_scheme="Bearer ",
            default_model=_DEFAULT_MODEL,
            default_timeout=_DEFAULT_TIMEOUT,
            default_total_timeout=_DEFAULT_TOTAL_TIMEOUT,
            transport=transport,
        )

    def _prepare_request(
        self,
        questions: Mapping[str, DecisionQuestion],
        state: DecisionState | None,
    ) -> tuple[bytes, dict[str, DecisionQuestionSpec]]:
        if not questions:
            raise ValueError("questions must not be empty")
        if isinstance(state, DecisionInput):
            raise ValueError(
                "System One decision provider does not support DecisionInput"
            )

        payload_questions: dict[str, dict[str, object]] = {}
        specs: dict[str, DecisionQuestionSpec] = {}
        for head, raw_question in questions.items():
            question = validate_question_type(head, raw_question)
            if not isinstance(question.instructions, str):
                raise ValueError(f"question {head} instructions must be a string")
            instructions = question.instructions.strip()
            if not instructions:
                raise ValueError(f"question {head} must not be empty")

            if isinstance(question, DecisionChoiceQuestion):
                if (
                    not isinstance(question.criteria, Mapping)
                    or len(question.criteria) < 2
                ):
                    raise ValueError(
                        f"question {head} requires at least two criteria entries"
                    )
                criteria = dict(question.criteria)
                payload_questions[head] = {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": criteria,
                }
                specs[head] = DecisionQuestionSpec(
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
                payload_questions[head] = {
                    "type": "score",
                    "instructions": instructions,
                    "criteria": levels,
                }
                specs[head] = DecisionQuestionSpec(
                    head=head,
                    kind="score",
                    legend=legend,
                )
            else:
                question_payload: dict[str, object] = {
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
                    question_payload["criteria"] = dict(question.criteria)
                payload_questions[head] = question_payload
                specs[head] = DecisionQuestionSpec(head=head, kind="boolean")

        body = encode_json_body(
            {
                "model": self.model,
                "state": {} if state is None else state,
                "questions": payload_questions,
            },
            error_message="System One decision request is not JSON serializable",
        )
        return body, specs

    def _parse_response(
        self,
        body: object,
        specs: dict[str, DecisionQuestionSpec],
    ) -> Mapping[str, DecisionAnswer]:
        raw_answers = body.get("answers") if isinstance(body, Mapping) else None
        if not isinstance(raw_answers, Mapping):
            raise DecisionError(
                "System One decision endpoint returned an invalid response"
            )

        answers: dict[str, DecisionAnswer] = {}
        for head, spec in specs.items():
            raw_answer = raw_answers.get(head)
            if not isinstance(raw_answer, Mapping):
                raise DecisionError(
                    f"System One decision endpoint returned no answer for {head}"
                )
            if spec.kind == "score" and spec.legend is not None:
                raw_legend = raw_answer.get("legend")
                probabilities = (
                    validate_probability_map(
                        raw_answer.get("probabilities"),
                        spec.legend.keys(),
                    )
                    if isinstance(raw_legend, Mapping) and raw_legend == spec.legend
                    else None
                )
                answers[head] = self._require_score(
                    raw_answer.get("score"),
                    raw_answer.get("confidence"),
                    spec.legend,
                    probabilities,
                )
            elif spec.kind == "choice":
                probabilities = validate_probability_map(
                    raw_answer.get("probabilities"),
                    spec.expected_keys,
                )
                answers[head] = self._require_choice(
                    raw_answer.get("choice"),
                    raw_answer.get("confidence"),
                    probabilities,
                )
            else:
                answers[head] = self._require_boolean(raw_answer.get("noul"))

        return answers
