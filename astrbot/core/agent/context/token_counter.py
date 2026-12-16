import json
import re
import time
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ..message import AudioURLPart, ImageURLPart, Message, TextPart, ThinkPart

if TYPE_CHECKING:
    from astrbot import logger
else:
    try:
        from astrbot import logger
    except ImportError:
        import logging

        logger = logging.getLogger("astrbot")


@runtime_checkable
class TokenCounter(Protocol):
    """
    Protocol for token counters.
    Provides an interface for counting tokens in message lists.
    """

    def count_tokens(
        self, messages: list[Message], trusted_token_usage: int = 0
    ) -> int:
        """Count the total tokens in the message list.

        Args:
            messages: The message list.
            trusted_token_usage: The total token usage that LLM API returned.
                For some cases, this value is more accurate.
                But some API does not return it, so the value defaults to 0.

        Returns:
            The total token count.
        """
        ...


# 图片/音频 token 开销估算值，参考 OpenAI vision pricing:
# low-res ~85 tokens, high-res ~170 per 512px tile, 通常几百到上千。
# 这里取一个保守中位数，宁可偏高触发压缩也不要偏低导致 API 报错。
IMAGE_TOKEN_ESTIMATE = 765
AUDIO_TOKEN_ESTIMATE = 500

# An emoji costs about 2 tokens per character under common BPE tokenizers, and
# flag or zero width joiner sequences cost more. The plain text rate of 0.3
# underestimates an emoji heavy context by an order of magnitude.
EMOJI_TOKEN_ESTIMATE = 2.0

# Emoji blocks, the miscellaneous symbols and dingbats block, the variation
# selectors and the zero width joiner that build flag and multi person emoji.
EMOJI_PATTERN = re.compile("[\u200d\u2600-\u27bf\ufe00-\ufe0f\U0001f000-\U0001faff]")


class EstimateTokenCounter:
    """Estimate token counter implementation.
    Provides a simple estimation of token count based on character types.

    Supports multimodal content: images, audio, and thinking parts
    are all counted so that the context compressor can trigger in time.
    """

    _UNDERREPORT_RATIO: float = 0.5
    _UNDERREPORT_MIN_TEXT_TOKENS: int = 512
    _UNDERREPORT_MIN_TOTAL_TOKENS: int = 2048
    _UNDERREPORT_WARN_INTERVAL_S: float = 60.0
    _last_underreport_warn_at: float = 0.0

    def count_tokens(
        self,
        messages: list[Message],
        trusted_token_usage: int = 0,
        extra_overhead_tokens: int = 0,
    ) -> int:
        """Count tokens in ``messages`` with a guarded floor against under-reporting.

        When an upstream provider or relay severely under-reports
        ``trusted_token_usage`` relative to the local estimate (for example,
        counting only plain text while omitting tool calls, tool results, or
        tool schemas), fall back to ``max(trusted_token_usage, local_est)`` so
        context compaction still triggers before hitting API context limits.

        Args:
            messages: Conversation messages to measure.
            trusted_token_usage: Provider-reported prompt/context token count,
                or 0 when unavailable.
            extra_overhead_tokens: Additional estimated prompt overhead not
                represented in ``messages`` (such as active tool schemas or a
                separately supplied system prompt).

        Returns:
            Guarded total token count estimate.
        """
        text_and_tool_total = max(0, int(extra_overhead_tokens))
        media_total = 0
        for msg in messages:
            content = msg.content
            if isinstance(content, str):
                text_and_tool_total += self._estimate_tokens(content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, TextPart):
                        text_and_tool_total += self._estimate_tokens(part.text)
                    elif isinstance(part, ThinkPart):
                        text_and_tool_total += self._estimate_tokens(part.think)
                    elif isinstance(part, ImageURLPart):
                        media_total += IMAGE_TOKEN_ESTIMATE
                    elif isinstance(part, AudioURLPart):
                        media_total += AUDIO_TOKEN_ESTIMATE

            if msg.tool_calls:
                for tc in msg.tool_calls:
                    tc_str = json.dumps(
                        tc if isinstance(tc, dict) else tc.model_dump(),
                        ensure_ascii=False,
                    )
                    text_and_tool_total += self._estimate_tokens(tc_str)

        local_est = text_and_tool_total + media_total

        if trusted_token_usage > 0:
            # Small single-image turns may legitimately bill far fewer API
            # tokens than IMAGE_TOKEN_ESTIMATE. Only override severely
            # under-reported counts once text/tool or total size is substantial.
            substantial_local = (
                text_and_tool_total >= self._UNDERREPORT_MIN_TEXT_TOKENS
                or local_est >= self._UNDERREPORT_MIN_TOTAL_TOKENS
            )
            if (
                substantial_local
                and trusted_token_usage < local_est * self._UNDERREPORT_RATIO
            ):
                now = time.monotonic()
                if (
                    now - self._last_underreport_warn_at
                    >= self._UNDERREPORT_WARN_INTERVAL_S
                ):
                    self._last_underreport_warn_at = now
                    reported_count = max(0, trusted_token_usage)
                    estimated_count = max(0, local_est)
                    guarded_count = max(reported_count, estimated_count)
                    logger.warning(
                        "Provider reported suspiciously low token usage (%d vs local estimate %d); "
                        "using guarded lower bound %d for context tracking.",
                        reported_count,
                        estimated_count,
                        guarded_count,
                    )
                return max(trusted_token_usage, local_est)
            return trusted_token_usage

        return local_est

    def _estimate_tokens(self, text: str) -> int:
        if text.isascii():
            return int(len(text) * 0.3)

        chinese_count = len([c for c in text if "\u4e00" <= c <= "\u9fff"])
        emoji_count = len(EMOJI_PATTERN.findall(text))
        other_count = len(text) - chinese_count - emoji_count
        return int(
            chinese_count * 0.6 + emoji_count * EMOJI_TOKEN_ESTIMATE + other_count * 0.3
        )
