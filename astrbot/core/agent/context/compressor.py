import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ...provider.modalities import (
    log_context_sanitize_stats,
    sanitize_contexts_by_modalities,
)
from ..message import Message, dump_messages
from ..response import AgentResponse
from .token_counter import EstimateTokenCounter, TokenCounter

if TYPE_CHECKING:
    from astrbot import logger
else:
    try:
        from astrbot import logger
    except ImportError:
        import logging

        logger = logging.getLogger("astrbot")

from astrbot.core.exceptions import ConversationPersistenceError
from astrbot.core.utils.event_id import new_event_id

if TYPE_CHECKING:
    from astrbot.core.provider.func_tool_manager import ToolSet
    from astrbot.core.provider.provider import Provider

from ..context.truncator import ContextTruncator


@runtime_checkable
class ContextCompressor(Protocol):
    """
    Protocol for context compressors.
    Provides an interface for compressing message lists.
    """

    def should_compress(
        self, messages: list[Message], current_tokens: int, max_tokens: int
    ) -> bool:
        """Check if compression is needed.

        Args:
            messages: The message list to evaluate.
            current_tokens: The current token count.
            max_tokens: The maximum allowed tokens for the model.

        Returns:
            True if compression is needed, False otherwise.
        """
        ...

    async def __call__(self, messages: list[Message]) -> list[Message]:
        """Compress the message list.

        Args:
            messages: The original message list.

        Returns:
            The compressed message list.
        """
        ...


class TruncateByTurnsCompressor:
    """Truncate by turns compressor implementation.
    Truncates the message list by removing older turns.
    """

    def __init__(
        self, truncate_turns: int = 1, compression_threshold: float = 0.82
    ) -> None:
        """Initialize the truncate by turns compressor.

        Args:
            truncate_turns: The number of turns to remove when truncating (default: 1).
            compression_threshold: The compression trigger threshold (default: 0.82).
        """
        self.truncate_turns = truncate_turns
        self.compression_threshold = compression_threshold

    def should_compress(
        self, messages: list[Message], current_tokens: int, max_tokens: int
    ) -> bool:
        """Check if compression is needed.

        Args:
            messages: The message list to evaluate.
            current_tokens: The current token count.
            max_tokens: The maximum allowed tokens.

        Returns:
            True if compression is needed, False otherwise.
        """
        if max_tokens <= 0 or current_tokens <= 0:
            return False
        usage_rate = current_tokens / max_tokens
        return usage_rate > self.compression_threshold

    async def __call__(self, messages: list[Message]) -> list[Message]:
        truncator = ContextTruncator()
        truncated_messages = truncator.truncate_by_dropping_oldest_turns(
            messages,
            drop_turns=self.truncate_turns,
        )
        return truncated_messages


def _extract_system_messages(messages: list[Message]) -> list[Message]:
    """Return the leading system messages from a message list."""
    result = []
    for msg in messages:
        if msg.role == "system":
            result.append(msg)
        else:
            break
    return result


class LLMSummaryCompressor:
    """LLM-based summary compressor.
    Uses LLM to summarize old conversation history while keeping a recent token
    budget as exact context.
    """

    TASK_CONTINUATION_INSTRUCTION = (
        "If a task appears to be in progress, end the summary with the latest "
        "known result and the concrete next step to continue the task."
    )

    def __init__(
        self,
        provider: "Provider",
        keep_recent_ratio: float = 0.15,
        instruction_text: str | None = None,
        compression_threshold: float = 0.82,
        token_counter: TokenCounter | None = None,
        request_event_emitter: Callable[[AgentResponse], Awaitable[None]] | None = None,
        func_tool: "ToolSet | None" = None,
    ) -> None:
        """Initialize the LLM summary compressor.

        Args:
            provider: The LLM provider instance.
            keep_recent_ratio: Ratio of current context tokens to keep as recent
                exact context. Clamped to 0-0.3.
            instruction_text: Custom instruction for summary generation.
            compression_threshold: The compression trigger threshold (default: 0.82).
            token_counter: Optional context token estimator.
            request_event_emitter: Optional acknowledged runner event sink.
            func_tool: Optional static tool set matching the primary chat request
                so summary calls reuse the warm KV-cache prefix.
        """
        self.provider = provider
        self.request_event_emitter = request_event_emitter
        self.func_tool = func_tool
        self.keep_recent_ratio = min(max(float(keep_recent_ratio), 0.0), 0.3)
        self.compression_threshold = compression_threshold
        self.token_counter = token_counter or EstimateTokenCounter()

        self.instruction_text = instruction_text or (
            "Based on our full conversation history, produce a concise summary of key takeaways and/or project progress.\n"
            "The primary goal of this summary is to enable seamless continuation of the work that follows.\n"
            "1. Systematically cover all core topics discussed and the final conclusion/outcome for each; clearly highlight the latest primary focus.\n"
            "2. If any tools were used, summarize tool usage (total call count) and extract the most valuable insights from tool outputs.\n"
            "3. If any materials (files, documents, code, references) were read during the conversation that may be helpful for subsequent work, list each one with its scope and path.\n"
            "4. If there was an initial user goal, state it first and describe the current progress/status.\n"
            "5. Write the summary in the user's language.\n"
        )

    def should_compress(
        self, messages: list[Message], current_tokens: int, max_tokens: int
    ) -> bool:
        """Check if compression is needed.

        Args:
            messages: The message list to evaluate.
            current_tokens: The current token count.
            max_tokens: The maximum allowed tokens.

        Returns:
            True if compression is needed, False otherwise.
        """
        if max_tokens <= 0 or current_tokens <= 0:
            return False
        usage_rate = current_tokens / max_tokens
        return usage_rate > self.compression_threshold

    def _split_recent_rounds_by_token_ratio(
        self,
        rounds: list[list[Message]],
        total_tokens: int,
    ) -> tuple[list[list[Message]], list[list[Message]]]:
        """Split rounds into summarised history and exact recent context.

        The token budget is computed from the current context token count and
        `keep_recent_ratio`, then floored by `int(...)`. Mapping that budget to
        rounds is round-granular: a positive ratio always preserves the latest
        whole round, even if that round itself exceeds the budget. Earlier
        rounds are added only while the accumulated recent rounds stay within
        the budget. No round is split.
        """
        if not rounds or self.keep_recent_ratio <= 0 or total_tokens <= 0:
            return rounds, []

        budget = max(1, int(total_tokens * self.keep_recent_ratio))
        used = 0
        recent_start = len(rounds)

        for idx in range(len(rounds) - 1, -1, -1):
            round_tokens = self.token_counter.count_tokens(rounds[idx])
            if used > 0 and used + round_tokens > budget:
                break
            used += round_tokens
            recent_start = idx

        return rounds[:recent_start], rounds[recent_start:]

    async def __call__(self, messages: list[Message]) -> list[Message]:
        """Use LLM to generate a summary of the conversation history.

        Uses round-based splitting to preserve user-assistant turn boundaries.
        On LLM failure, returns the original messages unchanged (caller should
        fall back to truncation).
        """
        from .round_utils import split_into_rounds

        rounds = split_into_rounds(messages)
        message_rounds = [
            [seg for seg in rnd if isinstance(seg, Message)] for rnd in rounds
        ]
        total_tokens = self.token_counter.count_tokens(messages)
        old_rounds, recent_rounds = self._split_recent_rounds_by_token_ratio(
            message_rounds,
            total_tokens,
        )

        if not messages:
            return messages
        trailing = next(
            (
                m
                for m in reversed(messages)
                if not (m.role == "user" and m._turn_continuation)
            ),
            messages[-1],
        )
        is_tool_loop = trailing.role == "tool" or (
            trailing.role == "assistant" and bool(trailing.tool_calls)
        )
        if (
            (messages[-1].role == "user" or is_tool_loop)
            and old_rounds
            and old_rounds[-1]
            and old_rounds[-1][-1] is messages[-1]
        ):
            old_rounds, recent_rounds = (
                old_rounds[:-1],
                [old_rounds[-1], *recent_rounds],
            )

        def _has_summarizable(rnds: list[list[Message]]) -> bool:
            return any(m.role != "system" and not m._no_save for r in rnds for m in r)

        if not _has_summarizable(old_rounds) and len(recent_rounds) > 1:
            old_rounds, recent_rounds = (
                [*old_rounds, *recent_rounds[:-1]],
                recent_rounds[-1:],
            )

        if not _has_summarizable(old_rounds):
            if recent_rounds and messages[-1].role == "user" and not is_tool_loop:
                return messages
            active = recent_rounds[-1] if is_tool_loop and recent_rounds else []
            tail_start = next(
                (
                    i
                    for i in range(len(active) - 1, -1, -1)
                    if active[i].role == "assistant" and active[i].tool_calls
                ),
                0,
            )
            prefix = active[:tail_start]
            keep = [
                m
                for m in prefix
                if m.role == "user"
                and not (
                    m._turn_continuation
                    and isinstance(m.content, list)
                    and any(getattr(p, "type", None) != "text" for p in m.content)
                )
            ]
            if keep and any(
                m.role not in {"user", "system"} and not m._no_save for m in prefix
            ):
                old_rounds, recent_rounds = (
                    [*old_rounds, prefix],
                    [[*keep, *active[tail_start:]]],
                )
            else:
                old_rounds, recent_rounds = message_rounds, []
            if not _has_summarizable(old_rounds):
                return messages

        summary_contexts = [msg for rnd in old_rounds for msg in rnd]

        summary_contexts = [
            Message.model_validate(item)
            for item in dump_messages(
                [message for message in summary_contexts if not message._no_save]
            )
        ]
        if not summary_contexts:
            return messages

        if summary_contexts[-1].role != "assistant":
            summary_contexts.append(
                Message(
                    role="assistant",
                    content="Acknowledged.",
                )
            )
        summary_contexts.append(
            Message(
                role="user",
                content=(
                    "Generate a summary of our previous conversation history.\n"
                    f"<extra_instruction>\n{self.instruction_text}\n\n"
                    f"{self.TASK_CONTINUATION_INSTRUCTION}</extra_instruction>\n"
                    "Respond ONLY with the summary content, without any additional text or formatting."
                ),
            )
        )
        sanitized_summary_contexts, sanitize_stats = sanitize_contexts_by_modalities(
            summary_contexts,
            self.provider.provider_config.get("modalities", None),
        )
        log_context_sanitize_stats(sanitize_stats)

        # Generate summary with a single request, retrying once text-only if
        # multimodal context fails and media blocks can be stripped.
        response = None
        status = "failed"
        error_code = None
        event_id = new_event_id()
        chat_kwargs: dict[str, object] = {
            "request_max_retries": 1,
        }
        if self.func_tool is not None and not self.func_tool.empty():
            modalities = self.provider.provider_config.get("modalities", None)
            if not (
                isinstance(modalities, list)
                and modalities
                and "tool_use" not in modalities
            ):
                # Forward the primary request's static tools so providers with
                # tools-first prefix caching (Gemini/Anthropic/OpenAI) hit the
                # warm cache while tool_choice="none" prevents tool execution.
                chat_kwargs["func_tool"] = self.func_tool
                try:
                    params = inspect.signature(self.provider.text_chat).parameters
                except (TypeError, ValueError):
                    params = {}
                if "tool_choice" in params or any(
                    p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
                ):
                    chat_kwargs["tool_choice"] = "none"

        try:
            attempts = [sanitized_summary_contexts]
            for idx, attempt_contexts in enumerate(attempts):
                try:
                    response = await self.provider.text_chat(
                        contexts=attempt_contexts,
                        **chat_kwargs,
                    )
                    error_code = None
                    status = "failed" if response.role == "err" else "completed"
                    summary_content = (response.completion_text or "").strip()
                    if status == "completed":
                        break
                except asyncio.CancelledError:
                    response, status = None, "cancelled"
                    raise
                except Exception as e:
                    response, error_code = None, type(e).__name__
                    logger.error(f"LLM context compression returned an error: {e}")

                if idx == 0:
                    text_only, stats = sanitize_contexts_by_modalities(
                        sanitized_summary_contexts, ["text", "tool_use"]
                    )
                    if stats.fixed_image_blocks or stats.fixed_audio_blocks:
                        logger.warning(
                            "LLM context compression failed with media; retrying text-only."
                        )
                        attempts.append(text_only)
            if status == "failed":
                return messages
        finally:
            if self.request_event_emitter:
                payload = {
                    "message": {
                        "role": "assistant",
                        "content": response.completion_text if response else "",
                        "_no_save": True,
                    },
                    "purpose": "compaction",
                    "status": status,
                    "provider_id": self.provider.provider_config.get("id", ""),
                    "model": self.provider.get_model(),
                }
                if response is not None and response.usage is not None:
                    payload["usage"] = {
                        "input_tokens": response.usage.input,
                        "cached_input_tokens": response.usage.input_cached,
                        "output_tokens": response.usage.output,
                    }
                if error_code:
                    payload["error"] = {"code": error_code}
                try:
                    await self.request_event_emitter(
                        AgentResponse("message.appended", payload, event_id)
                    )
                except Exception as exc:
                    raise ConversationPersistenceError(
                        "Summary response was not acknowledged"
                    ) from exc

        if not summary_content:
            logger.warning("LLM context compression returned an empty summary.")
            return messages

        # Build result: system messages + summary pair + recent rounds
        result = _extract_system_messages(messages)

        result.append(
            Message(
                role="user",
                content=f"Our previous history conversation summary: {summary_content}",
            )
        )
        result.append(
            Message(
                role="assistant",
                content="Acknowledged the summary of our previous conversation history.",
            )
        )

        # Flatten recent rounds back to message list
        for rnd in recent_rounds:
            for seg in rnd:
                if isinstance(seg, Message):
                    result.append(seg)

        return result
