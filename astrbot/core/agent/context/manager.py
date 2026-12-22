from ..message import Message
from .compressor import LLMSummaryCompressor
from .config import ContextConfig
from .token_counter import EstimateTokenCounter
from .truncator import ContextTruncator


class ContextManager:
    """Compress conversation history when the token budget is reached."""

    def __init__(self, config: ContextConfig) -> None:
        self.config = config
        self.revision = 0
        self.truncator = ContextTruncator()
        self.token_counter = config.custom_token_counter or EstimateTokenCounter()
        self.compressor = config.custom_compressor
        if self.compressor is None and config.llm_compress_provider is not None:
            self.compressor = LLMSummaryCompressor(
                provider=config.llm_compress_provider,
                keep_recent_ratio=config.llm_compress_keep_recent_ratio,
                instruction_text=config.llm_compress_instruction,
                token_counter=self.token_counter,
                request_event_emitter=config.request_event_emitter,
            )

    async def process(
        self, messages: list[Message], trusted_token_usage: int = 0
    ) -> list[Message]:
        """Summarize history without discarding turns on overflow or failure.

        Args:
            messages: Original conversation including the current request.
            trusted_token_usage: Token count reported by the model, if available.

        Returns:
            Compressed history or the original messages if no summary is needed.

        Raises:
            RuntimeError: If the summary model fails.
        """
        limit = self.config.max_context_tokens
        if limit <= 0 or self.compressor is None:
            return self.truncator.fix_messages(messages)

        tokens = self.token_counter.count_tokens(messages, trusted_token_usage)
        if not self.compressor.should_compress(messages, tokens, limit):
            return self.truncator.fix_messages(messages)

        # Custom compressors may modify the list before raising.
        result = await self.compressor(list(messages))
        if result == messages:
            return self.truncator.fix_messages(messages)
        self.revision += 1
        # A plugin hook can drop a tool receipt at any point; an unpaired chain
        # makes the next provider request fail until the session is reset (#10338).
        return self.truncator.fix_messages(result)
