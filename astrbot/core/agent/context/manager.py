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
        self.extra_overhead_tokens: int = 0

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
                func_tool=config.llm_compress_func_tool,
            )
        else:
            self.compressor = TruncateByTurnsCompressor(
                truncate_turns=config.truncate_turns
            )

    def _count_context_tokens(
        self, messages: list[Message], trusted_token_usage: int = 0
    ) -> int:
        """Count context tokens, including extra prompt overhead on the built-in counter.

        Args:
            messages: Conversation messages to measure.
            trusted_token_usage: Provider-reported token usage, or 0 when unavailable.

        Returns:
            Estimated or trusted token count.
        """
        if (
            type(self.token_counter) is EstimateTokenCounter
            and self.extra_overhead_tokens > 0
        ):
            return self.token_counter.count_tokens(
                messages,
                trusted_token_usage,
                extra_overhead_tokens=self.extra_overhead_tokens,
            )
        return self.token_counter.count_tokens(messages, trusted_token_usage)

    async def process(
        self, messages: list[Message], trusted_token_usage: int = 0
    ) -> list[Message]:
        """Process the messages.

        Args:
            messages: The original message list.
            trusted_token_usage: Provider-reported token usage, or 0 when unavailable.

        Returns:
            The processed message list.
        """
        result = messages
        try:
            # 1. Enforce max turns before token-based compression.
            if self.config.enforce_max_turns != -1:
                result = self.truncator.truncate_by_turns(
                    result,
                    keep_most_recent_turns=self.config.enforce_max_turns,
                    drop_turns=self.config.truncate_turns,
                )

            if result is not messages:
                self.revision += 1
                if trusted_token_usage > 0:
                    before = self.token_counter.count_tokens(messages)
                    trusted_token_usage = (
                        int(
                            trusted_token_usage
                            * self.token_counter.count_tokens(result)
                            / before
                        )
                        if before > 0
                        else 0
                    )

            # 2. Token-based compression.
            if self.config.max_context_tokens > 0:
                total_tokens = self._count_context_tokens(result, trusted_token_usage)

                if self.compressor.should_compress(
                    result, total_tokens, self.config.max_context_tokens
                ):
                    # Custom compressors may mutate the existing list in place.
                    self.revision += 1
                    result = await self._run_compression(result, total_tokens)

            return result
        except ConversationPersistenceError:
            raise
        except Exception as e:
            logger.error(f"Error during context processing: {e}", exc_info=True)
            return result

    async def force_compress(self, messages: list[Message]) -> list[Message]:
        """Force emergency context compaction after an upstream context-overflow error.

        Runs the configured compressor even when ``max_context_tokens`` is unset
        or when the previous token usage estimate stayed below the trigger
        threshold. If the summary call fails or fails to shrink the history,
        oldest complete rounds are dropped while preserving leading system
        messages and the latest round.

        Args:
            messages: Current working messages that overflowed the provider limit.

        Returns:
            Compacted message list (or the original list if no older rounds exist).
        """
        prev_tokens = self._count_context_tokens(messages)
        compressor_ran = False
        if self.config.max_context_tokens > 0:
            compressor_ran = True
            compacted = await self._run_compression(messages, prev_tokens)
            if compacted is not messages and (
                len(compacted) < len(messages)
                or self._count_context_tokens(compacted) < prev_tokens
            ):
                self.revision += 1
                return compacted
            # If the provider's true window was smaller than max_context_tokens,
            # fall through to drop oldest rounds without re-running the compressor.
            messages = compacted

        first_non_system = next(
            (i for i, msg in enumerate(messages) if msg.role != "system"),
            len(messages),
        )
        system_messages = messages[:first_non_system]
        rounds = [
            [seg for seg in rnd if isinstance(seg, Message)]
            for rnd in split_into_rounds(messages[first_non_system:])
        ]
        if len(rounds) <= 1:
            return messages

        if not compressor_ran:
            compressed = await self.compressor(messages)
            if compressed is not messages and (
                len(compressed) < len(messages)
                or self._count_context_tokens(compressed) < prev_tokens
            ):
                self.revision += 1
                return compressed

        # Summary failed or did not shrink; drop the oldest half of rounds while
        # keeping at least the latest round intact.
        drop_count = max(1, len(rounds) // 2)
        if len(rounds) - drop_count < 1:
            drop_count = len(rounds) - 1
        self.revision += 1
        logger.warning(
            "Emergency context compaction dropped %d oldest round(s) after overflow.",
            drop_count,
        )
        return system_messages + [msg for rnd in rounds[drop_count:] for msg in rnd]

    async def _run_compression(
        self, messages: list[Message], prev_tokens: int
    ) -> list[Message]:
        """
        Compress/truncate the messages.

        If the context still exceeds the limit after compression (for example
        because the summary request failed), whole rounds are dropped, oldest
        first, until it fits. The latest round is always kept, even when it
        alone exceeds the limit.

        Args:
            messages: The original message list.
            prev_tokens: The token count before compression.

        Returns:
            The compressed/truncated message list.
        """
        logger.debug("Compress triggered, starting compression...")

        original_messages = list(messages)
        try:
            messages = await self.compressor(list(original_messages))
        except ConversationPersistenceError:
            raise
        except Exception as e:
            messages = original_messages
            logger.error(
                "Context compression failed, dropping the oldest rounds instead: %s",
                e,
                exc_info=True,
            )

        # double check
        local_tokens = self._count_context_tokens(messages)
        unchanged = messages == original_messages
        scale = (
            prev_tokens / local_tokens
            if unchanged and prev_tokens > local_tokens > 0
            else 1.0
        )
        tokens_after_summary = (
            prev_tokens if unchanged and prev_tokens > local_tokens else local_tokens
        )

        # calculate compress rate
        before_count = max(0, prev_tokens)
        after_count = max(0, tokens_after_summary)
        budget_limit = max(0, self.config.max_context_tokens)
        if budget_limit > 0:
            compress_rate = (after_count / budget_limit) * 100
            logger.info(
                "Compress completed. %d -> %d tokens, compression rate: %.2f%%.",
                before_count,
                after_count,
                compress_rate,
            )
        else:
            logger.info(
                "Compress completed. %d -> %d tokens.",
                before_count,
                after_count,
            )

        # last check
        if not self.compressor.should_compress(
            messages, tokens_after_summary, self.config.max_context_tokens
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
        remaining_local = local_tokens
        tokens = tokens_after_summary
        dropped_rounds = 0
        # Built-in estimates are additive and compression checks only use tokens.
        # Custom implementations need updated messages and a full recount.
        incremental_tokens = type(self.token_counter) is EstimateTokenCounter and type(
            self.compressor
        ) in (TruncateByTurnsCompressor, LLMSummaryCompressor)
        while len(rounds) - dropped_rounds > 1 and self.compressor.should_compress(
            messages, tokens, self.config.max_context_tokens
        ):
            dropped_round = rounds[dropped_rounds]
            dropped_rounds += 1
            if incremental_tokens:
                remaining_local = max(
                    0, remaining_local - self.token_counter.count_tokens(dropped_round)
                )
            else:
                messages = system_messages + [
                    msg for rnd in rounds[dropped_rounds:] for msg in rnd
                ]
                remaining_local = self._count_context_tokens(messages)
            if scale > 1.0:
                tokens = int(remaining_local * scale)
            elif unchanged and prev_tokens > local_tokens == 0:
                tokens = int(prev_tokens * (len(rounds) - dropped_rounds) / len(rounds))
            else:
                tokens = remaining_local
        if incremental_tokens and dropped_rounds:
            messages = system_messages + [
                msg for rnd in rounds[dropped_rounds:] for msg in rnd
            ]
        logger.info(f"Dropped {dropped_rounds} oldest round(s).")

        if self.compressor.should_compress(
            messages, tokens, self.config.max_context_tokens
        ):
            logger.warning(
                "Context still exceeds max tokens with only the latest round left; "
                "sending it as is."
            )
        return messages
