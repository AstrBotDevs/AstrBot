import copy

from astrbot import logger
from astrbot.core.exceptions import ConversationPersistenceError

from ..message import Message
from .compressor import LLMSummaryCompressor, TruncateByTurnsCompressor
from .config import ContextConfig
from .round_utils import split_into_rounds
from .token_counter import EstimateTokenCounter
from .truncator import ContextTruncator


class ContextManager:
    """Context compression manager."""

    def __init__(
        self,
        config: ContextConfig,
    ) -> None:
        """Initialize the context manager.

        There are two strategies to handle context limit reached:
        1. Truncate by turns: remove older messages by turns.
        2. LLM-based compression: use LLM to summarize old messages.

        Args:
            config: The context configuration.
        """
        self.config = config
        self.revision = 0

        self.token_counter = config.custom_token_counter or EstimateTokenCounter()
        self.truncator = ContextTruncator()

        if config.custom_compressor:
            self.compressor = config.custom_compressor
        elif config.llm_compress_provider:
            self.compressor = LLMSummaryCompressor(
                provider=config.llm_compress_provider,
                keep_recent_ratio=config.llm_compress_keep_recent_ratio,
                instruction_text=config.llm_compress_instruction,
                token_counter=self.token_counter,
                request_event_emitter=config.request_event_emitter,
            )
        else:
            self.compressor = TruncateByTurnsCompressor(
                truncate_turns=config.truncate_turns
            )

    def _estimation_messages(self, messages: list[Message]) -> list[Message]:
        """Return the prompt-time view of ``messages`` used for token estimation.

        When historical image aging is enabled (``image_retention_turns >= 0``),
        older raw images are replaced with compact placeholders without mutating
        persisted history.

        Args:
            messages: Working conversation messages.

        Returns:
            Prompt-time message view for token estimation and threshold checks.
        """
        if self.config.image_retention_turns >= 0:
            return self.truncator.age_historical_images(
                messages,
                retain_recent_turns=self.config.image_retention_turns,
            )
        return messages

    async def process(
        self,
        messages: list[Message],
        trusted_token_usage: int = 0,
        *,
        fixed_overhead_tokens: int = 0,
    ) -> list[Message]:
        """Process the messages.

        Args:
            messages: The original message list.
            trusted_token_usage: API-reported prompt token usage for the
                preceding request, or ``0`` when unavailable.
            fixed_overhead_tokens: Optional heuristic estimate of request-fixed
                tokens outside ``messages`` (such as tool schemas) included in
                ``trusted_token_usage``.

        Returns:
            The processed message list.
        """
        try:
            result = messages
            effective_trusted_usage = trusted_token_usage
            estimated_prev_tokens: int | None = None

            # 1. Enforce max turns truncation before token-based compression.
            if self.config.enforce_max_turns >= 0:
                result = self.truncator.truncate_by_turns(
                    result,
                    keep_most_recent_turns=self.config.enforce_max_turns,
                    drop_turns=self.config.truncate_turns,
                )

            if result is not messages:
                self.revision += 1

            # 2. Token-based overflow compression (accounting for prompt-time
            # historical image aging without mutating persisted history).
            if self.config.max_context_tokens > 0:
                estimation_messages = self._estimation_messages(result)
                if estimation_messages is not result:
                    # Historical image aging changed the prompt view; drop
                    # stale API vision usage so aged images do not falsely
                    # trigger overflow compression.
                    effective_trusted_usage = 0
                elif result is not messages and effective_trusted_usage > 0:
                    # Calibrate trusted usage after turn truncation using
                    # prompt-time estimation views on both sides so already-
                    # aged images in dropped turns are not double-discounted.
                    est_orig = self.token_counter.count_tokens(
                        self._estimation_messages(messages)
                    )
                    estimated_prev_tokens = self.token_counter.count_tokens(
                        estimation_messages
                    )
                    effective_trusted_usage = self._calibrate_token_count(
                        estimated_prev_tokens,
                        est_orig,
                        effective_trusted_usage,
                        has_messages=bool(estimation_messages),
                        fixed_overhead_tokens=fixed_overhead_tokens,
                    )

                estimated_usage = self.token_counter.count_tokens(
                    estimation_messages, effective_trusted_usage
                )

                if self.compressor.should_compress(
                    estimation_messages,
                    estimated_usage,
                    self.config.max_context_tokens,
                ):
                    # Custom compressors may mutate the existing list in place.
                    self.revision += 1
                    if estimated_prev_tokens is None and effective_trusted_usage == 0:
                        estimated_prev_tokens = estimated_usage
                    result = await self._run_compression(
                        result,
                        estimated_usage,
                        estimated_prev_tokens=estimated_prev_tokens,
                        fixed_overhead_tokens=fixed_overhead_tokens,
                    )

            return result
        except ConversationPersistenceError:
            raise
        except Exception as e:
            logger.error(f"Error during context processing: {e}", exc_info=True)
            return messages

    @staticmethod
    def _is_unchanged_messages(
        before: list[Message],
        after: list[Message],
        est_before: int,
        est_after: int,
    ) -> bool:
        """Check whether compression made no observable change to messages.

        Args:
            before: Independent pre-compression message snapshot.
            after: Message list returned by the compressor.
            est_before: Uncalibrated heuristic token estimate before compression.
            est_after: Uncalibrated heuristic token estimate after compression.

        Returns:
            ``True`` when ``after`` is non-empty and matches ``before`` in both
            content and heuristic token estimate; otherwise ``False``.
        """
        return bool(after) and est_after == est_before and after == before

    @staticmethod
    def _calibrate_token_count(
        estimated_tokens: int,
        est_before: int,
        prev_tokens: int,
        *,
        has_messages: bool,
        fixed_overhead_tokens: int = 0,
    ) -> int:
        """Calibrate a post-compression heuristic token count against ``prev_tokens``.

        When ``prev_tokens`` (for example, API-reported ``trusted_token_usage``)
        exceeds the local pre-compression heuristic ``est_before``, uncalibrated
        recounts can underestimate real usage and skip fallback truncation.
        Fixed request overhead outside ``messages`` (such as tool schemas) is
        retained without scaling it down as message rounds are dropped.

        Args:
            estimated_tokens: Post-compression uncalibrated heuristic token count.
            est_before: Pre-compression uncalibrated heuristic token count.
            prev_tokens: Pre-compression token count (for example, trusted API
                usage).
            has_messages: Whether the post-compression message list is non-empty.
            fixed_overhead_tokens: Optional heuristic estimate of request-fixed
                tokens outside ``messages`` that do not shrink when rounds are
                dropped.

        Returns:
            Calibrated post-compression token count.
        """
        if prev_tokens <= est_before:
            return estimated_tokens

        fixed = max(0, fixed_overhead_tokens)
        if not has_messages:
            return min(prev_tokens, fixed) if fixed > 0 else 0

        non_negative_est = max(0, estimated_tokens)
        if est_before <= 0:
            return max(prev_tokens, non_negative_est + fixed)

        unmeasured_gap = prev_tokens - est_before
        if fixed > 0:
            est_total_before = est_before + fixed
            est_total_after = non_negative_est + fixed
            if prev_tokens > est_total_before:
                calibrated = (
                    est_total_after * prev_tokens + est_total_before - 1
                ) // est_total_before
            else:
                calibrated = unmeasured_gap + non_negative_est
            if non_negative_est == 0:
                return max(calibrated, unmeasured_gap)
            return calibrated

        if non_negative_est == 0:
            # Retain the unmeasured gap when messages remain so a zero recount
            # does not terminate fallback truncation while old rounds remain.
            return unmeasured_gap

        # Exact integer ceiling of estimated_tokens * prev_tokens / est_before.
        return (non_negative_est * prev_tokens + est_before - 1) // est_before

    async def _run_compression(
        self,
        messages: list[Message],
        prev_tokens: int,
        estimated_prev_tokens: int | None = None,
        *,
        fixed_overhead_tokens: int = 0,
    ) -> list[Message]:
        """Compress or truncate messages to fit within the token budget.

        If the context still exceeds the limit after compression (for example
        because the summary request failed), whole rounds are dropped, oldest
        first, until it fits. The latest round is always kept, even when it
        alone exceeds the limit.

        Args:
            messages: The original message list.
            prev_tokens: The token count before compression.
            estimated_prev_tokens: Optional uncalibrated token estimate for
                ``messages`` (in the prompt-time estimation view) prior to
                compression.
            fixed_overhead_tokens: Optional heuristic estimate of request-fixed
                tokens outside ``messages``.

        Returns:
            The compressed/truncated message list.
        """
        logger.debug("Compress triggered, starting compression...")

        original_messages = [
            msg.model_copy(deep=True)
            if isinstance(msg, Message)
            else copy.deepcopy(msg)
            for msg in messages
        ]
        est_before = (
            estimated_prev_tokens
            if estimated_prev_tokens is not None
            else self.token_counter.count_tokens(self._estimation_messages(messages))
        )

        messages = await self.compressor(messages)

        # double check (calibrated against prev_tokens when heuristic underestimates)
        check_messages = self._estimation_messages(messages)
        raw_tokens_after_summary = self.token_counter.count_tokens(check_messages)
        compression_noop = self._is_unchanged_messages(
            original_messages,
            messages,
            est_before,
            raw_tokens_after_summary,
        )
        tokens_after_summary = (
            max(raw_tokens_after_summary, prev_tokens)
            if compression_noop
            else self._calibrate_token_count(
                raw_tokens_after_summary,
                est_before,
                prev_tokens,
                has_messages=bool(messages),
                fixed_overhead_tokens=fixed_overhead_tokens,
            )
        )

        if compression_noop:
            logger.warning(
                "Compression made no changes (%d messages remain); "
                "continuing to budget check.",
                len(messages),
            )
        else:
            logger.info(
                "Compress completed (%d -> %d messages).",
                len(original_messages),
                len(messages),
            )

        # last check
        if not self.compressor.should_compress(
            check_messages, tokens_after_summary, self.config.max_context_tokens
        ):
            return messages

        logger.info(
            "Context still exceeds max tokens after compression, dropping the oldest rounds..."
        )
        # Drop whole rounds, oldest first, so that tool calls stay with their
        # results. Always keep the latest round, which is the current request.
        first_non_system = next(
            (i for i, msg in enumerate(messages) if msg.role != "system"),
            len(messages),
        )
        system_messages = messages[:first_non_system]
        rounds = [
            [seg for seg in rnd if isinstance(seg, Message)]
            for rnd in split_into_rounds(messages[first_non_system:])
        ]
        raw_tokens = raw_tokens_after_summary
        tokens = tokens_after_summary
        dropped_rounds = 0
        # Built-in estimates are additive when image aging is disabled and
        # compression checks only use tokens. Custom implementations and
        # prompt-time image aging need updated messages and a full recount.
        incremental_tokens = (
            self.config.image_retention_turns < 0
            and type(self.token_counter) is EstimateTokenCounter
            and type(self.compressor)
            in (TruncateByTurnsCompressor, LLMSummaryCompressor)
        )
        while len(rounds) - dropped_rounds > 1 and self.compressor.should_compress(
            check_messages, tokens, self.config.max_context_tokens
        ):
            dropped_round = rounds[dropped_rounds]
            dropped_rounds += 1
            if incremental_tokens:
                raw_tokens = max(
                    0, raw_tokens - self.token_counter.count_tokens(dropped_round)
                )
            else:
                messages = system_messages + [
                    msg for rnd in rounds[dropped_rounds:] for msg in rnd
                ]
                check_messages = self._estimation_messages(messages)
                raw_tokens = self.token_counter.count_tokens(check_messages)
            tokens = self._calibrate_token_count(
                raw_tokens,
                est_before,
                prev_tokens,
                has_messages=True,
                fixed_overhead_tokens=fixed_overhead_tokens,
            )
        if incremental_tokens and dropped_rounds:
            messages = system_messages + [
                msg for rnd in rounds[dropped_rounds:] for msg in rnd
            ]
            check_messages = messages
        logger.info(f"Dropped {dropped_rounds} oldest round(s).")

        if self.compressor.should_compress(
            check_messages, tokens, self.config.max_context_tokens
        ):
            logger.warning(
                "Context still exceeds max tokens with only the latest round left; "
                "sending it as is."
            )
        return messages
