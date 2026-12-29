"""Comprehensive tests for ContextManager."""

import sys
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, MagicMock

import pytest

# Add parent directory to path to avoid circular import issues
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from astrbot.core.agent.context.compressor import SummaryIncompleteError
from astrbot.core.agent.context.config import ContextConfig
from astrbot.core.agent.context.manager import ContextManager
from astrbot.core.agent.message import (
    AudioURLPart,
    ImageURLPart,
    Message,
    TextPart,
    ToolCall,
)
from astrbot.core.provider.entities import LLMResponse, TokenUsage
from astrbot.core.provider.sources.request_retry import retry_provider_request


class MockProvider:
    """模拟 Provider"""

    def __init__(self):
        self.provider_config = {
            "id": "test_provider",
            "model": "gpt-4",
            "modalities": ["text", "image", "tool_use"],
        }
        self.last_text_chat_kwargs = None

    async def text_chat(self, **kwargs):
        """模拟 LLM 调用，返回摘要"""
        self.last_text_chat_kwargs = kwargs
        return LLMResponse(
            role="assistant",
            completion_text="Summary of conversation: Hello and discussed various topics.",
        )

    def get_model(self):
        return "gpt-4"

    def meta(self):
        return MagicMock(id="test_provider", type="openai")


class FailingProvider(MockProvider):
    """Provider whose summary request always fails."""

    async def text_chat(self, **kwargs):
        self.last_text_chat_kwargs = kwargs
        raise RuntimeError("summary model unavailable")


class QuotaExhaustedError(Exception):
    status_code = 429


class RateLimitedProvider(MockProvider):
    """Provider that goes through the real retry helper and always gets a 429."""

    def __init__(self):
        super().__init__()
        self.attempts = 0

    async def text_chat(self, **kwargs):
        async def request():
            self.attempts += 1
            raise QuotaExhaustedError("quota exhausted")

        return await retry_provider_request(
            "summary",
            request,
            max_attempts=kwargs.get("request_max_retries"),
        )


class CharTokenCounter:
    """Counts one token per character of text content."""

    def count_tokens(self, messages, trusted_token_usage: int = 0) -> int:
        return sum(len(m.content) for m in messages if isinstance(m.content, str))


class TestContextManager:
    """Test suite for ContextManager."""

    def create_message(
        self, role: Literal["system", "user", "assistant", "tool"], content: str
    ) -> Message:
        """Helper to create a simple text message."""
        return Message(role=role, content=content)

    def create_messages(self, count: int) -> list[Message]:
        """Helper to create alternating user/assistant messages."""
        messages = []
        for i in range(count):
            role = "user" if i % 2 == 0 else "assistant"
            messages.append(self.create_message(role, f"Message {i}"))
        return messages

    # ==================== Basic Initialization Tests ====================

    def test_init_with_minimal_config(self):
        """Test initialization with minimal configuration."""
        config = ContextConfig()
        manager = ContextManager(config)

        assert manager.config == config
        assert manager.token_counter is not None
        assert manager.compressor is None

    def test_init_with_llm_compressor(self):
        """Test initialization with LLM-based compression."""
        mock_provider = MockProvider()
        config = ContextConfig(
            llm_compress_provider=mock_provider,  # type: ignore
            llm_compress_keep_recent_ratio=0.15,
            llm_compress_instruction="Summarize the conversation",
        )
        manager = ContextManager(config)

        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        assert isinstance(manager.compressor, LLMSummaryCompressor)

    @pytest.mark.asyncio
    async def test_empty_summary_reports_failure_and_records_usage(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        provider.text_chat = AsyncMock(
            return_value=LLMResponse(
                role="assistant", completion_text="  ", usage=TokenUsage(output=3)
            )
        )
        sink = AsyncMock()
        compressor = LLMSummaryCompressor(
            provider=provider, keep_recent_ratio=0.15, request_event_emitter=sink
        )  # type: ignore[arg-type]
        messages = self.create_messages(6)

        with pytest.raises(RuntimeError, match="empty summary"):
            await compressor(messages)

        recorded = sink.await_args.args[0]
        assert recorded.type == "message.appended"
        assert recorded.data["purpose"] == "compaction"
        assert recorded.data["status"] == "failed"
        assert recorded.data["message"]["_no_save"] is True
        assert recorded.data["usage"]["output_tokens"] == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "reason",
        [
            "model_context_window_exceeded",
            "pause_turn",
            "refusal",
            "incomplete",
            "other",
        ],
    )
    async def test_interrupted_summary_keeps_revision_and_reports_usage(self, reason):
        provider = MockProvider()
        response = LLMResponse(
            role="assistant",
            completion_text="The remaining tasks are",
            finish_reason=reason,
            usage=TokenUsage(output=3),
        )
        provider.text_chat = AsyncMock(return_value=response)
        sink = AsyncMock()
        manager = ContextManager(
            ContextConfig(
                max_context_tokens=1,
                llm_compress_provider=provider,
                request_event_emitter=sink,
            )
        )
        messages = self.create_messages(6)
        with pytest.raises(SummaryIncompleteError):
            await manager.process(messages)
        assert manager.revision == 0
        assert sink.await_args.args[0].data["status"] == "failed"
        assert sink.await_args.args[0].data["usage"]["output_tokens"] == 3

        response.finish_reason = "end_turn"
        response.completion_text = "Two tasks remain."
        result = await manager.process(messages)
        assert manager.revision == 1
        assert "Two tasks remain." in result[0].content

    @pytest.mark.asyncio
    async def test_llm_compressor_handles_textpart_content(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        compressor = LLMSummaryCompressor(provider=provider, keep_recent_ratio=0.01)  # type: ignore[arg-type]
        messages = [
            Message(role="user", content=[TextPart(text="Hello")]),
            Message(role="assistant", content=[TextPart(text="Hi there")]),
            Message(role="user", content=[TextPart(text="Summarize our work")]),
            Message(role="assistant", content=[TextPart(text="Sure")]),
        ]

        result = await compressor(messages)

        assert provider.last_text_chat_kwargs is not None
        assert "prompt" not in provider.last_text_chat_kwargs
        assert "system_prompt" not in provider.last_text_chat_kwargs
        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0] == {
            "role": "user",
            "content": [{"type": "text", "text": "Hello"}],
        }
        assert summary_contexts[1] == {
            "role": "assistant",
            "content": [{"type": "text", "text": "Hi there"}],
        }
        assert summary_contexts[-1]["role"] == "user"
        assert compressor.instruction_text in summary_contexts[-1]["content"]
        assert (
            compressor.TASK_CONTINUATION_INSTRUCTION in summary_contexts[-1]["content"]
        )

        assert len(result) == 4
        assert result[0].role == "user"
        assert isinstance(result[0].content, str)
        assert result[0].content.strip()
        assert "Hello" in result[0].content
        assert result[-1].content == [TextPart(text="Sure")]

    @pytest.mark.asyncio
    async def test_llm_compressor_preserves_system_and_pads_before_instruction(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        instruction = "Summarize the old context."
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0.01,
            instruction_text=instruction,
        )  # type: ignore[arg-type]
        messages = [
            Message(role="system", content="System prompt"),
            Message(role="user", content="Old question"),
            Message(role="user", content="Current question"),
        ]

        result = await compressor(messages)

        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0] == {"role": "system", "content": "System prompt"}
        assert summary_contexts[1] == {"role": "user", "content": "Old question"}
        assert summary_contexts[2]["role"] == "assistant"
        assert summary_contexts[2]["content"]
        assert summary_contexts[3]["role"] == "user"
        assert instruction in summary_contexts[3]["content"]
        assert (
            compressor.TASK_CONTINUATION_INSTRUCTION in summary_contexts[3]["content"]
        )

        assert result[0] is messages[0]
        assert result[-1] is messages[-1]

    @pytest.mark.asyncio
    async def test_llm_compressor_summarizes_single_long_round(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0.15,
            instruction_text="Summarize the whole trajectory.",
        )  # type: ignore[arg-type]
        messages = [
            Message(role="user", content="Run the tool."),
            Message(
                role="assistant",
                content="Calling tool",
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "search", "arguments": "{}"},
                    }
                ],
            ),
            Message(role="tool", content="x" * 1000, tool_call_id="call_1"),
        ]

        result = await compressor(messages)

        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0] == {"role": "user", "content": "Run the tool."}
        assert summary_contexts[1]["role"] == "assistant"
        assert summary_contexts[1]["tool_calls"]
        assert summary_contexts[2]["role"] == "tool"
        assert summary_contexts[2]["tool_call_id"] == "call_1"
        assert summary_contexts[3]["role"] == "assistant"
        assert summary_contexts[4]["role"] == "user"
        assert "Summarize the whole trajectory." in summary_contexts[4]["content"]
        assert (
            compressor.TASK_CONTINUATION_INSTRUCTION in summary_contexts[4]["content"]
        )
        assert all(original not in result for original in messages)
        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_single_tool_batch_keeps_unseen_image_and_steering(self):
        """A text-only summary must not consume input the chat model has yet to see."""
        provider = MockProvider()
        provider.provider_config["modalities"] = ["text", "tool_use"]
        manager = ContextManager(
            ContextConfig(
                max_context_tokens=500,
                llm_compress_provider=provider,
                llm_compress_keep_recent_ratio=0,
            )
        )
        history = [
            Message(role="user", content="Read this file."),
            Message(
                role="assistant",
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        function=ToolCall.FunctionBody(name="read", arguments="{}"),
                    )
                ],
            ),
            Message(role="tool", tool_call_id="call_1", content="x" * 3000),
        ]
        image = Message(
            role="user",
            content=[
                ImageURLPart(
                    image_url=ImageURLPart.ImageURL(url="data:image/png;base64,AA")
                )
            ],
        )
        steer = Message(role="user", content="Read only the highlighted section.")
        image._turn_continuation = steer._turn_continuation = True

        result = await manager.process([*history, image, steer])

        assert result[-2:] == [image, steer]
        summary_input = provider.last_text_chat_kwargs["contexts"]
        assert summary_input[2]["tool_call_id"] == "call_1"
        assert "[Image]" not in str(summary_input)
        assert steer.content not in str(summary_input)

    @pytest.mark.asyncio
    async def test_llm_compressor_preserves_active_user_request(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0,
            instruction_text="Summarize old context.",
        )  # type: ignore[arg-type]
        messages = [
            Message(role="user", content="Old question"),
            Message(role="assistant", content="Old answer"),
            Message(role="user", content="Current question"),
        ]

        result = await compressor(messages)

        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0] == {"role": "user", "content": "Old question"}
        assert summary_contexts[1] == {"role": "assistant", "content": "Old answer"}
        assert not any(
            msg.get("content") == "Current question" for msg in summary_contexts
        )
        assert result[-1] is messages[2]

    @pytest.mark.asyncio
    async def test_llm_compressor_does_not_summarize_only_active_user_request(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0.15,
            instruction_text="Summarize old context.",
        )  # type: ignore[arg-type]
        messages = [Message(role="user", content="Current question")]

        result = await compressor(messages)

        assert result == messages
        assert provider.last_text_chat_kwargs is None

    @pytest.mark.asyncio
    async def test_llm_compressor_summarizes_system_plus_single_completed_round(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0.15,
            instruction_text="Summarize the completed round.",
        )  # type: ignore[arg-type]
        messages = [
            Message(role="system", content="System prompt"),
            Message(role="user", content="Question"),
            Message(role="assistant", content="x" * 1000),
        ]

        result = await compressor(messages)

        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0]["role"] == "system"
        assert summary_contexts[1]["role"] == "user"
        assert summary_contexts[2]["role"] == "assistant"
        assert len(result) == 3
        assert result[0] is messages[0]
        assert result[1].role == "user"
        assert result[2].role == "assistant"

    @pytest.mark.asyncio
    async def test_llm_compressor_preserves_active_tool_round(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        tc = {"type": "function", "function": {"name": "ls", "arguments": "{}"}}
        p = MockProvider()
        m1 = [
            Message(role="system", content="System prompt"),
            Message(role="user", content="Inspect server"),
            Message(role="assistant", content=None, tool_calls=[{"id": "c1", **tc}]),
            Message(role="tool", content="x" * 1000, tool_call_id="c1"),
            Message(
                role="assistant",
                content=None,
                tool_calls=[{"id": "c2", **tc}, {"id": "c3", **tc}],
            ),
            Message(role="tool", content="res2", tool_call_id="c2"),
            Message(role="tool", content="res3", tool_call_id="c3"),
        ]
        r1 = await LLMSummaryCompressor(provider=p, keep_recent_ratio=0.15)(m1)  # type: ignore[arg-type]
        assert r1[3] is m1[1] and r1[4:] == m1[4:]
        assert p.last_text_chat_kwargs["contexts"][1]["role"] == "user"

        m2 = [
            Message(role="system", content="S" * 4000),
            Message(role="user", content="Old"),
            Message(role="assistant", content="Done"),
            *m1[1:],
        ]
        r2 = await LLMSummaryCompressor(provider=p, keep_recent_ratio=0.3)(m2)  # type: ignore[arg-type]
        assert r2[3:] == m2[3:]

    @pytest.mark.asyncio
    async def test_llm_compressor_sanitizes_context_for_text_only_provider(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        provider.provider_config["modalities"] = ["text"]
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0,
            instruction_text="Summarize multimodal and tool history.",
        )  # type: ignore[arg-type]
        messages = [
            Message(
                role="user",
                content=[
                    TextPart(text="Please inspect this."),
                    ImageURLPart(
                        image_url=ImageURLPart.ImageURL(url="data:image/png;base64,abc")
                    ),
                    AudioURLPart(
                        audio_url=AudioURLPart.AudioURL(url="data:audio/wav;base64,abc")
                    ),
                ],
            ),
            Message(
                role="assistant",
                content="Calling tool",
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "inspect", "arguments": "{}"},
                    }
                ],
            ),
            Message(role="tool", content="tool output", tool_call_id="call_1"),
            Message(role="assistant", content="Done"),
        ]

        await compressor(messages)

        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0]["content"][1] == {"type": "text", "text": "[Image]"}
        assert summary_contexts[0]["content"][2] == {"type": "text", "text": "[Audio]"}
        assert "tool_calls" not in summary_contexts[1]
        assert summary_contexts[2] == {
            "role": "user",
            "content": "[Tool result]\ntool output",
        }

    @pytest.mark.asyncio
    async def test_llm_compressor_keeps_recent_by_token_ratio(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        compressor = LLMSummaryCompressor(
            provider=provider,
            keep_recent_ratio=0.3,
            instruction_text="Summarize.",
        )  # type: ignore[arg-type]
        messages = [
            Message(role="user", content="a" * 200),
            Message(role="assistant", content="b" * 200),
            Message(role="user", content="c" * 10),
            Message(role="assistant", content="d" * 10),
            Message(role="user", content="e" * 10),
            Message(role="assistant", content="f" * 10),
        ]

        result = await compressor(messages)

        summary_contexts = provider.last_text_chat_kwargs["contexts"]
        assert summary_contexts[0] == {"role": "user", "content": "a" * 200}
        assert summary_contexts[1] == {"role": "assistant", "content": "b" * 200}
        assert not any(msg.get("content") == "c" * 10 for msg in summary_contexts)
        assert result[-4:] == messages[2:]

    # ==================== Empty and Edge Cases ====================

    @pytest.mark.asyncio
    async def test_process_empty_messages(self):
        """Test processing an empty message list."""
        config = ContextConfig()
        manager = ContextManager(config)

        result = await manager.process([])

        assert result == []

    @pytest.mark.asyncio
    async def test_process_single_message(self):
        """Test processing a single message."""
        config = ContextConfig()
        manager = ContextManager(config)

        messages = [self.create_message("user", "Hello")]
        result = await manager.process(messages)

        assert len(result) == 1
        assert result[0].content == "Hello"

    @pytest.mark.asyncio
    async def test_process_with_no_limits(self):
        """Test processing when no limits are set (no truncation or compression)."""
        config = ContextConfig(max_context_tokens=0)
        manager = ContextManager(config)

        messages = self.create_messages(20)
        result = await manager.process(messages)

        assert len(result) == 20
        assert result == messages

    # ==================== Token-based Compression Tests ====================

    @pytest.mark.asyncio
    async def test_token_compression_not_triggered_below_threshold(self):
        provider = MockProvider()
        manager = ContextManager(
            ContextConfig(max_context_tokens=10000, llm_compress_provider=provider)
        )
        messages = self.create_messages(200)

        assert await manager.process(messages) is messages
        assert provider.last_text_chat_kwargs is None

    @pytest.mark.asyncio
    async def test_token_compression_triggered_above_threshold(self):
        manager = ContextManager(
            ContextConfig(max_context_tokens=100, llm_compress_provider=MockProvider())
        )
        messages = self._rounds_with_tool_chain("latest request")

        result = await manager.process(messages)

        assert result[0] == messages[0]
        assert "Summary of conversation" in result[1].content
        assert result[-1] == messages[-1]

    @pytest.mark.asyncio
    async def test_trusted_usage_triggers_compression_before_provider_call(self):
        config = ContextConfig(
            max_context_tokens=100, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)
        messages = [self.create_message("user", "short")]
        compressed = [self.create_message("user", "compressed")]
        mock_compressor = AsyncMock(return_value=compressed)
        mock_compressor.should_compress = MagicMock(side_effect=[True, False])
        manager.compressor = mock_compressor

        result = await manager.process(messages, trusted_token_usage=83)

        first_check = mock_compressor.should_compress.call_args_list[0]
        assert first_check.args == (messages, 83, 100)
        mock_compressor.assert_awaited_once_with(messages)
        assert result == compressed

    @pytest.mark.asyncio
    @pytest.mark.parametrize("limit", [0, -100])
    async def test_token_compression_with_nonpositive_limit(self, limit):
        provider = MockProvider()
        manager = ContextManager(
            ContextConfig(max_context_tokens=limit, llm_compress_provider=provider)
        )
        messages = self.create_messages(20)

        assert await manager.process(messages) is messages
        assert provider.last_text_chat_kwargs is None

    def _rounds_with_tool_chain(self, latest_request: str) -> list[Message]:
        """System prompt, a long first round, a round with a tool chain, and
        the latest request. One token per character with ``CharTokenCounter``."""
        return [
            self.create_message("system", "s" * 10),
            self.create_message("user", "a" * 300),
            self.create_message("assistant", "b" * 300),
            self.create_message("user", "c" * 50),
            Message(
                role="assistant",
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        function=ToolCall.FunctionBody(name="lookup", arguments="{}"),
                    )
                ],
            ),
            Message(role="tool", content="d" * 100, tool_call_id="call_1"),
            self.create_message("assistant", "e" * 50),
            self.create_message("user", latest_request),
        ]

    @pytest.mark.asyncio
    async def test_failed_summary_propagates_without_changing_history(self):
        provider = FailingProvider()
        config = ContextConfig(
            max_context_tokens=1000,
            llm_compress_provider=provider,  # type: ignore[arg-type]
            custom_token_counter=CharTokenCounter(),
        )
        manager = ContextManager(config)
        messages = self._rounds_with_tool_chain("f" * 20)
        before = [m.model_dump() for m in messages]

        with pytest.raises(RuntimeError, match="summary model unavailable"):
            await manager.process(messages)

        assert provider.last_text_chat_kwargs["request_max_retries"] == 1
        assert [m.model_dump() for m in messages] == before
        assert manager.revision == 0

    @pytest.mark.asyncio
    async def test_oversized_request_keeps_summary_and_internal_notice(self):
        """An oversized current turn must not silently displace the summary."""
        from astrbot.core.agent.message import dump_messages, load_messages

        messages = load_messages(
            dump_messages(self._rounds_with_tool_chain("f" * 1000))
            + [
                {"role": "assistant", "content": "Working"},
                {
                    "role": "user",
                    "content": "Internal notice",
                    "_turn_continuation": True,
                },
            ]
        )
        config = ContextConfig(
            max_context_tokens=1000,
            llm_compress_provider=MockProvider(),
            custom_token_counter=CharTokenCounter(),
        )
        result = await ContextManager(config).process(messages)

        assert result[0] == messages[0]
        assert "Summary of conversation" in result[1].content
        assert result[-3:] == messages[-3:]

    @pytest.mark.asyncio
    async def test_llm_summary_is_requested_once(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = RateLimitedProvider()
        compressor = LLMSummaryCompressor(provider=provider, keep_recent_ratio=0.15)  # type: ignore[arg-type]
        messages = self._rounds_with_tool_chain("f" * 20)

        with pytest.raises(RuntimeError, match="quota exhausted"):
            await compressor(messages)
        assert provider.attempts == 1

    # ==================== Multi-modal Content Tests ====================

    @pytest.mark.asyncio
    async def test_process_messages_with_textpart_content(self):
        """Test processing messages with TextPart content."""
        config = ContextConfig()
        manager = ContextManager(config)

        messages = [
            Message(role="user", content=[TextPart(text="Hello")]),
            Message(role="assistant", content=[TextPart(text="Hi there")]),
        ]

        result = await manager.process(messages)

        assert len(result) == 2
        assert result == messages

    @pytest.mark.asyncio
    async def test_token_counting_with_multimodal_content(self):
        """Test token counting works with multi-modal content."""
        config = ContextConfig(
            max_context_tokens=50, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)

        # Need enough tokens to exceed threshold: 50 * 0.82 = 41 tokens
        # 150 chars * 0.3 = 45 tokens > 41
        messages = [
            Message(role="user", content=[TextPart(text="x" * 150)]),
        ]

        # Should trigger compression due to token count
        tokens = manager.token_counter.count_tokens(messages)
        needs_compression = manager.compressor.should_compress(messages, tokens, 50)

        assert tokens > 0  # Tokens should be counted
        assert needs_compression  # Should trigger compression

    # ==================== Tool Calls Tests ====================

    @pytest.mark.asyncio
    async def test_process_messages_with_tool_calls(self):
        """Test processing messages with tool calls."""
        config = ContextConfig()
        manager = ContextManager(config)

        messages = [
            Message(
                role="assistant",
                content="Let me search for that",
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "search", "arguments": "{}"},
                    }
                ],
            ),
            Message(role="tool", content="Search result", tool_call_id="call_1"),
        ]

        result = await manager.process(messages)

        assert len(result) == 2

    # ==================== Compressor should_compress Tests ====================

    @pytest.mark.asyncio
    async def test_should_compress_empty_messages(self):
        """Test should_compress with empty messages."""
        config = ContextConfig(
            max_context_tokens=100, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)

        # Compressor's should_compress should handle empty gracefully
        needs_compression = manager.compressor.should_compress([], 0, 100)
        assert not needs_compression

    @pytest.mark.asyncio
    async def test_should_compress_below_threshold(self):
        """Test should_compress when below compression threshold."""
        config = ContextConfig(
            max_context_tokens=1000, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)

        messages = [self.create_message("user", "Hello")]
        tokens = manager.token_counter.count_tokens(messages)

        needs_compression = manager.compressor.should_compress(messages, tokens, 1000)
        assert not needs_compression

    @pytest.mark.asyncio
    async def test_should_compress_above_threshold(self):
        """Test should_compress when above compression threshold."""
        config = ContextConfig(
            max_context_tokens=100, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)

        # Create message with many tokens
        messages = [self.create_message("user", "这是测试" * 50)]
        tokens = manager.token_counter.count_tokens(messages)

        needs_compression = manager.compressor.should_compress(messages, tokens, 100)
        # Should need compression if tokens > 82 (0.82 * 100)
        assert needs_compression == (tokens > 82)

    # ==================== Complex Scenarios ====================

    @pytest.mark.asyncio
    async def test_multiple_compression_cycles(self):
        """Test that compression can be triggered multiple times in sequence."""
        config = ContextConfig(
            max_context_tokens=50, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)

        # Process messages multiple times
        messages = self.create_messages(50)

        result1 = await manager.process(messages)
        result2 = await manager.process(result1)
        result3 = await manager.process(result2)

        # Each cycle should maintain or reduce message count
        assert len(result3) <= len(result2) <= len(result1)

    @pytest.mark.asyncio
    async def test_alternating_roles_preserved(self):
        """Test that user/assistant alternation is preserved after processing."""
        config = ContextConfig(
            max_context_tokens=50, llm_compress_provider=MockProvider()
        )
        manager = ContextManager(config)

        messages = self.create_messages(20)
        result = await manager.process(messages)

        # Check that roles still alternate (excluding system messages)
        non_system = [m for m in result if m.role != "system"]
        if len(non_system) >= 2:
            # Should start with user
            assert non_system[0].role == "user"

    # ==================== split_into_rounds Tests ====================

    def test_split_rounds_ensures_user_start(self):
        """Test split_into_rounds preserves user-assistant round boundaries."""
        from astrbot.core.agent.context.round_utils import split_into_rounds

        # First round may begin with system messages; subsequent rounds must start with user
        messages = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "msg1"},
            {"role": "assistant", "content": "msg2"},
            {"role": "user", "content": "msg3"},
            {"role": "assistant", "content": "msg4"},
            {"role": "tool", "content": "tool result"},
            {"role": "user", "content": "msg5"},
        ]

        rounds = split_into_rounds(messages)

        # Subsequent rounds (after the first) must start with user
        for rnd in rounds[1:]:
            assert rnd[0]["role"] == "user"

        assert len(rounds) >= 2

    def test_split_rounds_single_round(self):
        """A single user-assistant pair is one round."""
        from astrbot.core.agent.context.round_utils import split_into_rounds

        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        rounds = split_into_rounds(messages)
        assert len(rounds) == 1
        assert rounds[0][0]["role"] == "user"

    def test_split_rounds_multi_tool(self):
        """Tool calls/results within a round are kept together."""
        from astrbot.core.agent.context.round_utils import split_into_rounds

        messages = [
            {"role": "user", "content": "search"},
            {"role": "assistant", "tool_calls": [{"id": "c1"}]},
            {"role": "tool", "tool_call_id": "c1", "content": "result1"},
            {"role": "tool", "tool_call_id": "c1", "content": "result2"},
            {"role": "assistant", "content": "done"},
        ]
        rounds = split_into_rounds(messages)
        # One round with 5 segments
        assert len(rounds) == 1
        assert len(rounds[0]) == 5

    def test_split_rounds_empty(self):
        """Empty list returns no rounds."""
        from astrbot.core.agent.context.round_utils import split_into_rounds

        rounds = split_into_rounds([])
        assert len(rounds) == 0

    @pytest.mark.parametrize("as_models", [False, True])
    def test_split_rounds_keeps_internal_user_messages_in_current_round(
        self, as_models
    ):
        """Internal notices must not split a user's request from its result."""
        from astrbot.core.agent.context.round_utils import split_into_rounds
        from astrbot.core.agent.message import load_messages

        history = [
            {"role": "user", "content": "Request"},
            {"role": "assistant", "content": "Working"},
            {"role": "user", "content": "Internal notice", "_turn_continuation": True},
            {"role": "assistant", "content": "Done"},
            {"role": "user", "content": "Follow-up"},
        ]
        messages = load_messages(history) if as_models else history

        assert split_into_rounds(messages) == [messages[:4], messages[4:]]

    def test_split_rounds_accepts_message_objects(self):
        """Message objects can be split without converting them to dictionaries."""
        from astrbot.core.agent.context.round_utils import split_into_rounds

        messages = [
            Message(role="system", content="System prompt"),
            Message(role="user", content=[TextPart(text="hello")]),
            Message(role="assistant", content="hi"),
            Message(role="user", content="next"),
        ]

        rounds = split_into_rounds(messages)

        assert len(rounds) == 3
        assert rounds[0][0] is messages[0]
        assert rounds[1][0] is messages[1]
        assert rounds[2][0] is messages[3]

    @pytest.mark.asyncio
    async def test_summary_compressor_reports_media_failure_without_retry(self):
        from astrbot.core.agent.context.compressor import LLMSummaryCompressor

        provider = MockProvider()
        provider.text_chat = AsyncMock(side_effect=TimeoutError("request timed out"))
        img = ImageURLPart(
            image_url=ImageURLPart.ImageURL(url="data:image/png;base64,AA")
        )
        msgs = [
            Message(role="system", content="sys"),
            Message(role="user", content=[TextPart(text="hi"), img]),
            Message(role="assistant", content="done"),
        ]
        with pytest.raises(RuntimeError, match="request timed out"):
            await LLMSummaryCompressor(provider=provider, keep_recent_ratio=0.0)(msgs)
        provider.text_chat.assert_awaited_once()
        assert "image_url" in str(provider.text_chat.await_args.kwargs["contexts"])


@pytest.mark.asyncio
async def test_failed_custom_compressor_cannot_pop_original_messages():
    messages = [Message(role="user", content="latest")]

    class MutatingFailingCompressor:
        calls = 0

        async def __call__(self, msgs):
            self.calls += 1
            msgs.pop()
            raise RuntimeError("boom")

        def should_compress(self, msgs, tokens, max_tokens):
            return tokens > max_tokens

    comp = MutatingFailingCompressor()
    with pytest.raises(RuntimeError, match="boom"):
        await ContextManager(
            ContextConfig(max_context_tokens=50, custom_compressor=comp)
        ).process(messages, trusted_token_usage=100)
    assert comp.calls == 1
    assert messages == [Message(role="user", content="latest")]
