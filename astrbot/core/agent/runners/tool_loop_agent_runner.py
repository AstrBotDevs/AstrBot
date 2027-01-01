import asyncio
import copy
import inspect
import json
import re
import string
import time
import traceback
import typing as T
import uuid
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import override

from jsonschema import Draft202012Validator
from mcp.types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    TextContent,
    TextResourceContents,
)
from referencing import Registry
from referencing.jsonschema import DRAFT202012
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from astrbot import logger
from astrbot.core.agent.event_stream import AgentEventStream
from astrbot.core.agent.message import (
    ImageURLPart,
    TextPart,
    ThinkPart,
    dump_messages,
)
from astrbot.core.agent.tool import FunctionTool, ToolSchema, ToolSet
from astrbot.core.agent.tool_image_cache import CachedImage, tool_image_cache
from astrbot.core.agent_output_content import content_from_chain
from astrbot.core.exceptions import ConversationPersistenceError, EmptyModelOutputError
from astrbot.core.provider.entities import (
    LLMResponse,
    ProviderRequest,
    ToolCallsResult,
)
from astrbot.core.provider.modalities import (
    log_context_sanitize_stats,
    sanitize_contexts_by_modalities,
)
from astrbot.core.provider.provider import Provider
from astrbot.core.utils.async_generator import iterate_in_task
from astrbot.core.utils.event_id import new_event_id

from ..context.compressor import ContextCompressor
from ..context.config import ContextConfig
from ..context.manager import ContextManager
from ..context.token_counter import EstimateTokenCounter, TokenCounter
from ..events import (
    JsonObject,
    MessageCompleted,
    ReasoningDelta,
    RequestFinished,
    RequestStarted,
    RunnerEventPayload,
    RuntimeErrorInfo,
    RuntimeTokenUsage,
    TextDelta,
    ToolFinished,
    ToolProgress,
    ToolRejected,
    ToolStarted,
    TurnStatus,
)
from ..hooks import BaseAgentRunHooks
from ..message import (
    AssistantMessageSegment,
    ContentPart,
    Message,
    ToolCallMessageSegment,
    load_messages,
)
from ..output import OutputComponent, PlainOutput, ReasoningOutput
from ..response import AgentResponse, AgentStats
from ..run_context import ContextWrapper, TContext
from ..tool_executor import BaseFunctionToolExecutor
from .base import AgentState, BaseAgentRunner

if T.TYPE_CHECKING:
    from ..conversation_events import ConversationEventWriter


_PATTERN_SAMPLES = frozenset(string.printable)
_SIMPLE_OBJECT_KEYS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "title",
    "description",
    "$schema",
    "$defs",
    "definitions",
}


def _contains_legacy_dependencies(schema: object) -> bool:
    """Find a legacy ``dependencies`` keyword in nested schema objects."""
    schema_name_maps = frozenset(
        {
            "properties",
            "patternProperties",
            "$defs",
            "definitions",
            "dependentRequired",
            "dependentSchemas",
        }
    )
    active: set[int] = set()

    def visit(value: object) -> bool:
        if isinstance(value, dict):
            value_id = id(value)
            if value_id in active:
                return False
            active.add(value_id)
            try:
                if "dependencies" in value:
                    return True
                for key, child in value.items():
                    if key in schema_name_maps and isinstance(child, dict):
                        # These mappings use their keys as names. A property or
                        # definition named ``dependencies`` is not a keyword.
                        if any(visit(nested) for nested in child.values()):
                            return True
                    elif visit(child):
                        return True
            finally:
                active.remove(value_id)
            return False
        if isinstance(value, list):
            value_id = id(value)
            if value_id in active:
                return False
            active.add(value_id)
            try:
                return any(visit(item) for item in value)
            finally:
                active.remove(value_id)
        return False

    return visit(schema)


def _omittable_strings(params_schema: dict) -> list[str]:
    """Find string fields without an explicit use for the empty value."""
    type Usage = T.Literal["string", "non_string", "untyped", "keep"]
    type Result = tuple[Usage, frozenset[str]]
    keep: Result = ("keep", frozenset())
    non_string: Result = ("non_string", frozenset())
    references: dict[str, Result] = {}
    resolver = None

    def classify(branch: object) -> Result:
        nonlocal resolver

        if not isinstance(branch, dict) or branch.keys() & {"not", "if", "$dynamicRef"}:
            return keep
        if "type" in branch:
            types = branch["type"]
            if types != "string" and not (
                isinstance(types, list) and "string" in types
            ):
                return non_string

        if (
            "" in branch.get("enum", [])
            or branch.get("default") == ""
            or branch.get("const") == ""
            or branch.get("maxLength") == 0
        ):
            return keep

        # Zero-width searches can succeed on any input. A full match on a
        # single character proves a common optional pattern can consume text.
        # Preserve the empty value when no sample establishes this.
        samples = _PATTERN_SAMPLES
        if "pattern" in branch and branch["pattern"] != "":
            pattern = re.compile(branch["pattern"])
            if pattern.fullmatch(""):
                samples = frozenset(c for c in samples if pattern.fullmatch(c))

        # A reference and allOf constrain the same value as their siblings.
        constraints: set[Usage] = set()
        if "$ref" in branch:
            ref = branch["$ref"]
            if not isinstance(ref, str) or not ref.startswith(
                ("#/$defs/", "#/definitions/")
            ):
                return keep
            if resolver is None:
                resolver = Registry().resolver_with_root(
                    DRAFT202012.create_resource(params_schema)
                )
            if ref not in references:
                # Re-entering an unfinished lookup is a cycle. Completed lookups
                # can be reused across branches and properties in this call.
                references[ref] = keep
                references[ref] = classify(resolver.lookup(ref).contents)
            kind, accepted = references[ref]
            constraints.add(kind)
            samples &= accepted

        for keyword in ("allOf", "anyOf", "oneOf"):
            if keyword not in branch:
                continue
            results = [classify(item) for item in branch[keyword]]
            if keyword == "allOf":
                for kind, accepted in results:
                    constraints.add(kind)
                    samples &= accepted
            else:
                # Multiple matching branches can make "" the only value that
                # satisfies exactly one of them.
                if keyword == "oneOf" and sum(bool(chars) for _, chars in results) > 1:
                    validator = Draft202012Validator(params_schema, registry=Registry())
                    if validator.evolve(schema=branch).is_valid(""):
                        return keep
                # Alternatives can accept different non-empty strings.
                kinds = {kind for kind, _ in results}
                if len(kinds) > 1:
                    kinds.discard("non_string")
                constraints.update(kinds)
                samples &= frozenset().union(*(chars for _, chars in results))

        if "keep" in constraints:
            return keep
        if "non_string" in constraints:
            return non_string
        if not samples:
            return keep
        if "type" in branch or "string" in constraints:
            return "string", samples
        return "untyped", samples

    return [
        name
        for name, prop in params_schema["properties"].items()
        if classify(prop)[0] == "string"
    ]


def _omit_optional_empty_strings(
    args: dict, params_schema: dict, properties: dict
) -> None:
    """Omit placeholders from the execution copy only after all checks succeed."""
    if not properties or "" not in args.values():
        return
    try:
        # Draft 2020-12 ignores legacy dependencies, including nested ones.
        draft = Draft202012Validator.META_SCHEMA["$id"]
        if (
            params_schema.get("$schema", draft) != draft
            or _contains_legacy_dependencies(params_schema)
        ):
            return
        required = params_schema.get("required", [])
        if not isinstance(required, list) or not all(
            isinstance(name, str) for name in required
        ):
            return
        empty = {
            name: prop
            for name, prop in properties.items()
            if args.get(name) == "" and name not in required
        }
        if not empty:
            return

        simple = (
            params_schema.get("type", "object") == "object"
            and params_schema.keys() <= _SIMPLE_OBJECT_KEYS
        )
        # Plain string declarations need only the required check above.
        if simple and all(
            isinstance(prop, dict)
            and prop.get("type") == "string"
            and prop.keys() <= {"type", "description", "title"}
            for prop in empty.values()
        ):
            candidates = list(empty)
        else:
            # Plugins may edit a registered schema. Reuse ToolSchema's validation
            # cache for the fields under consideration and the object constraints.
            checked = ToolSchema(
                name=params_schema.get("title", ""),
                description=params_schema.get("description", ""),
                parameters={**params_schema, "properties": empty},
            )
            candidates = _omittable_strings(checked.parameters)
            if not candidates:
                return

        # Check the complete argument combinations without fetching remote refs.
        if not simple:
            validator = Draft202012Validator(params_schema, registry=Registry())
            # Multiple placeholders may each violate a pattern or minLength.
            remaining = args.copy()
            for name in candidates:
                del remaining[name]
            if not validator.is_valid(remaining):
                if len(candidates) == 1:
                    return
                # Each omission can change which conditions apply to the next one.
                remaining = args
                for name in candidates:
                    trial = remaining.copy()
                    del trial[name]
                    if validator.is_valid(trial):
                        remaining = trial
                candidates = [name for name in candidates if name not in remaining]
    except Exception:
        # A malformed schema or broken reference invalidates the entire attempt.
        return
    for name in candidates:
        del args[name]


@dataclass(slots=True)
class _HandleFunctionToolsResult:
    kind: T.Literal["tool_call_result_blocks", "image_parts"]
    tool_call_result_blocks: list[ToolCallMessageSegment] | None = None
    image_parts: list[ContentPart] | None = None

    @classmethod
    def from_tool_call_result_blocks(
        cls, blocks: list[ToolCallMessageSegment]
    ) -> "_HandleFunctionToolsResult":
        return cls(kind="tool_call_result_blocks", tool_call_result_blocks=blocks)

    @classmethod
    def from_image_parts(
        cls, image_parts: list[ContentPart]
    ) -> "_HandleFunctionToolsResult":
        return cls(kind="image_parts", image_parts=image_parts)


@dataclass(slots=True)
class FollowUpTicket:
    seq: int
    text: str
    temp_text: str | None = None
    """Temporary reminder text appended beside the follow-up; it stays visible
    for the current run but is excluded from restored long-term history."""
    consumed: bool = False
    resolved: asyncio.Event = field(default_factory=asyncio.Event)


class _ToolExecutionInterrupted(Exception):
    """Raised when a running tool call is interrupted by a stop request."""


class _ModelInterruptedBySteering(Exception):
    """Restart generation within the current step using queued steering input."""


ToolExecutorResultT = T.TypeVar("ToolExecutorResultT")
AwaitableResultT = T.TypeVar("AwaitableResultT")


class ToolLoopAgentRunner(BaseAgentRunner[TContext]):
    TOOL_RESULT_MAX_ESTIMATED_TOKENS = 27_500
    TOOL_RESULT_PREVIEW_MAX_ESTIMATED_TOKENS = 7000
    TOOL_RESULT_IMAGES_MAX_CONTEXT_BYTES = 2 * 1024 * 1024
    EMPTY_OUTPUT_RETRY_ATTEMPTS = 3
    EMPTY_OUTPUT_RETRY_WAIT_MIN_S = 1
    EMPTY_OUTPUT_RETRY_WAIT_MAX_S = 4
    MAX_CONSECUTIVE_TOOL_ARG_ERROR_ROUNDS = 2
    USER_INTERRUPTION_REQUEST = "Stop output."
    USER_INTERRUPTION_MESSAGE = "Output stopped."
    MAX_STEPS_REACHED_PROMPT = (
        "[SYSTEM NOTICE: Agent step budget exhausted] "
        "Remaining steps: 0. Stop using tools; summarize results and unfinished work. "
        "If unfinished, tell the user they can simply ask you to continue with a fresh "
        "step budget. Optionally, they can raise the tool-call round limit in "
        "AstrBot WebUI to allow longer runs."
    )
    SKILLS_LIKE_REQUERY_INSTRUCTION_TEMPLATE = (
        "You have decided to call tool(s): {tool_names}. Now call the tool(s) "
        "with required arguments using the tool schema, and follow the existing "
        "tool-use rules."
    )
    SKILLS_LIKE_REQUERY_REPAIR_INSTRUCTION = (
        "This is the second-stage tool execution step. "
        "You must do exactly one of the following: "
        "1. Call one of the selected tools using the provided tool schema. "
        "2. If calling a tool is no longer possible or appropriate, reply to the user "
        "with a brief explanation of why. "
        "Do not return an empty response. "
        "Do not ignore the selected tools without explanation."
    )
    REPEATED_TOOL_NOTICE_L1_THRESHOLD = 3
    REPEATED_TOOL_NOTICE_L2_THRESHOLD = 4
    REPEATED_TOOL_NOTICE_L3_THRESHOLD = 5
    MALFORMED_TOOL_NAME_PLACEHOLDER = "__malformed_tool_name__"
    REPEATED_TOOL_NOTICE_L1_TEMPLATE = (
        "\n\n[SYSTEM NOTICE] By the way, you have executed the same tool "
        "`{tool_name}` with the same arguments {streak} times consecutively. "
        "Double-check whether another tool, different arguments, or a summary would "
        "move the task forward better."
    )
    REPEATED_TOOL_NOTICE_L2_TEMPLATE = (
        "\n\n[SYSTEM NOTICE] Important: you have executed the same tool "
        "`{tool_name}` with the same arguments {streak} times consecutively. "
        "Unless this repetition is clearly necessary, stop repeating the same action "
        "and either switch tools, refine parameters, or summarize what is still "
        "missing."
    )
    REPEATED_TOOL_NOTICE_L3_TEMPLATE = (
        "\n\n[SYSTEM NOTICE] Important: you have executed the same tool "
        "`{tool_name}` with the same arguments {streak} times consecutively. "
        "Repetition is now very high. Continue only if each call is clearly producing "
        "new information. Otherwise, change strategy, adjust arguments, or explain "
        "the limitation to the user."
    )
    TOOL_RESULT_OVERFLOW_NOTICE_TEMPLATE = (
        "Truncated tool output preview shown above. "
        "The tool output was too large to include directly and was written to "
        "`{overflow_path}`. Use {read_tool_hint} to inspect it. "
        "Use a narrower window when reading large files."
    )

    async def _complete_with_assistant_response(self, llm_resp: LLMResponse) -> None:
        """Record a plain reply and continue if accepted steering is still pending.

        Args:
            llm_resp: Assistant response without tool calls.
        """
        self.final_llm_resp = llm_resp
        self.stats.end_time = time.time()

        try:
            await self.agent_hooks.on_llm_response(self.run_context, llm_resp)
        except Exception as e:
            logger.error(f"Error in on_llm_response hook: {e}", exc_info=True)

        parts = []
        if think_part := llm_resp.to_think_part():
            parts.append(think_part)
        history_text = (
            llm_resp.result_chain.get_plain_text(with_other_comps_mark=True)
            if llm_resp.result_chain
            else llm_resp.completion_text
        )
        if history_text:
            parts.append(TextPart(text=history_text))
        if len(parts) == 0:
            logger.warning("LLM returned empty assistant message with no tool calls.")
        await self._append_context_messages(
            [Message(role="assistant", content=parts)], record_response=True
        )

        if self._is_stop_requested():
            await self._finalize_aborted_step()
            return
        if self._pending_follow_ups and self.run_context.run_end_reason != "max_steps":
            # A plain reply is also a safe boundary for accepted user input.
            await self._append_pending_follow_ups()
            self.final_llm_resp = None
            return

        self._transition_state(AgentState.DONE)
        self._resolve_unconsumed_follow_ups()

    async def _finish_run(self) -> None:
        """Notify execution exit once, including failure and cancellation paths."""
        if self._done_hook_called:
            return
        await self._flush_pending_response()
        self._done_hook_called = True
        if self._aborted:
            self.run_context.run_end_reason = "cancelled"
        elif self.state == AgentState.ERROR:
            self.run_context.run_end_reason = "error"
            if self.final_llm_resp:
                self.run_context.run_error = self.final_llm_resp.completion_text
        elif self.run_context.run_end_reason is None:
            if self.done():
                self.run_context.run_end_reason = "completed"
            else:
                self.run_context.run_end_reason = "cancelled"
        if not self.done():
            self._transition_state(
                AgentState.ERROR
                if self.run_context.run_end_reason == "error"
                else AgentState.DONE
            )
        self.stats.end_time = time.time()
        self._resolve_unconsumed_follow_ups()
        try:
            await self.agent_hooks.on_agent_done(self.run_context, self.final_llm_resp)
        except Exception as e:
            logger.error(f"Error in on_agent_done hook: {e}", exc_info=True)

    @override
    async def reset(
        self,
        provider: Provider,
        request: ProviderRequest,
        run_context: ContextWrapper[TContext],
        tool_executor: BaseFunctionToolExecutor[TContext],
        agent_hooks: BaseAgentRunHooks[TContext],
        streaming: bool = False,
        # llm compressor
        llm_compress_instruction: str | None = None,
        llm_compress_keep_recent_ratio: float = 0.15,
        llm_compress_provider: Provider | None = None,
        # customize
        custom_token_counter: TokenCounter | None = None,
        custom_compressor: ContextCompressor | None = None,
        tool_schema_mode: str | None = "full",
        fallback_providers: list[Provider] | None = None,
        request_max_retries: int | None = None,
        tool_result_overflow_dir: str | None = None,
        read_tool: FunctionTool | None = None,
        max_context_tokens: int | None = None,
        conversation_event_sink: Callable[[AgentResponse], Awaitable[bool]]
        | None = None,
        fallback_context_limits: dict[str, int] | None = None,
        history_prefix_length: int | None = None,
        conversation_writer: "ConversationEventWriter | None" = None,
        *,
        tool_image_max_size: int | None = None,
        **kwargs: T.Any,
    ) -> None:
        self._events = AgentEventStream[RunnerEventPayload | AgentResponse]()
        self._message_id = str(uuid.uuid4())
        self.req = request
        self._conversation_writer = conversation_writer
        if conversation_writer is not None:
            conversation_event_sink = conversation_writer.consume
        self._conversation_event_sink = conversation_event_sink
        self._pending_assistant_event: AgentResponse | None = None
        self._context_initialized = False
        self.streaming = streaming
        self.llm_compress_instruction = llm_compress_instruction
        self.llm_compress_keep_recent_ratio = llm_compress_keep_recent_ratio
        self.llm_compress_provider = llm_compress_provider or provider
        self.custom_token_counter = custom_token_counter
        self.custom_compressor = custom_compressor
        self.request_max_retries = request_max_retries
        self.tool_result_overflow_dir = tool_result_overflow_dir
        self.tool_image_max_size = tool_image_max_size
        self.read_tool = read_tool
        self._tool_result_token_counter = EstimateTokenCounter()
        self.request_context_manager_config = ContextConfig(
            # <=0 disables token-based guarding.
            max_context_tokens=(
                max_context_tokens
                if max_context_tokens is not None
                else provider.provider_config.get("max_context_tokens", 0)
            ),
            llm_compress_instruction=self.llm_compress_instruction,
            llm_compress_keep_recent_ratio=self.llm_compress_keep_recent_ratio,
            llm_compress_provider=self.llm_compress_provider,
            custom_token_counter=self.custom_token_counter,
            custom_compressor=self.custom_compressor,
            request_event_emitter=conversation_event_sink,
        )
        self.request_context_manager = ContextManager(
            self.request_context_manager_config
        )

        self.provider = provider
        self._primary_provider = provider
        self.fallback_providers: list[Provider] = []
        self._fallback_context_limits: dict[str, int] = {
            str(provider_id): limit
            for provider_id, limit in (fallback_context_limits or {}).items()
            if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
        }
        seen_provider_ids: set[str] = {str(provider.provider_config.get("id", ""))}
        for fallback_provider in fallback_providers or []:
            fallback_id = str(fallback_provider.provider_config.get("id", ""))
            if fallback_provider is provider:
                continue
            if fallback_id and fallback_id in seen_provider_ids:
                continue
            self.fallback_providers.append(fallback_provider)
            raw_limit = fallback_provider.provider_config.get("max_context_tokens")
            if (
                isinstance(raw_limit, int)
                and not isinstance(raw_limit, bool)
                and raw_limit > 0
            ):
                self._fallback_context_limits[fallback_id] = raw_limit
            if fallback_id:
                seen_provider_ids.add(fallback_id)
        self.final_llm_resp = None
        self._state = AgentState.IDLE
        self.tool_executor = tool_executor
        self.agent_hooks = agent_hooks
        self.run_context = run_context
        self.run_context.run_end_reason = None
        self.run_context.run_error = None
        self.run_context.tools = request.func_tool
        self._done_hook_called = False
        self._aborted = False
        self._abort_signal = asyncio.Event()
        self._pending_follow_ups: list[FollowUpTicket] = []
        self._steering_signal = asyncio.Event()
        self._follow_up_seq = 0
        self._last_tool_name: str | None = None
        self._last_tool_args: dict[str, T.Any] | None = None
        self._same_tool_streak = 0
        self._consecutive_tool_arg_error_rounds = 0
        self._step_budget_max: int | None = None
        self._step_budget_used = 0
        self._step_budget_notified: set[int] = set()

        self.tool_schema_mode = tool_schema_mode
        self._light_tool_set: ToolSet | None = None
        self._tool_schema_param_set: ToolSet | None = None

        # append existing messages in the run context
        messages = load_messages(request.contexts or [])
        if request.system_prompt:
            messages.insert(
                0,
                Message(role="system", content=request.system_prompt),
            )
        # The previous report excludes messages appended by request hooks.
        self._usage_prefix_length: int | None = len(messages)
        if history_prefix_length is not None:
            prefix = history_prefix_length + int(bool(request.system_prompt))
            self._usage_prefix_length = prefix if 0 <= prefix <= len(messages) else None
        if (
            request.prompt is not None
            or request.image_urls
            or request.audio_urls
            or request.extra_user_content_parts
        ):
            m = await self._assemble_request_context_for_provider(request)
            messages.append(Message.model_validate(m))
        self.run_context.messages = messages

        self.stats = AgentStats()
        self.stats.start_time = time.time()

    def _read_tool_hint(self) -> str:
        if self.read_tool is not None:
            return f"`{self.read_tool.name}`"
        return "the available file-read tool"

    async def _assemble_request_context_for_provider(
        self,
        request: ProviderRequest,
    ) -> dict[str, T.Any]:
        modalities = self.provider.provider_config.get("modalities", None)
        if not modalities:  # Unconfigured (None or empty list) defaults to support all modalities for backward compatibility
            return await request.assemble_context()

        supports_image = "image" in modalities
        supports_audio = "audio" in modalities
        if supports_image and supports_audio:
            return await request.assemble_context()

        adjusted_request = replace(
            request,
            image_urls=request.image_urls if supports_image else [],
            audio_urls=request.audio_urls if supports_audio else [],
        )
        context = await adjusted_request.assemble_context()
        content = context.get("content")
        if isinstance(content, str):
            content_blocks: list[dict[str, T.Any]] = [{"type": "text", "text": content}]
        elif isinstance(content, list):
            content_blocks = content
        else:
            content_blocks = []

        if not supports_image:
            for _ in request.image_urls:
                content_blocks.append({"type": "text", "text": "[Image]"})
        if not supports_audio:
            for _ in request.audio_urls:
                content_blocks.append({"type": "text", "text": "[Audio]"})

        return {"role": "user", "content": content_blocks}

    async def _write_tool_result_overflow_file(
        self,
        *,
        tool_call_id: str,
        content: str,
    ) -> str:
        if self.tool_result_overflow_dir is None:
            raise ValueError("tool_result_overflow_dir is not configured")

        overflow_dir = Path(self.tool_result_overflow_dir).resolve(strict=False)
        safe_tool_call_id = (
            "".join(
                ch if ch.isalnum() or ch in {"-", "_", "."} else "_"
                for ch in tool_call_id
            ).strip("._")
            or "tool_call"
        )
        file_name = f"{safe_tool_call_id}_{uuid.uuid4().hex[:8]}.txt"
        overflow_path = overflow_dir / file_name

        def _run() -> str:
            overflow_dir.mkdir(parents=True, exist_ok=True)
            overflow_path.write_text(content, encoding="utf-8")
            return str(overflow_path)

        return await asyncio.to_thread(_run)

    async def _materialize_large_tool_result(
        self,
        *,
        tool_call_id: str,
        content: str,
    ) -> str:
        if self.tool_result_overflow_dir is None or self.read_tool is None:
            return content

        estimated_tokens = self._tool_result_token_counter.count_tokens(
            [Message(role="tool", content=content, tool_call_id=tool_call_id)]
        )
        if estimated_tokens <= self.TOOL_RESULT_MAX_ESTIMATED_TOKENS:
            return content

        preview = self._truncate_tool_result_preview(content, tool_call_id=tool_call_id)
        try:
            overflow_path = await self._write_tool_result_overflow_file(
                tool_call_id=tool_call_id,
                content=content,
            )
        except Exception as exc:
            logger.warning(
                "Failed to spill oversized tool result for %s: %s",
                tool_call_id,
                exc,
                exc_info=True,
            )
            error_notice = (
                "Tool output exceeded the inline result limit "
                f"({estimated_tokens} estimated tokens > "
                f"{self.TOOL_RESULT_MAX_ESTIMATED_TOKENS}) and could not be written "
                f"to `{self.tool_result_overflow_dir}`: {exc}"
            )
            if not preview:
                return error_notice
            return f"{preview}\n\n{error_notice}"

        notice = self.TOOL_RESULT_OVERFLOW_NOTICE_TEMPLATE.format(
            overflow_path=overflow_path,
            read_tool_hint=self._read_tool_hint(),
        )
        if not preview:
            return notice
        return f"{preview}\n\n{notice}"

    def _truncate_tool_result_preview(
        self,
        content: str,
        *,
        tool_call_id: str,
    ) -> str:
        preview = content
        while preview:
            estimated_tokens = self._tool_result_token_counter.count_tokens(
                [Message(role="tool", content=preview, tool_call_id=tool_call_id)]
            )
            if estimated_tokens <= self.TOOL_RESULT_PREVIEW_MAX_ESTIMATED_TOKENS:
                return preview
            next_len = len(preview) // 2
            if next_len <= 0:
                break
            preview = preview[:next_len]
        return preview

    async def _await_or_stop(
        self,
        awaitable: T.Awaitable[AwaitableResultT],
        *,
        interrupt_for_steering: bool = False,
    ) -> AwaitableResultT | None:
        """Await work until completion, stop, or an allowed steer.

        Args:
            awaitable: Operation to execute.
            interrupt_for_steering: Allow pending input to preempt model generation.

        Returns:
            The operation result, or None when user cancellation wins the race.

        Raises:
            _ModelInterruptedBySteering: If steering preempts the operation.
            asyncio.CancelledError: If the outer Agent task is cancelled.
            Exception: Any exception raised by the awaited operation.
        """
        operation_task = asyncio.ensure_future(awaitable)
        abort_task = asyncio.create_task(self._abort_signal.wait())
        waiters = {abort_task}
        if interrupt_for_steering:
            waiters.add(asyncio.create_task(self._steering_signal.wait()))
        try:
            await asyncio.wait(
                {operation_task, *waiters},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not self._is_stop_requested() and not (
                interrupt_for_steering and self._steering_signal.is_set()
            ):
                return operation_task.result()
            operation_task.cancel()
            await asyncio.gather(operation_task, return_exceptions=True)
            if self._is_stop_requested():
                return None
            raise _ModelInterruptedBySteering
        except asyncio.CancelledError:
            if not operation_task.done():
                operation_task.cancel()
            await asyncio.gather(operation_task, return_exceptions=True)
            raise
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def _recorded_responses(
        self,
        payload: dict[str, T.Any],
        *,
        contexts: list[Message] | list[dict[str, T.Any]],
        streaming: bool,
    ) -> T.AsyncGenerator[LLMResponse, None]:
        """Pair one provider invocation, including re-query and fallback attempts.

        Args:
            payload: Native provider arguments, never placed in public events.
            contexts: Working messages before provider modality conversion.
            streaming: Whether this call produces chunks.

        Yields:
            Provider replies for normal model processing and hooks.
        """
        request_id = new_event_id()
        await self._flush_pending_response()
        writer = self._conversation_writer
        if (
            writer is not None
            and not self._is_stop_requested()
            and not self._steering_signal.is_set()
        ):
            await writer.record_prompt(self.req.system_sections, request_id)
            if writer.prompt.sections and contexts is self.run_context.messages:
                projected = writer.prompt.project(self.run_context.messages)
                limit = self.request_context_manager_config.max_context_tokens
                if self.provider is not self._primary_provider:
                    limit = self._fallback_context_limits.get(
                        str(self.provider.provider_config.get("id", "")), 0
                    )
                # Extra notices must not push an otherwise valid request over
                # the route's context window. Fall back to the current full text.
                if (
                    projected is contexts
                    or not limit
                    or self.request_context_manager.token_counter.count_tokens(
                        projected
                    )
                    <= limit
                ):
                    contexts = projected
        payload["contexts"] = self._sanitize_contexts_for_provider(contexts)
        if self._events.active:
            if completed := self._finish_message():
                await self._events.emit(completed)
        self._message_id = str(uuid.uuid4())
        self._message_parts.clear()
        self._message_indices.clear()
        self._message_content = None
        self._message_closed = False
        self._message_status = TurnStatus.COMPLETED
        started = time.monotonic()
        status = TurnStatus.FAILED
        final = None
        partial_usage = None
        error = None
        settled = False

        async def settle() -> None:
            nonlocal settled
            if settled:
                return
            settled = True
            self._message_status = status
            usage = (
                final.usage
                if final is not None and final.usage is not None
                else partial_usage
            )
            reported_error = error
            if final is not None and final.role == "err":
                reported_error = RuntimeErrorInfo(
                    code="provider_error", message=final.completion_text
                )
            if self._conversation_event_sink is not None:
                parts = []
                if final is not None:
                    self._sanitize_malformed_tool_calls(final)
                    if think_part := final.to_think_part():
                        parts.append(think_part)
                    if final.completion_text:
                        parts.append(TextPart(text=final.completion_text))
                else:
                    parts = [
                        ThinkPart(think=part.text or "")
                        if isinstance(part, ReasoningOutput)
                        else TextPart(text=part.text or "")
                        for part in self._message_parts
                    ]
                message = AssistantMessageSegment(
                    content=parts or None,
                    tool_calls=final.to_openai_tool_calls_model() if final else [],
                )
                data = {
                    "message": message.model_dump(),
                    "status": status.value,
                    "provider_id": self.provider.provider_config.get("id", ""),
                    "model": payload.get("model") or self.provider.get_model(),
                }
                if usage is not None:
                    data["usage"] = {
                        "input_tokens": usage.input,
                        "cached_input_tokens": usage.input_cached,
                        "output_tokens": usage.output,
                    }
                if reported_error is not None:
                    data["error"] = {
                        "code": reported_error.code,
                        "message": reported_error.message,
                    }
                self._pending_assistant_event = AgentResponse(
                    "message.appended", data, request_id
                )
                if status != TurnStatus.COMPLETED:
                    await self._flush_pending_response()
            if self._events.active:
                await self._events.emit(
                    RequestFinished(
                        request_id=request_id,
                        status=status,
                        usage=RuntimeTokenUsage(
                            input_tokens=usage.input,
                            output_tokens=usage.output,
                            cached_input_tokens=usage.input_cached,
                        )
                        if usage is not None
                        else None,
                        error=reported_error,
                        duration_ms=(time.monotonic() - started) * 1000,
                    )
                )

        try:
            # Request the provider in streaming mode even when the caller asked
            # for a single non-streaming response. Long-thinking models can stay
            # silent for well over a minute before the first byte; a
            # non-streaming request sends nothing until the whole reply is
            # ready, so gateways and proxies (e.g. Cloudflare's 60s
            # first-response limit) cut it off. Streaming upstream keeps bytes
            # flowing while the output layer stays exactly the same: chunks are
            # only yielded when the caller wants incremental output, otherwise
            # the stream is drained and only the final response is yielded.
            # Providers that do not implement text_chat_stream (the base class
            # raises NotImplementedError) keep using the non-streaming API.
            supports_streaming_fn = getattr(
                self.provider, "supports_streaming_request", None
            )
            if callable(supports_streaming_fn):
                supports_streaming = supports_streaming_fn() is True
            else:
                supports_streaming = Provider.supports_streaming_request(self.provider)
            if self._events.active:
                await self._events.emit(
                    RequestStarted(
                        request_id=request_id,
                        provider_id=self.provider.provider_config.get("id"),
                        model=payload.get("model") or self.provider.get_model(),
                        streaming=supports_streaming,
                    )
                )
            if self._is_stop_requested():
                status = TurnStatus.CANCELLED
                return
            if self._steering_signal.is_set():
                raise _ModelInterruptedBySteering
            if supports_streaming:
                received_any = False
                try:
                    raw_stream = self.provider.text_chat_stream(**payload)
                except NotImplementedError:
                    supports_streaming = False
                else:
                    stream = iterate_in_task(raw_stream)
                    try:
                        while True:
                            try:
                                response = await self._await_or_stop(
                                    anext(stream), interrupt_for_steering=True
                                )
                            except StopAsyncIteration:
                                break
                            except NotImplementedError:
                                if received_any:
                                    raise
                                # Provider delegates text_chat_stream to the base stub.
                                supports_streaming = False
                                break
                            if response is None:
                                status = TurnStatus.CANCELLED
                                break
                            received_any = True
                            if response.usage is not None:
                                partial_usage = response.usage
                            if not response.is_chunk:
                                final = response
                                status = (
                                    TurnStatus.FAILED
                                    if response.role == "err"
                                    else TurnStatus.COMPLETED
                                )
                                await settle()
                            if streaming or not response.is_chunk:
                                yield response
                    finally:
                        await self._close_executor(stream)
            if not supports_streaming:
                response = await self._await_or_stop(
                    self.provider.text_chat(**payload), interrupt_for_steering=True
                )
                if response is not None:
                    final = response
                    status = (
                        TurnStatus.FAILED
                        if response.role == "err"
                        else TurnStatus.COMPLETED
                    )
                    await settle()
                    yield response
                else:
                    status = TurnStatus.CANCELLED
        except (asyncio.CancelledError, GeneratorExit, _ModelInterruptedBySteering):
            if not settled:
                status = TurnStatus.CANCELLED
            raise
        except Exception as exc:
            error = RuntimeErrorInfo(code=type(exc).__name__, message=str(exc))
            raise
        finally:
            await settle()

    async def _iter_llm_responses(
        self, *, include_model: bool = True
    ) -> T.AsyncGenerator[LLMResponse, None]:
        """Yields chunks *and* a final LLMResponse."""
        payload = {
            "func_tool": self._func_tool_for_provider(),
            "session_id": self.req.session_id,
            "conversation_id": (
                self.req.conversation.cid if self.req.conversation else None
            ),
            "extra_user_content_parts": self.req.extra_user_content_parts,  # list[ContentPart]
            "abort_signal": self._abort_signal,
            "request_max_retries": self.request_max_retries,
        }
        if include_model:
            # For primary provider we keep explicit model selection if provided.
            payload["model"] = self.req.model
        async with aclosing(
            self._recorded_responses(
                payload, contexts=self.run_context.messages, streaming=self.streaming
            )
        ) as responses:
            async for response in responses:
                yield response

    async def _iter_llm_responses_with_fallback(
        self,
        *,
        trusted_token_usage: int = 0,
    ) -> T.AsyncGenerator[LLMResponse, None]:
        """Wrap _iter_llm_responses with provider fallback handling."""
        if not self.run_context.messages:
            logger.warning(
                "Skipping LLM request because no messages remain after agent/request "
                "hooks and context processing."
            )
            yield LLMResponse(
                role="err",
                completion_text="No messages remain for the LLM request.",
            )
            return

        initial_provider = self.provider
        candidates = list(
            {id(p): p for p in (initial_provider, *self.fallback_providers)}.values()
        )
        total_candidates = len(candidates)
        primary_failure: tuple[str, LLMResponse | Exception] | None = None
        skipped_for_context: list[tuple[str, int, int]] = []
        context_tokens: int | None = None
        succeeded = False

        async def wait_before_retry(delay: float) -> None:
            await self._await_or_stop(asyncio.sleep(delay), interrupt_for_steering=True)

        try:
            for idx, candidate in enumerate(candidates):
                if self._is_stop_requested():
                    return
                is_primary = candidate is self._primary_provider
                candidate_id = str(candidate.provider_config.get("id", "<unknown>"))
                effective_model = (
                    (self.req.model or candidate.get_model())
                    if is_primary
                    else candidate.get_model()
                )
                candidate_label = (
                    f"{candidate_id} ({effective_model})"
                    if effective_model
                    else candidate_id
                )
                if not is_primary:
                    candidate_limit = self._fallback_context_limits.get(
                        str(candidate.provider_config.get("id", "")), 0
                    )
                    if candidate_limit > 0:
                        if context_tokens is None:
                            fresh_tokens = (
                                self.request_context_manager.token_counter.count_tokens(
                                    self.run_context.messages
                                )
                            )
                            context_tokens = max(fresh_tokens, trusted_token_usage)
                        if context_tokens > candidate_limit:
                            skipped_for_context.append(
                                (candidate_label, context_tokens, candidate_limit)
                            )
                            logger.warning(
                                "Skipping fallback chat provider %s: context (~%d tokens) exceeds its window (%d).",
                                candidate_label,
                                context_tokens,
                                candidate_limit,
                            )
                            continue
                if idx > 0:
                    logger.warning(
                        "Switched from %s to fallback chat provider: %s",
                        self.provider.provider_config.get("id", "<unknown>"),
                        candidate_id,
                    )
                self.provider = candidate
                stream_emitted = False
                try:
                    retrying = AsyncRetrying(
                        sleep=wait_before_retry,
                        retry=retry_if_exception(
                            lambda exc: (
                                isinstance(exc, EmptyModelOutputError)
                                and not stream_emitted
                            )
                        ),
                        stop=stop_after_attempt(self.EMPTY_OUTPUT_RETRY_ATTEMPTS),
                        wait=wait_exponential(
                            multiplier=1,
                            min=self.EMPTY_OUTPUT_RETRY_WAIT_MIN_S,
                            max=self.EMPTY_OUTPUT_RETRY_WAIT_MAX_S,
                        ),
                        reraise=True,
                    )

                    async for attempt in retrying:
                        if self._is_stop_requested():
                            return
                        has_stream_output = False
                        with attempt:
                            try:
                                async with aclosing(
                                    self._iter_llm_responses(include_model=is_primary)
                                ) as responses:
                                    async for resp in responses:
                                        if resp.is_chunk:
                                            if (
                                                resp.completion_text
                                                or resp.reasoning_content
                                                or (
                                                    resp.result_chain
                                                    and resp.result_chain.chain
                                                )
                                            ):
                                                has_stream_output = True
                                                stream_emitted = True
                                            yield resp
                                            continue

                                        if resp.role == "err" and not has_stream_output:
                                            if primary_failure is None:
                                                primary_failure = (
                                                    candidate_label,
                                                    resp,
                                                )
                                            logger.warning(
                                                "Chat Model %s returned an error response.",
                                                candidate_label,
                                            )
                                            break

                                        self._sanitize_malformed_tool_calls(resp)
                                        succeeded = resp.role != "err"
                                        yield resp
                                        return

                                if has_stream_output:
                                    succeeded = not self._is_stop_requested()
                                    return
                            except EmptyModelOutputError:
                                if has_stream_output:
                                    logger.warning(
                                        "Chat Model %s returned empty output after streaming started; skipping empty-output retry.",
                                        candidate_label,
                                    )
                                else:
                                    logger.warning(
                                        "Chat Model %s returned empty output on attempt %s/%s.",
                                        candidate_label,
                                        attempt.retry_state.attempt_number,
                                        self.EMPTY_OUTPUT_RETRY_ATTEMPTS,
                                    )
                                raise
                        if self._is_stop_requested():
                            return
                except (_ModelInterruptedBySteering, ConversationPersistenceError):
                    raise
                except Exception as exc:  # noqa: BLE001
                    if primary_failure is None:
                        primary_failure = (candidate_label, exc)
                    logger.warning(
                        "Chat Model %s request error: %s",
                        candidate_label,
                        exc,
                        exc_info=True,
                    )
                    if stream_emitted:
                        break
                    continue

            skip_note = (
                f" ({len(skipped_for_context)} fallback(s) skipped due to context limit)"
                if skipped_for_context
                else ""
            )
            if primary_failure is not None:
                failed_label, failure = primary_failure
                if isinstance(failure, LLMResponse):
                    if not skip_note and total_candidates == 1:
                        yield failure
                    else:
                        yield LLMResponse(
                            role="err",
                            completion_text=(
                                f"[{failed_label}] {failure.completion_text}{skip_note}"
                            ),
                        )
                    return
                yield LLMResponse(
                    role="err",
                    completion_text=(
                        "All chat models failed: "
                        f"[{failed_label}] {type(failure).__name__}: {failure}{skip_note}"
                    ),
                )
                return
            if skipped_for_context:
                first_label, tokens, limit = skipped_for_context[0]
                yield LLMResponse(
                    role="err",
                    completion_text=(
                        f"All chat models failed: [{first_label}] context "
                        f"(~{tokens} tokens) exceeds its window ({limit})"
                    ),
                )
                return
            yield LLMResponse(
                role="err",
                completion_text="All available chat models are unavailable.",
            )
        finally:
            if not succeeded:
                self.provider = initial_provider

    def _sanitize_contexts_for_provider(
        self,
        contexts: list[Message] | list[dict[str, T.Any]],
    ) -> list[Message] | list[dict[str, T.Any]]:
        modalities = self.provider.provider_config.get("modalities", None)
        if (
            not modalities
        ):  # Unconfigured (None or empty list) defaults to support all modalities
            return contexts
        sanitized_contexts, stats = sanitize_contexts_by_modalities(
            contexts,
            self.provider.provider_config.get("modalities", None),
        )
        log_context_sanitize_stats(stats)
        return sanitized_contexts

    def _func_tool_for_provider(self) -> ToolSet | None:
        tool_set = self.req.func_tool
        if not tool_set:
            return None
        modalities = self.provider.provider_config.get("modalities", None)
        if isinstance(modalities, list) and modalities and "tool_use" not in modalities:
            logger.debug(
                "Provider %s does not support tool_use, clearing tools for request.",
                self.provider,
            )
            return None
        if self.tool_schema_mode == "skills_like":
            if self._light_tool_set is None:
                self._light_tool_set = tool_set.get_light_tool_set()
            return self._light_tool_set or None
        return tool_set

    def _simple_print_message_role(self, tag: str, messages: list):
        roles = [m.role for m in messages]
        n = len(roles)
        if n > 10:
            summary = ",".join(roles[:4]) + ",...," + ",".join(roles[-4:])
        else:
            summary = ",".join(roles)
        logger.debug(f"{tag} messages -> [{n}] {summary}")

    def follow_up(
        self,
        *,
        message_text: str,
        temp_text: str | None = None,
    ) -> FollowUpTicket | None:
        """Queue user input and interrupt any in-progress model generation.

        Args:
            message_text: Additional user input to append without modification.
            temp_text: Optional temporary reminder stored beside the input.

        Returns:
            A consumption ticket, or None if the input cannot be accepted.
        """
        if self.done() or self._is_stop_requested():
            return None
        text = message_text or ""
        if not text.strip():
            return None
        ticket = FollowUpTicket(seq=self._follow_up_seq, text=text, temp_text=temp_text)
        self._follow_up_seq += 1
        self._pending_follow_ups.append(ticket)
        self._steering_signal.set()
        return ticket

    async def _append_pending_follow_ups(self) -> None:
        """Persist queued steering inputs as one user message in the current turn."""
        if not self._pending_follow_ups:
            return
        follow_ups = list(self._pending_follow_ups)
        content: list[TextPart] = []
        for index, ticket in enumerate(follow_ups):
            content.append(TextPart(text=("\n" if index else "") + ticket.text))
            if ticket.temp_text:
                content.append(TextPart(text=ticket.temp_text).mark_as_temp())
        content.append(
            TextPart(
                text=(
                    "\n<system_reminder>\n"
                    "This is a steer for the current turn. If it changes your plan, "
                    "first explain the adjustment in 1–2 sentences of user-visible text, "
                    "then continue.\n"
                    "</system_reminder>"
                )
            ).mark_as_temp()
        )
        message = Message(role="user", content=content)
        message._turn_continuation = True
        await self._append_context_messages([message])
        # Keep inputs accepted while persistence was in flight.
        del self._pending_follow_ups[: len(follow_ups)]
        if not self._pending_follow_ups:
            self._steering_signal.clear()
        for ticket in follow_ups:
            ticket.consumed = True
            ticket.resolved.set()

    def _resolve_unconsumed_follow_ups(self) -> None:
        if not self._pending_follow_ups:
            return
        follow_ups = self._pending_follow_ups
        self._pending_follow_ups = []
        self._steering_signal.clear()
        for ticket in follow_ups:
            ticket.resolved.set()

    def _track_tool_call_streak(
        self,
        tool_name: str,
        tool_args: dict[str, T.Any],
    ) -> int:
        """Track consecutive tool calls with the same name and arguments.

        Args:
            tool_name: Name of the called tool.
            tool_args: Arguments passed to the tool.

        Returns:
            Number of consecutive calls with the same name and arguments.
        """
        if tool_name == self._last_tool_name and tool_args == self._last_tool_args:
            self._same_tool_streak += 1
        else:
            self._last_tool_name = tool_name
            self._last_tool_args = copy.deepcopy(tool_args)
            self._same_tool_streak = 1
        return self._same_tool_streak

    def _build_repeated_tool_call_guidance(self, tool_name: str, streak: int) -> str:
        if streak < self.REPEATED_TOOL_NOTICE_L1_THRESHOLD:
            return ""

        if streak >= self.REPEATED_TOOL_NOTICE_L3_THRESHOLD:
            return self.REPEATED_TOOL_NOTICE_L3_TEMPLATE.format(
                tool_name=tool_name,
                streak=streak,
            )

        if streak >= self.REPEATED_TOOL_NOTICE_L2_THRESHOLD:
            return self.REPEATED_TOOL_NOTICE_L2_TEMPLATE.format(
                tool_name=tool_name,
                streak=streak,
            )

        return self.REPEATED_TOOL_NOTICE_L1_TEMPLATE.format(
            tool_name=tool_name,
            streak=streak,
        )

    def _sanitize_malformed_tool_calls(
        self,
        llm_resp: LLMResponse,
    ) -> None:
        """Normalize malformed tool call names.

        Args:
            llm_resp: The LLM response whose tool call lists should be sanitized.
        """
        llm_resp.tools_call_name = [
            self.MALFORMED_TOOL_NAME_PLACEHOLDER
            if tool_name is None or tool_name.strip() == ""
            else tool_name
            for tool_name in llm_resp.tools_call_name
        ]

    async def _flush_pending_response(self) -> None:
        """Save an unconsumed model response without adding it to future context."""
        event = self._pending_assistant_event
        if event is None:
            return
        event.data["message"]["_no_save"] = True
        try:
            await self._conversation_event_sink(event)
        except Exception as exc:
            raise ConversationPersistenceError(
                "Assistant response was not acknowledged"
            ) from exc
        self._pending_assistant_event = None

    async def _append_context_messages(
        self, messages: list[Message], *, record_response: bool = False
    ) -> None:
        """Append framework messages and stage only their new event payloads.

        Args:
            messages: New messages owned by the runner, in execution order.
            record_response: Attach the pending model outcome to its assistant message.
        """
        if self._conversation_event_sink is not None and not self._context_initialized:
            await self._conversation_event_sink(self._context_response())
            self._context_initialized = True
        self.run_context.messages.extend(messages)
        if self._conversation_event_sink is not None:
            data: dict[str, T.Any] = {
                "messages": dump_messages(messages, include_temporary=True)
            }
            event = self._pending_assistant_event if record_response else None
            if event is not None:
                data["assistant"] = {
                    "event_id": event.event_id,
                    "metadata": {
                        key: value
                        for key, value in event.data.items()
                        if key != "message"
                    },
                }
                # The writer now owns this ID, even if its acknowledgement
                # is lost. Finalization must not reuse it for a _no_save copy.
                self._pending_assistant_event = None
            await self._conversation_event_sink(AgentResponse("context.appended", data))

    def _context_response(
        self, reason="legacy_replace", origin="unknown"
    ) -> AgentResponse:
        """Capture working context for the host's legacy mutation adapter.

        Args:
            reason: Why context may have changed, including compaction.
            origin: Source of the mutation; custom or unobserved changes stay unknown.

        Returns:
            A runtime snapshot; the host stages immutable context events from it.
        """
        return AgentResponse(
            "context.updated",
            {
                "messages": dump_messages(
                    [
                        m
                        for i, m in enumerate(self.run_context.messages)
                        if not (i == 0 and m.role == "system")
                    ],
                    include_temporary=True,
                ),
                "reason": reason,
                "origin": origin,
            },
        )

    def _fail_step(self, error_resp: LLMResponse) -> MessageCompleted | None:
        self.final_llm_resp = error_resp
        self.stats.end_time = time.time()
        self._transition_state(AgentState.ERROR)
        self._resolve_unconsumed_follow_ups()
        return self._finish_message(TurnStatus.FAILED)

    def _finish_message(
        self, status: TurnStatus | None = None
    ) -> MessageCompleted | None:
        """Close the current message once at a request, tool or step boundary.

        Args:
            status: Optional override for failure or user interruption.

        Returns:
            A complete message, or None when there is no open output to publish.
        """
        if self._message_closed or (
            not self._message_parts and self._message_content is None
        ):
            return None
        self._message_closed = True
        return MessageCompleted(
            message_id=self._message_id,
            content=self._message_content
            if self._message_content is not None
            else tuple(self._message_parts),
            status=status or self._message_status,
        )

    @override
    async def step(self) -> T.AsyncGenerator[RunnerEventPayload, None]:
        """Route durable records to the writer and publish native runtime events.

        Yields:
            Standard payloads after provider processing and existing hooks.
        """
        self._message_id = str(uuid.uuid4())
        self._message_parts: list[PlainOutput | ReasoningOutput] = []
        self._message_content: tuple[OutputComponent, ...] | None = None
        self._message_indices: dict[str, int] = {}
        self._message_closed = False
        self._message_status = TurnStatus.COMPLETED
        if self._conversation_event_sink is not None and not self._context_initialized:
            await self._conversation_event_sink(self._context_response())
            self._context_initialized = True
        async with aclosing(self._events.run(self._native_step())) as responses:
            async for response in responses:
                if isinstance(response, AgentResponse):
                    if self._conversation_event_sink is not None:
                        await self._conversation_event_sink(response)
                else:
                    yield response
            if completed := self._finish_message():
                yield completed

    async def _native_step(
        self,
    ) -> T.AsyncGenerator[RunnerEventPayload | AgentResponse, None]:
        """Run one complete step and notify every execution exit."""
        if self._done_hook_called:
            return
        completed = False
        try:
            try:
                if self.state == AgentState.IDLE:
                    await self.agent_hooks.on_agent_begin(self.run_context)
            except Exception as e:
                logger.error(f"Error in on_agent_begin hook: {e}", exc_info=True)
            if self._step_budget_max is not None:
                self._step_budget_used += 1
            while True:
                try:
                    async with aclosing(self._step()) as responses:
                        async for response in responses:
                            yield response
                    break
                except _ModelInterruptedBySteering:
                    if message := self._finish_message():
                        yield message
            completed = True
        except (asyncio.CancelledError, GeneratorExit):
            self.run_context.run_end_reason = "cancelled"
            raise
        except Exception as e:
            self.run_context.run_end_reason = "error"
            self.run_context.run_error = f"{type(e).__name__}: {e}"
            raise
        finally:
            if not completed or self.done():
                await self._finish_run()

    async def _step(self) -> T.AsyncGenerator[RunnerEventPayload | AgentResponse, None]:
        """Process a single step of the agent.
        This method should return the result of the step.
        """
        if not self.req:
            raise ValueError("Request is not set. Please call reset() first.")

        # 开始处理，转换到运行状态
        self._transition_state(AgentState.RUNNING)
        llm_resp_result = None

        if self._is_stop_requested():
            await self._finalize_aborted_step()
            return
        await self._append_pending_follow_ups()

        # Process request-time context before sending it to the provider.
        token_usage = 0
        prefix = self._usage_prefix_length
        if (
            self.req.conversation
            and (self.req.conversation.token_usage or 0) > 0
            and prefix is not None
            and prefix <= len(self.run_context.messages)
        ):
            token_usage = self.req.conversation.token_usage
            # Count only new input, tool results and follow-ups since that report.
            if prefix < len(self.run_context.messages):
                token_usage += self.request_context_manager.token_counter.count_tokens(
                    self.run_context.messages[prefix:]
                )
        self._simple_print_message_role("[BefCompact]", self.run_context.messages)
        previous_messages = self.run_context.messages
        previous_snapshot = list(previous_messages)
        context_revision = self.request_context_manager.revision
        processed_messages = await self._await_or_stop(
            self.request_context_manager.process(
                self.run_context.messages,
                trusted_token_usage=token_usage,
            )
        )
        if processed_messages is None:
            await self._finalize_aborted_step()
            return
        self.run_context.messages = processed_messages
        compacted = (
            processed_messages is not previous_messages
            or self.request_context_manager.revision != context_revision
        )
        if processed_messages != previous_snapshot:
            self._usage_prefix_length = None
            token_usage = 0
        if self._conversation_event_sink is not None and compacted:
            yield self._context_response(reason="compaction", origin="system")
        self._simple_print_message_role("[AftCompact]", self.run_context.messages)

        async with aclosing(
            self._iter_llm_responses_with_fallback(trusted_token_usage=token_usage)
        ) as responses:
            async for llm_response in responses:
                if llm_response.is_chunk:
                    if self.stats.time_to_first_token == 0:
                        self.stats.time_to_first_token = (
                            time.time() - self.stats.start_time
                        )

                    content = []
                    if llm_response.reasoning_content:
                        content.append(
                            ReasoningOutput(text=llm_response.reasoning_content)
                        )
                    if llm_response.result_chain:
                        content.extend(content_from_chain(llm_response.result_chain))
                    elif llm_response.completion_text:
                        content.append(PlainOutput(text=llm_response.completion_text))
                    for reasoning in (True, False):
                        text = "".join(
                            part.text or ""
                            for part in content
                            if isinstance(
                                part, ReasoningOutput if reasoning else PlainOutput
                            )
                        )
                        if not text or self._message_closed:
                            continue
                        key = "reasoning" if reasoning else "plain"
                        if key not in self._message_indices:
                            self._message_indices[key] = len(self._message_parts)
                            self._message_parts.append(
                                ReasoningOutput(text="")
                                if reasoning
                                else PlainOutput(text="")
                            )
                        index = self._message_indices[key]
                        accumulated = (self._message_parts[index].text or "") + text
                        self._message_parts[index] = (
                            ReasoningOutput(text=accumulated)
                            if reasoning
                            else PlainOutput(text=accumulated)
                        )
                        event_type = ReasoningDelta if reasoning else TextDelta
                        yield event_type(
                            message_id=self._message_id, part_index=index, text=text
                        )
                    if self._is_stop_requested():
                        break
                    continue
                llm_resp_result = llm_response

                # Chunk responses have already continued above. A missing usage report
                # means the latest context occupancy is unknown.
                self.stats.current_context_tokens = 0
                self._usage_prefix_length = None
                if llm_response.usage:
                    # Usage includes the assistant response about to be appended.
                    self._usage_prefix_length = len(self.run_context.messages) + 1
                    self.stats.token_usage += llm_response.usage
                    self.stats.current_context_tokens = llm_response.usage.input
                    if self.req.conversation:
                        self.req.conversation.token_usage = (
                            llm_response.context_token_usage
                            if llm_response.context_token_usage is not None
                            else llm_response.usage.total
                        )
                # Preserve legacy statistics for history and plugin readers.
                self.stats.end_time = time.time()
                break  # got final response

        if self._is_stop_requested():
            await self._finalize_aborted_step()
            return

        if not llm_resp_result:
            return

        # 处理 LLM 响应
        llm_resp = llm_resp_result

        if llm_resp.role == "err":
            # 如果 LLM 响应错误，转换到错误状态
            if completed := self._fail_step(llm_resp):
                yield completed
            return

        if not llm_resp.tools_call_name:
            self._consecutive_tool_arg_error_rounds = 0
            await self._complete_with_assistant_response(llm_resp)

        content = []
        if llm_resp.reasoning_content:
            content.append(ReasoningOutput(text=llm_resp.reasoning_content))
        if llm_resp.result_chain:
            content.extend(content_from_chain(llm_resp.result_chain))
        elif llm_resp.completion_text:
            content.append(PlainOutput(text=llm_resp.completion_text))
        if content:
            self._message_content = tuple(content)

        # 如果有工具调用，还需处理工具调用
        if llm_resp.tools_call_name:
            reject_all_stage1 = self.tool_schema_mode == "skills_like" and (
                llm_resp.is_truncated or bool(llm_resp.tools_call_errors)
            )
            if self.tool_schema_mode == "skills_like" and not reject_all_stage1:
                self._usage_prefix_length = None
                requery_resp, _ = await self._resolve_tool_exec(llm_resp)
                if self._is_stop_requested():
                    await self._finalize_aborted_step()
                    return
                if not requery_resp.tools_call_name:
                    self._consecutive_tool_arg_error_rounds = 0
                    llm_resp = requery_resp
                    logger.warning(
                        "skills_like tool re-query returned no tool calls; fallback to assistant response."
                    )
                    content = []
                    if llm_resp.reasoning_content:
                        content.append(ReasoningOutput(text=llm_resp.reasoning_content))
                    if llm_resp.result_chain:
                        content.extend(content_from_chain(llm_resp.result_chain))
                    elif llm_resp.completion_text:
                        content.append(PlainOutput(text=llm_resp.completion_text))
                    if content:
                        self._message_content = tuple(content)

                    await self._complete_with_assistant_response(llm_resp)
                    return
                else:
                    # The re-query produced the tool calls that actually run, so
                    # its provider replay state moves as one bundle: call IDs,
                    # per-call metadata (e.g. Gemini thought signatures) and the
                    # reasoning/signature pair. Mixing the two responses replays a
                    # missing or stale signature to the provider on the next turn.
                    # Unlike the no-tool-call fallback above, which adopts the whole
                    # re-query response, the first response's narration is kept.
                    llm_resp.tools_call_name = requery_resp.tools_call_name
                    llm_resp.tools_call_args = requery_resp.tools_call_args
                    llm_resp.tools_call_ids = requery_resp.tools_call_ids
                    llm_resp.tools_call_extra_content = (
                        requery_resp.tools_call_extra_content
                    )
                    llm_resp.finish_reason = requery_resp.finish_reason
                    llm_resp.tools_call_errors = requery_resp.tools_call_errors
                    llm_resp.reasoning_content = requery_resp.reasoning_content
                    llm_resp.reasoning_signature = requery_resp.reasoning_signature
                    llm_resp.replay_origin = requery_resp.replay_origin
            elif reject_all_stage1 and not llm_resp.is_truncated:
                first_err = next(iter(llm_resp.tools_call_errors.values()))
                for call_id in llm_resp.tools_call_ids:
                    llm_resp.tools_call_errors.setdefault(
                        call_id,
                        "Skipped because another tool call in the tool-selection stage "
                        f"had invalid arguments ({first_err})",
                    )

            all_tool_args_invalid = llm_resp.is_truncated or (
                bool(llm_resp.tools_call_errors)
                and bool(llm_resp.tools_call_ids)
                and all(
                    call_id in llm_resp.tools_call_errors
                    for call_id in llm_resp.tools_call_ids
                )
            )
            if all_tool_args_invalid:
                self._consecutive_tool_arg_error_rounds += 1
                if (
                    self._consecutive_tool_arg_error_rounds
                    >= self.MAX_CONSECUTIVE_TOOL_ARG_ERROR_ROUNDS
                ):
                    if llm_resp.is_truncated:
                        error_text = (
                            "Tool call failed repeatedly: model output reached the "
                            "output token limit (max_tokens) and truncated tool "
                            "arguments. Please shorten the request or increase "
                            "max_tokens."
                        )
                    else:
                        first_error = next(iter(llm_resp.tools_call_errors.values()))
                        error_text = (
                            "Tool call failed repeatedly due to invalid tool "
                            f"arguments: {first_error}"
                        )
                    if completed := self._fail_step(
                        LLMResponse(role="err", completion_text=error_text)
                    ):
                        yield completed
                    return
            else:
                self._consecutive_tool_arg_error_rounds = 0

            # Persist the assistant decision before any tool side effects.
            parts = []
            if think_part := llm_resp.to_think_part():
                parts.append(think_part)
            if llm_resp.completion_text:
                parts.append(TextPart(text=llm_resp.completion_text))
            if len(parts) == 0:
                parts = None
            tool_call_message = AssistantMessageSegment(
                tool_calls=llm_resp.to_openai_tool_calls_model(), content=parts
            )
            await self._append_context_messages(
                [tool_call_message], record_response=True
            )

            tool_call_result_blocks = []
            image_parts: list[ContentPart] = []
            try:
                async for result in self._handle_function_tools(self.req, llm_resp):
                    if result.kind == "tool_call_result_blocks":
                        if result.tool_call_result_blocks is not None:
                            tool_call_result_blocks = result.tool_call_result_blocks
                    elif result.image_parts:
                        image_parts.extend(result.image_parts)
            except _ToolExecutionInterrupted:
                await self._finalize_aborted_step()
                return

            # Keep budget state outside messages so compression cannot reset it.
            if tool_call_result_blocks and self._step_budget_max is not None:
                notices = []
                max_steps = self._step_budget_max
                used_steps = self._step_budget_used
                remaining = max(0, max_steps - used_steps)
                if max_steps >= 16:
                    for percent, guidance in (
                        (80, "Focus on the core goal; avoid new exploration."),
                        (
                            90,
                            "Wrap up; prioritize essential fixes and verification.",
                        ),
                        (
                            95,
                            "Finish verification and reply; report unfinished or unverified work.",
                        ),
                    ):
                        if (
                            used_steps * 100 >= max_steps * percent
                            and percent not in self._step_budget_notified
                        ):
                            self._step_budget_notified.add(percent)
                            notices.append(
                                f"[SYSTEM NOTICE: Agent step budget {percent}%] "
                                f"Steps used: {used_steps}/{max_steps}. Remaining steps: {remaining}. "
                                f"{guidance}"
                            )
                if used_steps >= max_steps and 100 not in self._step_budget_notified:
                    self._step_budget_notified.add(100)
                    notices.append(self.MAX_STEPS_REACHED_PROMPT)
                if notices:
                    # Annotate only this round's final result, preserving tool-call IDs.
                    notice = "\n\n" + "\n".join(notices)
                    last_result = tool_call_result_blocks[-1]
                    if isinstance(last_result.content, str):
                        last_result.content += notice
                    else:
                        last_result.content = [
                            *(
                                last_result.content
                                if isinstance(last_result.content, list)
                                else [last_result.content]
                                if isinstance(last_result.content, ContentPart)
                                else []
                            ),
                            TextPart(text=notice),
                        ]

            tool_calls_result = ToolCallsResult(
                tool_calls_info=tool_call_message,
                tool_calls_result=tool_call_result_blocks,
            )
            await self._append_context_messages(tool_call_result_blocks)

            if image_parts:
                image_message = Message(role="user", content=image_parts)
                image_message._turn_continuation = True
                await self._append_context_messages([image_message])

            self.req.append_tool_calls_result(tool_calls_result)

            if tool_call_result_blocks:
                await self._append_pending_follow_ups()

    async def step_until_done(
        self, max_step: int
    ) -> T.AsyncGenerator[RunnerEventPayload, None]:
        """Run a turn and finalize it even if its response consumer exits early."""
        try:
            async with aclosing(self._step_until_done(max_step)) as responses:
                async for response in responses:
                    yield response
        finally:
            await self._finish_run()

    async def _step_until_done(
        self, max_step: int
    ) -> T.AsyncGenerator[RunnerEventPayload, None]:
        """Process steps until the agent is done."""
        self._step_budget_max = max_step
        self._step_budget_used = 0
        self._step_budget_notified = set()
        step_count = 0
        while not self.done() and step_count < max_step:
            step_count += 1
            async with aclosing(self.step()) as responses:
                async for resp in responses:
                    yield resp

        #  如果循环结束了但是 agent 还没有完成，说明是达到了 max_step
        if not self.done():
            self.run_context.run_end_reason = "max_steps"
            logger.warning(
                f"Agent reached max steps ({max_step}), forcing a final response."
            )
            # 拔掉所有工具
            if self.req:
                self.req.func_tool = None
                self.run_context.tools = None
            # Keep the generated instruction in the active user turn.
            limit_message = Message(role="user", content=self.MAX_STEPS_REACHED_PROMPT)
            limit_message._turn_continuation = True
            await self._append_context_messages([limit_message])
            # 再执行最后一步
            async with aclosing(self.step()) as responses:
                async for resp in responses:
                    yield resp

    async def prepare_tool_result(
        self, *, result: CallToolResult, tool_call_id: str, tool_name: str
    ) -> tuple[str, list[CachedImage]]:
        """Prepare foreground or background output using the same storage policy.

        Args:
            result: Complete tool output, retaining typed MCP content blocks.
            tool_call_id: Unique execution ID used for generated artifact paths.
            tool_name: Tool that produced the output.

        Returns:
            Inline text with overflow references, and images cached for model review.
        """
        cached_images = []
        result_parts: list[str] = []
        for index, content_item in enumerate(result.content):
            if isinstance(content_item, TextContent):
                result_parts.append(content_item.text)
            elif isinstance(content_item, ImageContent):
                # Cache the image instead of sending directly
                cached_img = tool_image_cache.save_image(
                    base64_data=content_item.data,
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    index=index,
                    mime_type=content_item.mimeType or "image/png",
                )
                result_parts.append(
                    f"Image returned and cached at path='{cached_img.file_path}'. "
                    f"Review the image below. Use send_message_to_user to send it to the user if satisfied, "
                    f"with type='image' and path='{cached_img.file_path}'."
                )
                # Retain cached images for model review.
                cached_images.append(cached_img)
            elif isinstance(content_item, EmbeddedResource):
                resource = content_item.resource
                if isinstance(resource, TextResourceContents):
                    result_parts.append(resource.text)
                elif (
                    isinstance(resource, BlobResourceContents)
                    and resource.mimeType
                    and resource.mimeType.startswith("image/")
                ):
                    # Cache the image instead of sending directly
                    cached_img = tool_image_cache.save_image(
                        base64_data=resource.blob,
                        tool_call_id=tool_call_id,
                        tool_name=tool_name,
                        index=index,
                        mime_type=resource.mimeType,
                    )
                    result_parts.append(
                        f"Image returned and cached at path='{cached_img.file_path}'. "
                        f"Review the image below. Use send_message_to_user to send it to the user if satisfied, "
                        f"with type='image' and path='{cached_img.file_path}'."
                    )
                    # Retain cached images for model review.
                    cached_images.append(cached_img)
                else:
                    result_parts.append(
                        "The tool has returned a data type that is not supported."
                    )
        # Only the caller knows whether another result chunk can still arrive.
        structured_only = not any(result_parts)
        if structured_only and result.structuredContent is None:
            return "", cached_images
        inline_result = await self._materialize_large_tool_result(
            tool_call_id=tool_call_id,
            content=json.dumps(result.structuredContent, ensure_ascii=False)
            if structured_only
            else "\n\n".join(result_parts),
        )
        if structured_only and result.isError:
            # Keep the failure visible even when the JSON is stored in a file.
            inline_result = f"error: The tool failed.\n{inline_result}"
        return inline_result, cached_images

    async def append_tool_result_images(
        self,
        cached_images: list[CachedImage],
        *,
        content: list[ContentPart] | None = None,
        tool_result_index: int | None = None,
        max_bytes: int | None = None,
    ) -> int:
        """Append cached tool images when the current model supports vision.

        Args:
            cached_images: Images produced by the shared tool result preparation.
            content: Prepared input to extend before persistence; otherwise append a message.
            tool_result_index: Position of the owning response in this tool batch.
            max_bytes: Remaining decoded image byte budget for the current batch.

        Returns:
            Decoded image bytes appended to context.
        """
        if not cached_images:
            return 0
        modalities = self.provider.provider_config.get("modalities", [])
        if modalities and "image" not in modalities:
            return 0

        from PIL import Image

        from astrbot.core.utils.astrbot_path import get_astrbot_temp_path
        from astrbot.core.utils.media_utils import (
            ImageInputTooLargeError,
            normalize_model_image_max_size,
            prepare_model_image,
        )

        max_size = normalize_model_image_max_size(self.tool_image_max_size)
        output_dir = Path(get_astrbot_temp_path())
        image_parts = []
        batch_bytes = 0
        limit = (
            self.TOOL_RESULT_IMAGES_MAX_CONTEXT_BYTES
            if max_bytes is None
            else max_bytes
        )
        for cached_img in cached_images:
            img_data: tuple[str, str] | None = None
            omit_reason: str | None = None
            preview_note = ""
            if Path(cached_img.file_path).is_file():
                try:
                    prepared = await prepare_model_image(
                        cached_img.file_path, max_size=max_size, output_dir=output_dir
                    )
                except ImageInputTooLargeError:
                    prepared, omit_reason = None, "exceeds input size limit"
                except Image.DecompressionBombError:
                    prepared, omit_reason = None, "exceeds pixel safety limit"
                if prepared is None:
                    omit_reason = omit_reason or "could not be prepared within limits"
                else:
                    prepared_path, is_montage, needs_cleanup, _ = prepared
                    mime = cached_img.mime_type
                    try:
                        if needs_cleanup:
                            mime = (
                                "image/jpeg"
                                if prepared_path.endswith(".jpg")
                                else "image/png"
                            )
                            if is_montage:
                                preview_note = ", preview 3x3 montage"
                            else:
                                with (
                                    Image.open(cached_img.file_path) as orig,
                                    Image.open(prepared_path) as prev,
                                ):
                                    ow, oh = orig.size
                                    if orig.getexif().get(274, 1) in {5, 6, 7, 8}:
                                        ow, oh = oh, ow
                                    pw, ph = prev.size
                                if (pw, ph) != (ow, oh):
                                    scale = max(ow, oh) / max(pw, ph)
                                    preview_note = (
                                        f", preview resized to {pw}x{ph} from original {ow}x{oh}"
                                        f" (multiply coordinates by {scale:.2f} for original)"
                                    )
                        img_data = tool_image_cache.get_image_base64_by_path(
                            prepared_path, mime
                        )
                    finally:
                        if needs_cleanup:
                            Path(prepared_path).unlink(missing_ok=True)
            else:
                img_data = tool_image_cache.get_image_base64_by_path(
                    cached_img.file_path, cached_img.mime_type
                )
            if img_data is None and not omit_reason:
                omit_reason = "cached image unavailable"

            if img_data:
                base64_data, mime_type = img_data
                img_bytes = (len(base64_data) * 3) // 4
                if batch_bytes + img_bytes > limit:
                    omit_reason = "batch size limit reached"
                else:
                    batch_bytes += img_bytes
                    image_parts.extend(
                        [
                            TextPart(
                                text=f"[Image from tool '{cached_img.tool_name}', path='{cached_img.file_path}'{preview_note}]"
                            ),
                            ImageURLPart(
                                image_url=ImageURLPart.ImageURL(
                                    url=f"data:{mime_type};base64,{base64_data}",
                                    id=cached_img.file_path,
                                    tool_result_index=tool_result_index,
                                )
                            ),
                        ]
                    )
            if omit_reason:
                logger.warning(
                    "Omitting tool image %s: %s", cached_img.file_path, omit_reason
                )
                tool_name = getattr(cached_img, "tool_name", "unknown")
                image_parts.append(
                    TextPart(
                        text=f"[Image from tool '{tool_name}', path='{cached_img.file_path}' (omitted: {omit_reason})]"
                    )
                )

        if image_parts:
            if content is not None:
                content.extend(image_parts)
            else:
                image_message = Message(role="user", content=image_parts)
                image_message._turn_continuation = True
                await self._append_context_messages([image_message])
            logger.debug(
                f"Appended {len(cached_images)} cached image(s) to context for LLM review"
            )
        return batch_bytes

    async def _handle_function_tools(
        self,
        req: ProviderRequest,
        llm_response: LLMResponse,
    ) -> T.AsyncGenerator[_HandleFunctionToolsResult, None]:
        """处理函数工具调用。"""
        tool_call_result_blocks: list[ToolCallMessageSegment] = []
        remaining_image_bytes = self.TOOL_RESULT_IMAGES_MAX_CONTEXT_BYTES
        logger.info(f"Agent 使用工具: {llm_response.tools_call_name}")

        def _append_tool_call_result(tool_call_id: str, content: str) -> None:
            tool_call_result_blocks.append(
                ToolCallMessageSegment(
                    role="tool",
                    tool_call_id=tool_call_id,
                    content=content,
                ),
            )

        # 执行函数调用
        for func_tool_name, func_tool_args, func_tool_id in zip(
            llm_response.tools_call_name,
            llm_response.tools_call_args,
            llm_response.tools_call_ids,
        ):
            self._tool_execution_started = False
            tool_result_blocks_start = len(tool_call_result_blocks)
            tool_call_streak = 0
            try:
                arg_error = llm_response.tools_call_errors.get(func_tool_id)
                if llm_response.is_truncated or arg_error:
                    error_code = (
                        "tool_call_truncated"
                        if llm_response.is_truncated
                        else "invalid_tool_arguments"
                    )
                    if llm_response.is_truncated:
                        tool_err_msg = (
                            f"error: Tool '{func_tool_name}' was not executed because "
                            "the response reached the output token limit (max_tokens) "
                            "and its arguments may be truncated. Re-issue the tool "
                            "call with shorter, complete arguments, or split the work "
                            "into smaller tool calls."
                        )
                    else:
                        tool_err_msg = (
                            f"error: Tool '{func_tool_name}' was not executed because "
                            f"its arguments are invalid ({arg_error}). Fix the JSON "
                            "arguments and re-issue the tool call."
                        )
                    logger.warning(
                        "Skipping execution of tool '%s' (%s): %s",
                        func_tool_name,
                        error_code,
                        arg_error or f"finish_reason={llm_response.finish_reason}",
                    )
                    if self._events.active:
                        await self._events.emit(
                            ToolRejected(
                                call_id=str(func_tool_id),
                                name=func_tool_name,
                                arguments=func_tool_args or {},
                                error=RuntimeErrorInfo(
                                    code=error_code,
                                    message=tool_err_msg,
                                ),
                                content=(PlainOutput(text=tool_err_msg),),
                            )
                        )
                    _append_tool_call_result(func_tool_id, tool_err_msg)
                    continue

                if not req.func_tool:
                    if self._events.active:
                        await self._events.emit(
                            ToolRejected(
                                call_id=str(func_tool_id),
                                name=func_tool_name,
                                arguments=func_tool_args or {},
                                error=RuntimeErrorInfo(
                                    code="tools_unavailable",
                                    message="No tools are available",
                                ),
                                content=(PlainOutput(text="No tools are available"),),
                            )
                        )
                    _append_tool_call_result(
                        func_tool_id, "error: No tools are available."
                    )
                    continue

                func_tool = req.func_tool.get_tool(func_tool_name)

                #  Some API may return None for tools with no parameters
                if func_tool_args is None:
                    func_tool_args = {}
                logger.info(f"使用工具：{func_tool_name}，参数：{func_tool_args}")

                if not func_tool or not func_tool.active:
                    available_tools = [
                        tool.name for tool in req.func_tool if tool.active
                    ]
                    logger.warning(f"未找到指定的工具: {func_tool_name}，将跳过。")
                    if self._events.active:
                        await self._events.emit(
                            ToolRejected(
                                call_id=str(func_tool_id),
                                name=func_tool_name,
                                arguments=func_tool_args,
                                error=RuntimeErrorInfo(
                                    code="tool_not_found",
                                    message=f"Tool not found: {func_tool_name}",
                                ),
                                content=(
                                    PlainOutput(
                                        text=f"Tool not found: {func_tool_name}"
                                    ),
                                ),
                            )
                        )
                    _append_tool_call_result(
                        func_tool_id,
                        f"error: Tool {func_tool_name} not found. Available tools are: {', '.join(available_tools)}",
                    )
                    continue

                params_schema = (
                    func_tool.parameters
                    if isinstance(func_tool.parameters, dict)
                    else {}
                )
                properties = params_schema.get("properties")
                if not isinstance(properties, dict):
                    properties = {}
                valid_params = {}

                # Unwrap permission-guarded tools whose real handler lives on _wrapped.
                real_handler = func_tool.handler or getattr(
                    getattr(func_tool, "_wrapped", None), "handler", None
                )
                if real_handler:
                    logger.debug(
                        f"工具 {func_tool_name} 期望的参数: {func_tool.parameters}",
                    )
                    accepts_var_kwargs = False
                    try:
                        accepts_var_kwargs = any(
                            param.kind is inspect.Parameter.VAR_KEYWORD
                            for param in inspect.signature(
                                real_handler
                            ).parameters.values()
                        )
                    except (TypeError, ValueError):
                        accepts_var_kwargs = False

                    if (
                        accepts_var_kwargs
                        and params_schema.get("additionalProperties") is not False
                    ):
                        valid_params = func_tool_args
                    elif properties:
                        valid_params = {
                            k: v for k, v in func_tool_args.items() if k in properties
                        }

                    ignored_params = set(func_tool_args.keys()) - set(
                        valid_params.keys(),
                    )
                    if ignored_params:
                        logger.warning(
                            f"工具 {func_tool_name} 忽略非期望参数: {ignored_params}",
                        )
                else:
                    # Tools without a Python handler (such as MCP tools) accept all args.
                    valid_params = func_tool_args

                # Keep hook edits local to execution and preserve the recorded call.
                valid_params = copy.deepcopy(valid_params)
                _omit_optional_empty_strings(valid_params, params_schema, properties)

                try:
                    await self.agent_hooks.on_tool_start(
                        self.run_context,
                        func_tool,
                        valid_params,
                    )
                except Exception as e:
                    logger.error(f"Error in on_tool_start hook: {e}", exc_info=True)

                tool_call_streak = self._track_tool_call_streak(
                    func_tool_name, valid_params
                )
                executor = self._recorded_tool_results(
                    func_tool, str(func_tool_id), valid_params
                )

                empty_result_error: bool | None = None
                _final_resp: CallToolResult | None = None
                async for resp in executor:
                    if isinstance(resp, CallToolResult):
                        res = resp
                        _final_resp = resp
                        inline_result, cached_images = await self.prepare_tool_result(
                            result=res,
                            tool_call_id=func_tool_id,
                            tool_name=func_tool_name,
                        )
                        if not inline_result:
                            empty_result_error = empty_result_error or res.isError
                        if cached_images:
                            image_parts: list[ContentPart] = []
                            remaining_image_bytes -= (
                                await self.append_tool_result_images(
                                    cached_images,
                                    content=image_parts,
                                    tool_result_index=len(tool_call_result_blocks),
                                    max_bytes=remaining_image_bytes,
                                )
                            )
                            yield _HandleFunctionToolsResult.from_image_parts(
                                image_parts
                            )
                        if inline_result:
                            _append_tool_call_result(
                                func_tool_id,
                                inline_result
                                + self._build_repeated_tool_call_guidance(
                                    func_tool_name, tool_call_streak
                                ),
                            )

                    elif resp is None:
                        # Tool 直接请求发送消息给用户
                        # 这里我们将直接结束 Agent Loop
                        # 发送消息逻辑在 ToolExecutor 中处理了
                        logger.warning(
                            f"{func_tool_name} 没有返回值，或者已将结果直接发送给用户。"
                        )
                        self._transition_state(AgentState.DONE)
                        self.stats.end_time = time.time()
                        _append_tool_call_result(
                            func_tool_id,
                            "The tool has no return value, or has sent the result directly to the user."
                            + self._build_repeated_tool_call_guidance(
                                func_tool_name, tool_call_streak
                            ),
                        )
                    else:
                        # 不应该出现其他类型
                        logger.warning(
                            f"Tool 返回了不支持的类型: {type(resp)}。",
                        )
                        _append_tool_call_result(
                            func_tool_id,
                            "*The tool has returned an unsupported type. Please tell the user to check the definition and implementation of this tool.*"
                            + self._build_repeated_tool_call_guidance(
                                func_tool_name, tool_call_streak
                            ),
                        )

                try:
                    await self.agent_hooks.on_tool_end(
                        self.run_context,
                        func_tool,
                        copy.deepcopy(func_tool_args),
                        _final_resp,
                    )
                except Exception as e:
                    logger.error(f"Error in on_tool_end hook: {e}", exc_info=True)

                # Empty chunks can precede real output. Use the status captured
                # before the hook and add a notice only if this call has no reply.
                if (
                    empty_result_error is not None
                    and len(tool_call_result_blocks) == tool_result_blocks_start
                ):
                    message = (
                        "error: The tool failed without returning any content."
                        if empty_result_error
                        else "The tool returned no content."
                    )
                    _append_tool_call_result(
                        func_tool_id,
                        message
                        + self._build_repeated_tool_call_guidance(
                            func_tool_name, tool_call_streak
                        ),
                    )
            except Exception as e:
                if isinstance(e, _ToolExecutionInterrupted):
                    raise
                logger.warning(traceback.format_exc())
                if not self._tool_execution_started and self._events.active:
                    await self._events.emit(
                        ToolRejected(
                            call_id=str(func_tool_id),
                            name=func_tool_name,
                            arguments=func_tool_args or {},
                            error=RuntimeErrorInfo(
                                code="invalid_tool_call", message=str(e)
                            ),
                            content=(PlainOutput(text=f"error: {e}"),),
                        )
                    )
                _append_tool_call_result(
                    func_tool_id,
                    f"error: {e!s}"
                    + self._build_repeated_tool_call_guidance(
                        func_tool_name, tool_call_streak
                    ),
                )
            finally:
                if not self._tool_execution_started:
                    self._same_tool_streak = 0

            if len(tool_call_result_blocks) > tool_result_blocks_start:
                tool_result_content = str(tool_call_result_blocks[-1].content)
                logger.info(f"Tool `{func_tool_name}` Result: {tool_result_content}")

        # 处理函数调用响应
        if tool_call_result_blocks:
            yield _HandleFunctionToolsResult.from_tool_call_result_blocks(
                tool_call_result_blocks
            )

    def _build_tool_requery_context(
        self,
        tool_names: list[str],
        extra_instruction: str | None = None,
    ) -> list[dict[str, T.Any]]:
        """Build contexts for re-querying LLM with param-only tool schemas."""
        contexts: list[dict[str, T.Any]] = []
        for msg in self.run_context.messages:
            if hasattr(msg, "model_dump"):
                contexts.append(msg.model_dump())  # type: ignore[call-arg]
            elif isinstance(msg, dict):
                contexts.append(copy.deepcopy(msg))
        instruction = self.SKILLS_LIKE_REQUERY_INSTRUCTION_TEMPLATE.format(
            tool_names=", ".join(tool_names)
        )
        if extra_instruction:
            instruction = f"{instruction}\n{extra_instruction}"
        contexts.append({"role": "user", "content": instruction})
        return contexts

    @staticmethod
    def _has_meaningful_assistant_reply(llm_resp: LLMResponse) -> bool:
        text = (llm_resp.completion_text or "").strip()
        return bool(text)

    def _build_tool_subset(self, tool_set: ToolSet, tool_names: list[str]) -> ToolSet:
        """Build a subset of tools from the given tool set based on tool names."""
        subset = ToolSet()
        for name in tool_names:
            tool = tool_set.get_tool(name)
            if tool:
                subset.add_tool(tool)
        return subset

    async def _resolve_tool_exec(
        self,
        llm_resp: LLMResponse,
    ) -> tuple[LLMResponse, ToolSet | None]:
        """Used in 'skills_like' tool schema mode to re-query LLM with param-only tool schemas."""
        tool_names = llm_resp.tools_call_name
        if not tool_names:
            return llm_resp, self.req.func_tool
        full_tool_set = self.req.func_tool
        if not isinstance(full_tool_set, ToolSet):
            return llm_resp, self.req.func_tool

        subset = self._build_tool_subset(full_tool_set, tool_names)
        if not subset.tools:
            return llm_resp, full_tool_set

        if self._tool_schema_param_set is None:
            self._tool_schema_param_set = full_tool_set.get_param_only_tool_set()
        if self._tool_schema_param_set:
            param_subset = self._build_tool_subset(
                self._tool_schema_param_set, tool_names
            )
            if param_subset.tools and tool_names:
                is_primary = self.provider is self._primary_provider
                requery_model = self.req.model if is_primary else None
                contexts = self._build_tool_requery_context(tool_names)
                requery_resp = None
                async for recorded in self._recorded_responses(
                    {
                        "func_tool": param_subset,
                        "model": requery_model,
                        "session_id": self.req.session_id,
                        "extra_user_content_parts": self.req.extra_user_content_parts,
                        # tool_choice="required",
                        "abort_signal": self._abort_signal,
                        "request_max_retries": self.request_max_retries,
                    },
                    contexts=contexts,
                    streaming=False,
                ):
                    requery_resp = recorded
                if requery_resp:
                    llm_resp = requery_resp
                    self._sanitize_malformed_tool_calls(llm_resp)

                # If the re-query still returns no tool calls, and also does not have a meaningful assistant reply,
                # we consider it as a failure of the LLM to follow the tool-use instruction,
                # and we will retry once with a stronger instruction that explicitly requires the LLM to either call the tool or give an explanation.
                if (
                    not llm_resp.tools_call_name
                    and not self._has_meaningful_assistant_reply(llm_resp)
                ):
                    logger.warning(
                        "skills_like tool re-query returned no tool calls and no explanation; retrying with stronger instruction."
                    )
                    repair_contexts = self._build_tool_requery_context(
                        tool_names,
                        extra_instruction=self.SKILLS_LIKE_REQUERY_REPAIR_INSTRUCTION,
                    )
                    repair_resp = None
                    async for recorded in self._recorded_responses(
                        {
                            "func_tool": param_subset,
                            "model": requery_model,
                            "session_id": self.req.session_id,
                            "extra_user_content_parts": self.req.extra_user_content_parts,
                            # tool_choice="required",
                            "abort_signal": self._abort_signal,
                            "request_max_retries": self.request_max_retries,
                        },
                        contexts=repair_contexts,
                        streaming=False,
                    ):
                        repair_resp = recorded
                    if repair_resp:
                        llm_resp = repair_resp
                        self._sanitize_malformed_tool_calls(llm_resp)

        return llm_resp, subset

    def done(self) -> bool:
        """检查 Agent 是否已完成工作"""
        return self._state in (AgentState.DONE, AgentState.ERROR)

    def request_stop(self) -> None:
        self._abort_signal.set()

    def _is_stop_requested(self) -> bool:
        return self._abort_signal.is_set()

    def was_aborted(self) -> bool:
        return self._aborted

    def get_final_llm_resp(self) -> LLMResponse | None:
        return self.final_llm_resp

    async def _finalize_aborted_step(self) -> None:
        logger.info("Agent execution was requested to stop by user.")

        pending_calls = {}
        for message in self.run_context.messages:
            if message.role == "assistant":
                pending_calls.update(
                    (call["id"] if isinstance(call, dict) else call.id, call)
                    for call in (message.tool_calls or [])
                )
            elif message.role == "tool":
                pending_calls.pop(message.tool_call_id, None)
        if pending_calls:
            await self._append_context_messages(
                [
                    ToolCallMessageSegment(
                        role="tool",
                        tool_call_id=call_id,
                        content="Execution was interrupted; the result is unavailable. Do not assume the operation did not take effect.",
                    )
                    for call_id in pending_calls
                ]
            )

        await self._append_context_messages(
            [
                Message(
                    role="user",
                    content=[TextPart(text=self.USER_INTERRUPTION_REQUEST)],
                ),
                Message(
                    role="assistant",
                    content=[TextPart(text=self.USER_INTERRUPTION_MESSAGE)],
                ),
            ]
        )

        interrupted_resp = LLMResponse(
            role="assistant",
            completion_text=self.USER_INTERRUPTION_MESSAGE,
        )
        self.final_llm_resp = interrupted_resp
        self._aborted = True
        self._transition_state(AgentState.DONE)
        self.stats.end_time = time.time()

        self._resolve_unconsumed_follow_ups()
        if completed := self._finish_message(TurnStatus.CANCELLED):
            await self._events.emit(completed)

    async def _close_executor(self, executor: T.Any) -> None:
        close_executor = getattr(executor, "aclose", None)
        if close_executor is None:
            return
        with suppress(asyncio.CancelledError, RuntimeError, StopAsyncIteration):
            await close_executor()

    async def _recorded_tool_results(
        self, tool: FunctionTool[TContext], call_id: str, arguments: JsonObject
    ) -> T.AsyncGenerator[T.Any | CallToolResult, None]:
        """Publish runtime tool events after validation and plugin hooks.

        Args:
            tool: Resolved function tool.
            call_id: Model's tool-call identity.
            arguments: Actual arguments passed to the executor.

        Yields:
            Original results for unchanged context and plugin processing.
        """
        from ..output import ExtensionOutput, ImageOutput, InlineMedia

        execution_id = new_event_id()
        content: list[OutputComponent] = []
        status = TurnStatus.COMPLETED
        error: RuntimeErrorInfo | None = None
        structured = None
        exit_code = None
        if self._events.active:
            if completed := self._finish_message():
                await self._events.emit(completed)
            await self._events.emit(
                ToolStarted(
                    execution_id=execution_id,
                    call_id=call_id,
                    name=tool.name,
                    arguments=arguments,
                )
            )
        self._tool_execution_started = True
        executor = None
        try:
            executor = self._iter_tool_executor_results(
                self.tool_executor.execute(
                    tool=tool, run_context=self.run_context, **copy.deepcopy(arguments)
                )
            )
            async for item in executor:
                if isinstance(item, CallToolResult):
                    progress = []
                    for block in item.content:
                        if isinstance(block, TextContent):
                            progress.append(PlainOutput(text=block.text))
                        elif isinstance(block, ImageContent):
                            progress.append(
                                ImageOutput(
                                    source=InlineMedia(
                                        data=block.data, mime_type=block.mimeType
                                    )
                                )
                            )
                        else:
                            progress.append(
                                ExtensionOutput(
                                    namespace="mcp",
                                    name=block.type,
                                    value=block.model_dump(mode="json"),
                                )
                            )
                    content.extend(progress)
                    structured = item.structuredContent
                    if isinstance(structured, dict):
                        reported_exit = structured.get(
                            "exit_code", structured.get("exitCode")
                        )
                        if isinstance(reported_exit, int) and not isinstance(
                            reported_exit, bool
                        ):
                            exit_code = reported_exit
                    if item.isError:
                        status = TurnStatus.FAILED
                    if self._events.active and progress:
                        await self._events.emit(
                            ToolProgress(
                                execution_id=execution_id,
                                mode="append",
                                content=tuple(progress),
                            )
                        )
                yield item
        except (asyncio.CancelledError, _ToolExecutionInterrupted, GeneratorExit):
            status = TurnStatus.CANCELLED
            raise
        except Exception as exc:
            status = TurnStatus.FAILED
            error = RuntimeErrorInfo(code=type(exc).__name__, message=str(exc))
            raise
        finally:
            if executor is not None:
                await self._close_executor(executor)
            if self._events.active:
                await self._events.emit(
                    ToolFinished(
                        execution_id=execution_id,
                        call_id=call_id,
                        status=status,
                        content=tuple(content),
                        structured_result=structured,
                        exit_code=exit_code,
                        error=error,
                    )
                )

    async def _iter_tool_executor_results(
        self,
        executor: T.AsyncGenerator[ToolExecutorResultT, None],
    ) -> T.AsyncGenerator[ToolExecutorResultT, None]:
        """Read tool results in the original turn until completion or stop.

        Args:
            executor: Tool iterator whose lifetime is owned by this call.

        Yields:
            Results produced by the tool, including direct output signals.

        Raises:
            _ToolExecutionInterrupted: If the turn is stopped.
        """
        async with aclosing(iterate_in_task(executor)) as results:
            while not self._is_stop_requested():
                try:
                    result = await self._await_or_stop(anext(results))
                except StopAsyncIteration:
                    return
                if self._is_stop_requested():
                    break
                yield T.cast(ToolExecutorResultT, result)
            raise _ToolExecutionInterrupted(
                "Tool execution interrupted by a stop request."
            )
