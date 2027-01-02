import asyncio
import base64
import copy
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

# 将项目根目录添加到 sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from astrbot.core.agent.agent import Agent
from astrbot.core.agent.handoff import HandoffTool
from astrbot.core.agent.hooks import BaseAgentRunHooks
from astrbot.core.agent.message import ImageURLPart, Message, TextPart, ThinkPart
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.tool_loop_agent_runner import (
    ToolLoopAgentRunner,
    _contains_legacy_dependencies,
)
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.runner import run_agent
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.exceptions import EmptyModelOutputError
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.provider.entities import LLMResponse, ProviderRequest, TokenUsage
from astrbot.core.provider.provider import Provider


async def next_event(iterator, kind):
    """Consume diagnostics until the requested standard fact is observed."""
    async for event in iterator:
        if event.type == kind:
            return event
    raise AssertionError(f"Missing event: {kind}")


async def collect_events(iterator):
    """Drain a step so execution, cancellation and hooks all settle."""
    return [event async for event in iterator]


class MockProvider(Provider):
    """模拟Provider用于测试"""

    def __init__(self):
        super().__init__({}, {})
        self.call_count = 0
        self.should_call_tools = True
        self.max_calls_before_normal_response = 10

    def get_current_key(self) -> str:
        return "test_key"

    def set_key(self, key: str):
        pass

    async def get_models(self) -> list[str]:
        return ["test_model"]

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1

        # 检查工具是否被禁用
        func_tool = kwargs.get("func_tool")

        # 如果工具被禁用或超过最大调用次数，返回正常响应
        if func_tool is None or self.call_count > self.max_calls_before_normal_response:
            return LLMResponse(
                role="assistant",
                completion_text="这是我的最终回答",
                usage=TokenUsage(input_other=10, output=5),
            )

        # 模拟工具调用响应
        if self.should_call_tools:
            return LLMResponse(
                role="assistant",
                completion_text="我需要使用工具来帮助您",
                tools_call_name=["test_tool"],
                tools_call_args=[{"query": "test"}],
                tools_call_ids=["call_123"],
                usage=TokenUsage(input_other=10, output=5),
            )

        # 默认返回正常响应
        return LLMResponse(
            role="assistant",
            completion_text="这是我的最终回答",
            usage=TokenUsage(input_other=10, output=5),
        )

    async def text_chat_stream(self, **kwargs):
        response = await self.text_chat(**kwargs)
        response.is_chunk = True
        yield response
        response.is_chunk = False
        yield response


class MockToolExecutor:
    """模拟工具执行器"""

    @classmethod
    def execute(cls, tool, run_context, **tool_args):
        async def generator():
            # 模拟工具返回结果，使用正确的类型
            from mcp.types import CallToolResult, TextContent

            result = CallToolResult(
                content=[TextContent(type="text", text="工具执行结果")]
            )
            yield result

        return generator()


class LargeTextToolExecutor:
    """模拟返回超长文本的工具执行器"""

    def __init__(self, text: str):
        self.text = text

    @classmethod
    def from_text(cls, text: str) -> "LargeTextToolExecutor":
        return cls(text)

    def execute(self, tool, run_context, **tool_args):
        async def generator():
            from mcp.types import CallToolResult, TextContent

            result = CallToolResult(content=[TextContent(type="text", text=self.text)])
            yield result

        return generator()


class MockMixedContentToolExecutor:
    """模拟返回图片 + 文本的工具执行器"""

    @classmethod
    def execute(cls, tool, run_context, **tool_args):
        async def generator():
            from mcp.types import CallToolResult, ImageContent, TextContent

            result = CallToolResult(
                content=[
                    ImageContent(
                        type="image",
                        data="dGVzdA==",
                        mimeType="image/png",
                    ),
                    TextContent(type="text", text="直播间标题：新游首发：零~红蝶~"),
                ]
            )
            yield result

        return generator()


class VaryingUsageProvider(MockProvider):
    """Return distinct token usage values for each tool-loop request."""

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        usage = TokenUsage(
            input_other=self.call_count * 100,
            input_cached=self.call_count * 10,
            output=self.call_count,
        )
        if self.call_count == 1:
            return LLMResponse(
                role="assistant",
                tools_call_name=["test_tool"],
                tools_call_args=[{"query": "test"}],
                tools_call_ids=["call_varying_usage"],
                usage=usage,
            )
        return LLMResponse(
            role="assistant",
            completion_text="final",
            usage=usage,
        )


class MissingFinalUsageProvider(VaryingUsageProvider):
    """Omit usage from the final response after reporting an earlier request."""

    async def text_chat(self, **kwargs) -> LLMResponse:
        response = await super().text_chat(**kwargs)
        if self.call_count == 2:
            response.usage = None
        return response


class MockFailingProvider(MockProvider):
    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        raise RuntimeError("primary provider failed")


class MockErrProvider(MockProvider):
    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        return LLMResponse(
            role="err",
            completion_text="primary provider returned error",
        )


class CapturingProvider(MockProvider):
    def __init__(self, modalities: list[str]):
        super().__init__()
        self.provider_config["modalities"] = modalities
        self.received_contexts = []
        self.received_func_tools = []
        self.should_call_tools = False

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        self.received_contexts.append(kwargs.get("contexts"))
        self.received_func_tools.append(kwargs.get("func_tool"))
        return LLMResponse(
            role="assistant",
            completion_text="final",
            usage=TokenUsage(input_other=10, output=5),
        )


class MockEmptyOutputThenSuccessProvider(MockProvider):
    def __init__(self, failures_before_success: int = 1):
        super().__init__()
        self.failures_before_success = failures_before_success

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        if self.call_count <= self.failures_before_success:
            raise EmptyModelOutputError("model returned no usable output")
        return LLMResponse(
            role="assistant",
            completion_text="这是重试后的最终回答",
            usage=TokenUsage(input_other=10, output=5),
        )


class MockAbortableStreamProvider(MockProvider):
    async def text_chat_stream(self, **kwargs):
        abort_signal = kwargs.get("abort_signal")
        yield LLMResponse(
            role="assistant",
            completion_text="partial ",
            is_chunk=True,
            usage=TokenUsage(input_other=5, output=1),
        )
        if abort_signal and abort_signal.is_set():
            yield LLMResponse(
                role="assistant",
                completion_text="partial ",
                is_chunk=False,
            )
            return
        yield LLMResponse(
            role="assistant",
            completion_text="partial final",
            is_chunk=False,
        )


class MockBlockingProvider(MockProvider):
    """Provider that records cancellation while waiting for its first response."""

    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise

    async def text_chat_stream(self, **kwargs):
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        if False:
            yield LLMResponse(role="assistant")


class MockToolCallProvider(MockProvider):
    def __init__(self, tool_name: str, tool_args: dict[str, str] | None = None):
        super().__init__()
        self.tool_name = tool_name
        self.tool_args = tool_args or {}
        self.abort_signal = None

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        self.abort_signal = kwargs.get("abort_signal")
        return LLMResponse(
            role="assistant",
            completion_text="",
            tools_call_name=[self.tool_name],
            tools_call_args=[self.tool_args],
            tools_call_ids=[f"call_{self.tool_name}"],
            usage=TokenUsage(input_other=10, output=5),
        )


class SingleToolThenFinalProvider(MockProvider):
    def __init__(self, tool_name: str, tool_args: dict[str, str] | None = None):
        super().__init__()
        self.tool_name = tool_name
        self.tool_args = tool_args or {}

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        func_tool = kwargs.get("func_tool")
        if func_tool is None or self.call_count > 1:
            return LLMResponse(
                role="assistant",
                completion_text="最终回复",
                usage=TokenUsage(input_other=10, output=5),
            )

        return LLMResponse(
            role="assistant",
            completion_text="",
            tools_call_name=[self.tool_name],
            tools_call_args=[self.tool_args],
            tools_call_ids=["call_large_result"],
            usage=TokenUsage(input_other=10, output=5),
        )


class CapturingToolLoopProvider(MockProvider):
    def __init__(self, tool_name: str):
        super().__init__()
        self.tool_name = tool_name
        self.received_contexts = []

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        self.received_contexts.append(list(kwargs.get("contexts") or []))
        func_tool = kwargs.get("func_tool")
        if func_tool is None or self.call_count > 1:
            return LLMResponse(
                role="assistant",
                completion_text="最终回复",
                usage=TokenUsage(input_other=10, output=5),
            )

        return LLMResponse(
            role="assistant",
            completion_text="",
            tools_call_name=[self.tool_name],
            tools_call_args=[{"query": "test"}],
            tools_call_ids=["call_context_refresh"],
            usage=TokenUsage(input_other=10, output=5),
        )


class SequentialToolProvider(MockProvider):
    def __init__(
        self,
        tool_sequence: list[str],
        tool_args_sequence: list[dict[str, Any]] | None = None,
    ):
        super().__init__()
        self.tool_sequence = tool_sequence
        self.tool_args_sequence = tool_args_sequence

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        func_tool = kwargs.get("func_tool")
        if func_tool is None or self.call_count > len(self.tool_sequence):
            return LLMResponse(
                role="assistant",
                completion_text="这是我的最终回答",
                usage=TokenUsage(input_other=10, output=5),
            )

        tool_name = self.tool_sequence[self.call_count - 1]
        tool_args = (
            self.tool_args_sequence[self.call_count - 1]
            if self.tool_args_sequence is not None
            else {"query": f"step-{self.call_count}"}
        )
        return LLMResponse(
            role="assistant",
            completion_text="",
            tools_call_name=[tool_name],
            tools_call_args=[tool_args],
            tools_call_ids=[f"call_{self.call_count}"],
            usage=TokenUsage(input_other=10, output=5),
        )


class MockHandoffProvider(MockToolCallProvider):
    def __init__(self, handoff_tool_name: str):
        super().__init__(handoff_tool_name, {"input": "delegate this task"})


class MockHooks(BaseAgentRunHooks):
    """模拟钩子函数"""

    def __init__(self):
        self.agent_begin_called = False
        self.agent_done_called = False
        self.llm_response_called = False
        self.tool_start_called = False
        self.tool_end_called = False

    async def on_agent_begin(self, run_context):
        self.agent_begin_called = True

    async def on_tool_start(self, run_context, tool, tool_args):
        self.tool_start_called = True

    async def on_tool_end(self, run_context, tool, tool_args, tool_result):
        self.tool_end_called = True

    async def on_agent_done(self, run_context, llm_response):
        self.agent_done_called = True

    async def on_llm_response(self, run_context, llm_response):
        self.llm_response_called = True


class ClearingAgentBeginHooks(MockHooks):
    async def on_agent_begin(self, run_context):
        self.agent_begin_called = True
        run_context.messages.clear()


class MockEvent:
    def __init__(self, umo: str, sender_id: str):
        self.unified_msg_origin = umo
        self._sender_id = sender_id

    def get_sender_id(self):
        return self._sender_id


class MockAgentContext:
    def __init__(self, event):
        self.event = event


class BlockingSubagentContext:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = False

    async def get_current_chat_provider_id(self, _umo: str) -> str:
        return "provider-id"

    def get_config(self, **_kwargs):
        return {"provider_settings": {}}

    async def tool_loop_agent(self, **_kwargs):
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class BlockingToolState:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = False

    async def handler(self, event, query: str = ""):
        del event, query
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@pytest.fixture
def mock_provider():
    return MockProvider()


@pytest.fixture
def mock_tool_executor():
    return MockToolExecutor()


@pytest.fixture
def mock_hooks():
    return MockHooks()


@pytest.fixture
def tool_set():
    """创建测试用的工具集"""
    tool = FunctionTool(
        name="test_tool",
        description="测试工具",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    return ToolSet(tools=[tool])


@pytest.fixture
def provider_request(tool_set):
    """创建测试用的ProviderRequest"""
    return ProviderRequest(prompt="请帮我查询信息", func_tool=tool_set, contexts=[])


@pytest.fixture
def runner():
    """创建ToolLoopAgentRunner实例"""
    return ToolLoopAgentRunner()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["prompt", "tool"])
@pytest.mark.parametrize("added_tokens", [395, 396])
async def test_compression_counts_only_messages_after_reported_usage(
    runner, provider_request, mock_hooks, source, added_tokens
):
    """A new prompt or tool result can push 15 reported tokens past 82% of 500."""
    text = "x" * ((added_tokens * 10 + 2) // 3)
    provider_request.contexts = [
        {"role": "user", "content": "Earlier task"},
        {"role": "assistant", "content": "Done"},
    ]
    provider_request.conversation = SimpleNamespace(cid="test", token_usage=15)
    if source == "prompt":
        provider_request.prompt = text
        provider_request.func_tool = None
    chat = SingleToolThenFinalProvider("test_tool")
    summary = MockErrProvider()
    await runner.reset(
        provider=chat,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=LargeTextToolExecutor(text),
        agent_hooks=mock_hooks,
        max_context_tokens=500,
        llm_compress_provider=summary,
    )

    if added_tokens == 395:
        await collect_events(runner.step_until_done(3))
        assert summary.call_count == 0
        assert chat.call_count == (1 if source == "prompt" else 2)
    else:
        with pytest.raises(RuntimeError, match="primary provider returned error"):
            await collect_events(runner.step_until_done(3))
        assert summary.call_count == 1
        assert chat.call_count == (0 if source == "prompt" else 1)


@pytest.mark.asyncio
async def test_summary_error_stops_before_chat_and_preserves_context(
    runner, mock_provider, mock_tool_executor, mock_hooks
):
    """A provider error during compression must not fall through to chat."""
    summary = MockErrProvider()
    fallback = MockProvider()
    sink = AsyncMock(return_value=True)
    await runner.reset(
        provider=mock_provider,
        request=ProviderRequest(
            prompt="continue",
            conversation=SimpleNamespace(cid="test", token_usage=None),
            contexts=[
                {"role": "user", "content": "old request" * 100},
                {"role": "assistant", "content": "old reply"},
            ],
        ),
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        max_context_tokens=100,
        llm_compress_provider=summary,
        fallback_providers=[fallback],
        conversation_event_sink=sink,
    )
    before = list(runner.run_context.messages)
    with pytest.raises(RuntimeError, match="primary provider returned error"):
        await collect_events(runner.step_until_done(3))

    assert summary.call_count == 1
    assert mock_provider.call_count == fallback.call_count == 0
    assert runner.run_context.messages == before
    assert runner.run_context.run_end_reason == "error"
    recorded = [call.args[0].data for call in sink.await_args_list]
    assert recorded[-1]["purpose"] == "compaction"
    assert recorded[-1]["status"] == "failed"


@pytest.mark.asyncio
async def test_runner_skips_empty_unsigned_thinking_parts(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Drop empty unsigned ThinkPart while preserving signed thoughts."""
    mock_provider.text_chat = AsyncMock(
        side_effect=[
            LLMResponse(
                role="assistant",
                reasoning_content="",
                tools_call_name=["test_tool"],
                tools_call_args=[{"query": "a"}],
                tools_call_ids=["c1"],
            ),
            LLMResponse(
                role="assistant",
                reasoning_content="",
                reasoning_signature="sig",
                tools_call_name=["test_tool"],
                tools_call_args=[{"query": "b"}],
                tools_call_ids=["c2"],
            ),
            LLMResponse(
                role="assistant", completion_text="Answer", reasoning_content=""
            ),
        ]
    )
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    await collect_events(runner.step_until_done(5))

    assert [
        m.content for m in runner.run_context.messages if m.role == "assistant"
    ] == [
        None,
        [ThinkPart(think="", encrypted="sig")],
        [TextPart(text="Answer")],
    ]


def _make_large_tool_result_text() -> str:
    return "x" * 100000


@pytest.mark.asyncio
async def test_max_step_limit_functionality(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """测试最大步数限制功能"""

    # 设置模拟provider，让它总是返回工具调用
    mock_provider.should_call_tools = True
    mock_provider.max_calls_before_normal_response = (
        100  # 设置一个很大的值，确保不会自然结束
    )

    # 初始化runner
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # 设置较小的最大步数来测试限制功能
    max_steps = 3

    # 收集所有响应
    responses = []
    async for response in runner.step_until_done(max_steps):
        responses.append(response)

    # 验证结果
    assert runner.done(), "代理应该在达到最大步数后完成"

    # 验证工具被禁用（这是最重要的验证点）
    assert runner.req.func_tool is None, "达到最大步数后工具应该被禁用"

    # 验证有最终响应
    final_responses = [r for r in responses if r.type == "message.completed"]
    assert len(final_responses) > 0, "应该有最终的LLM响应"

    # 验证最后一条消息是assistant的最终回答
    last_message = runner.run_context.messages[-1]
    assert last_message.role == "assistant", "最后一条消息应该是assistant的最终回答"


@pytest.mark.asyncio
async def test_max_step_final_request_includes_limit_prompt(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """The forced final step must use contexts recomputed after max-step prompt."""
    provider = CapturingToolLoopProvider("test_tool")

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async def snapshot_context_manager(messages, trusted_token_usage=0):
        return list(messages)

    runner.request_context_manager.process = snapshot_context_manager

    async for _ in runner.step_until_done(1):
        pass

    assert provider.call_count == 2
    final_contexts = provider.received_contexts[-1]
    assert final_contexts[-1].role == "user"
    assert final_contexts[-1].content == runner.MAX_STEPS_REACHED_PROMPT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("structured", "block", "is_error"),
    [
        (None, None, False),
        ({"total": 3}, None, False),
        ({}, None, False),
        (None, "no_yield", False),
        (None, "text", False),
        ({"total": 3}, "text", False),
        (None, "resource", False),
        (None, "audio", False),
        ({"count": 0}, "text", True),
    ],
)
async def test_tool_loop_next_request_includes_tool_result(
    runner: ToolLoopAgentRunner,
    provider_request: ProviderRequest,
    mock_tool_executor: Any,
    mock_hooks: MockHooks,
    structured: dict[str, int] | None,
    block: str | None,
    is_error: bool,
) -> None:
    """Tool-loop provider contexts keep the result and its call ID."""
    provider = CapturingToolLoopProvider("test_tool")
    if structured is not None or block is not None:
        from collections.abc import AsyncIterator

        from mcp.types import (
            AudioContent,
            CallToolResult,
            EmbeddedResource,
            TextContent,
            TextResourceContents,
        )

        class ResultExecutor:
            async def execute(self, **kwargs: Any) -> AsyncIterator[CallToolResult]:
                if block == "no_yield":
                    return
                content = []
                if block == "text":
                    content.append(TextContent(type="text", text=""))
                elif block == "resource":
                    content.append(
                        EmbeddedResource(
                            type="resource",
                            resource=TextResourceContents(
                                uri="file:///result.txt", text=""
                            ),
                        )
                    )
                elif block == "audio":
                    content.append(
                        AudioContent(type="audio", data="AA==", mimeType="audio/wav")
                    )
                yield CallToolResult(
                    content=content,
                    structuredContent=structured,
                    isError=is_error,
                )

        mock_tool_executor = ResultExecutor()

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async def snapshot_context_manager(messages, trusted_token_usage=0):
        return list(messages)

    runner.request_context_manager.process = snapshot_context_manager

    async for _ in runner.step_until_done(3):
        pass

    assert provider.call_count == 2
    second_contexts = provider.received_contexts[1]
    tool_messages = [msg for msg in second_contexts if msg.role == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0].tool_call_id == "call_context_refresh"
    if is_error:
        notice, data = tool_messages[0].content.split("\n", 1)
        assert "failed" in notice
        assert json.loads(data) == structured
    elif block is not None and structured is None:
        assert tool_messages[0].content == "The tool returned no content."
    elif structured is None:
        assert tool_messages[0].content == "工具执行结果"
    else:
        assert json.loads(tool_messages[0].content) == structured


@pytest.mark.asyncio
async def test_normal_completion_without_max_step(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """测试正常完成（不触发最大步数限制）"""

    # 设置模拟provider，让它在第2次调用时返回正常响应
    mock_provider.should_call_tools = True
    mock_provider.max_calls_before_normal_response = 2

    # 初始化runner
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # 设置足够大的最大步数
    max_steps = 10

    # 收集所有响应
    responses = []
    async for response in runner.step_until_done(max_steps):
        responses.append(response)

    # 验证结果
    assert runner.done(), "代理应该正常完成"

    # 验证没有触发最大步数限制 - 通过检查provider调用次数
    # mock_provider在第2次调用后返回正常响应，所以不应该达到max_steps(10)
    assert mock_provider.call_count < max_steps, (
        f"正常完成时调用次数({mock_provider.call_count})应该小于最大步数({max_steps})"
    )

    # 验证没有最大步数警告消息（注意：实际注入的是user角色的消息）
    user_messages = [m for m in runner.run_context.messages if m.role == "user"]
    max_step_messages = [
        m for m in user_messages if "工具调用次数已达到上限" in m.content
    ]
    assert len(max_step_messages) == 0, "正常完成时不应该有步数限制消息"

    # 验证工具仍然可用（没有被禁用）
    assert runner.req.func_tool is not None, "正常完成时工具不应该被禁用"


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stats_separate_latest_context_from_cumulative_usage(
    runner, provider_request, mock_tool_executor, mock_hooks, streaming
):
    """Context occupancy uses the latest input while usage remains cumulative."""
    provider = VaryingUsageProvider()
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
    )

    async for _ in runner.step_until_done(3):
        pass

    assert provider.call_count == 2
    assert runner.stats.token_usage == TokenUsage(
        input_other=300,
        input_cached=30,
        output=3,
    )
    assert runner.stats.current_context_tokens == 220
    assert runner.stats.to_dict()["current_context_tokens"] == 220


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stats_emit_update_after_each_completed_llm_request(
    runner, provider_request, mock_tool_executor, mock_hooks, streaming
):
    """Emit one stats update for every completed LLM request."""
    provider = VaryingUsageProvider()
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
    )

    responses = [response async for response in runner.step_until_done(3)]
    requests = [
        response for response in responses if response.type == "request.finished"
    ]
    assert provider.call_count == 2
    assert len(requests) == 2
    assert [event.usage.input_tokens for event in requests] == [110, 220]
    assert [event.usage.cached_input_tokens for event in requests] == [10, 20]
    runner.stats.token_usage.input_other = 999
    assert requests[0].usage.input_tokens == 110
    assert responses.index(requests[0]) < next(
        index for index, event in enumerate(responses) if event.type == "tool.started"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stats_clear_current_context_when_latest_usage_is_missing(
    runner, provider_request, mock_tool_executor, mock_hooks, streaming
):
    """Do not expose stale context occupancy when the latest usage is unknown."""
    provider = MissingFinalUsageProvider()
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
    )

    async for _ in runner.step_until_done(3):
        pass

    assert runner.stats.token_usage == TokenUsage(
        input_other=100,
        input_cached=10,
        output=1,
    )
    assert runner.stats.current_context_tokens == 0
    assert runner.stats.to_dict()["current_context_tokens"] == 0


@pytest.mark.asyncio
async def test_max_step_with_streaming(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """测试流式响应下的最大步数限制"""

    # 设置模拟provider
    mock_provider.should_call_tools = True
    mock_provider.max_calls_before_normal_response = 100

    # 初始化runner，启用流式响应
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=True,
    )

    # 设置较小的最大步数
    max_steps = 2

    # 收集所有响应
    responses = []
    async for response in runner.step_until_done(max_steps):
        responses.append(response)

    # 验证结果
    assert runner.done(), "代理应该在达到最大步数后完成"

    # 验证有流式响应
    streaming_responses = [r for r in responses if r.type == "text.delta"]
    assert len(streaming_responses) > 0, "应该有流式响应"

    # 验证工具被禁用
    assert runner.req.func_tool is None, "达到最大步数后工具应该被禁用"

    # 验证最后一条消息是assistant的最终回答
    last_message = runner.run_context.messages[-1]
    assert last_message.role == "assistant", "最后一条消息应该是assistant的最终回答"


@pytest.mark.asyncio
async def test_empty_messages_after_on_agent_begin_skip_provider(
    runner, mock_provider, provider_request, mock_tool_executor
):
    """An agent hook clearing the context must terminate before provider dispatch."""
    hooks = ClearingAgentBeginHooks()

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
        streaming=False,
    )

    responses = [response async for response in runner.step_until_done(2)]

    assert mock_provider.call_count == 0
    assert runner.done()
    assert not runner.was_aborted()
    assert runner.run_context.messages == []
    assert responses == []
    final_response = runner.get_final_llm_resp()
    assert final_response is not None
    assert final_response.role == "err"
    assert final_response.completion_text == "No messages remain for the LLM request."


@pytest.mark.asyncio
async def test_empty_request_after_on_llm_request_skip_provider(
    runner, mock_provider, mock_tool_executor, mock_hooks
):
    """An empty request left by on_llm_request uses the same dispatch guard."""
    await runner.reset(
        provider=mock_provider,
        request=ProviderRequest(),
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    responses = [response async for response in runner.step_until_done(2)]

    assert mock_provider.call_count == 0
    assert runner.done()
    assert not runner.was_aborted()
    assert runner.run_context.messages == []
    assert responses == []
    final_response = runner.get_final_llm_resp()
    assert final_response is not None
    assert final_response.role == "err"
    assert final_response.completion_text == "No messages remain for the LLM request."


@pytest.mark.asyncio
async def test_hooks_called_with_max_step(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """测试达到最大步数时钩子函数是否被正确调用"""

    # 设置模拟provider
    mock_provider.should_call_tools = True
    mock_provider.max_calls_before_normal_response = 100

    # 初始化runner
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # 设置较小的最大步数
    max_steps = 2

    # 执行步骤
    async for response in runner.step_until_done(max_steps):
        pass

    # 验证钩子函数被调用
    assert mock_hooks.agent_begin_called, "on_agent_begin应该被调用"
    assert mock_hooks.agent_done_called, "on_agent_done应该被调用"
    assert mock_hooks.tool_start_called, "on_tool_start应该被调用"
    assert mock_hooks.tool_end_called, "on_tool_end应该被调用"


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3", "gemini-helium"])
async def test_gemini_parallel_tool_responses_own_their_images(
    model, runner, provider_request, mock_provider, mock_hooks, tmp_path, monkeypatch
):
    from base64 import b64encode
    from io import BytesIO

    from google.genai import types
    from mcp.types import CallToolResult, ImageContent
    from PIL import Image

    from astrbot.core.agent.tool_image_cache import tool_image_cache
    from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI

    monkeypatch.setattr(tool_image_cache, "_cache_dir", str(tmp_path))
    colors = ("red", "blue")
    images = {}

    async def execute(tool, run_context, query):
        output = BytesIO()
        Image.new("RGB", (1, 1), query).save(output, format="PNG")
        images[query] = output.getvalue()
        image = ImageContent(
            type="image", mimeType="image/png", data=b64encode(images[query]).decode()
        )
        yield CallToolResult(content=[image])

    gemini = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    calls = [
        types.Part.from_function_call(name="test_tool", args={"query": color})
        for color in colors
    ]
    reply = LLMResponse(role="assistant")
    gemini._process_content_parts(
        types.Candidate(content=types.ModelContent(parts=calls)), reply
    )
    mock_provider.text_chat = AsyncMock(return_value=reply)
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=SimpleNamespace(execute=execute),
        agent_hooks=mock_hooks,
    )
    await collect_events(runner.step())

    history = gemini._ensure_message_to_dicts(runner.run_context.messages)
    contents = await gemini._prepare_conversation({"model": model, "messages": history})
    parts = contents[-1].parts
    responses = [p.function_response for p in parts if p.function_response]
    for color, response in zip(colors, responses, strict=True):
        (attachment,) = response.parts
        assert attachment.inline_data.mime_type == "image/png"
        assert attachment.inline_data.data == images[color]
    assert all(p.inline_data is None for p in parts)


@pytest.mark.asyncio
async def test_tool_result_includes_all_calltoolresult_content(
    runner, mock_provider, provider_request, mock_hooks, monkeypatch
):
    """工具返回多个 content 项时，tool result 应包含全部内容。"""

    from astrbot.core.agent.tool_image_cache import tool_image_cache

    mock_provider.should_call_tools = True
    mock_provider.max_calls_before_normal_response = 1

    saved_images = []

    def fake_save_image(
        base64_data, tool_call_id, tool_name, index=0, mime_type="image/png"
    ):
        saved_images.append(
            {
                "base64_data": base64_data,
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "index": index,
                "mime_type": mime_type,
            }
        )
        return SimpleNamespace(
            file_path=f"/tmp/{tool_call_id}_{index}.png", mime_type=mime_type
        )

    monkeypatch.setattr(tool_image_cache, "save_image", fake_save_image)

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=MockMixedContentToolExecutor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(3):
        pass

    tool_messages = [
        m for m in runner.run_context.messages if getattr(m, "role", None) == "tool"
    ]
    assert len(tool_messages) == 1

    content = str(tool_messages[0].content)
    assert "Image returned and cached at path='/tmp/call_123_0.png'." in content
    assert "直播间标题：新游首发：零~红蝶~" in content
    assert saved_images == [
        {
            "base64_data": "dGVzdA==",
            "tool_call_id": "call_123",
            "tool_name": "test_tool",
            "index": 0,
            "mime_type": "image/png",
        }
    ]


@pytest.mark.asyncio
async def test_runner_replaces_runtime_image_context_before_provider_call(
    runner, provider_request, mock_hooks
):
    provider = CapturingProvider(modalities=["tool_use"])

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=MockToolExecutor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    runner.run_context.messages.append(
        Message(
            role="user",
            content=[
                TextPart(text="Review this image"),
                ImageURLPart(
                    image_url=ImageURLPart.ImageURL(
                        url="data:image/png;base64,dGVzdA=="
                    )
                ),
            ],
        )
    )

    async for _ in runner.step_until_done(1):
        pass

    assert provider.received_contexts
    sent_context = provider.received_contexts[0]
    assert sent_context[-1]["content"] == [
        {"type": "text", "text": "Review this image"},
        {"type": "text", "text": "[Image]"},
    ]
    assert len(runner.run_context.messages[-2].content) == 2


@pytest.mark.asyncio
async def test_runner_builds_placeholder_for_unsupported_request_image(
    runner, mock_hooks, tool_set
):
    provider = CapturingProvider(modalities=["tool_use"])
    request = ProviderRequest(
        prompt="Describe it",
        image_urls=["/path/that/should/not/be/read.jpg"],
        func_tool=tool_set,
        contexts=[],
    )

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(context=None),
        tool_executor=MockToolExecutor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(1):
        pass

    sent_context = provider.received_contexts[0]
    assert sent_context[-1]["content"] == [
        {"type": "text", "text": "Describe it"},
        {"type": "text", "text": "[Image]"},
    ]


@pytest.mark.asyncio
async def test_runner_clears_tools_for_provider_without_tool_use(
    runner, provider_request, mock_hooks, mock_tool_executor
):
    provider = CapturingProvider(modalities=["text"])

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(1):
        pass

    assert provider.received_func_tools == [None]


@pytest.mark.asyncio
async def test_same_tool_consecutive_results_include_escalating_guidance(
    runner, mock_tool_executor, mock_hooks
):
    runner_cls = type(runner)
    total_calls = runner_cls.REPEATED_TOOL_NOTICE_L3_THRESHOLD
    provider = SequentialToolProvider(
        ["test_tool"] * total_calls,
        [{"query": "same"}] * total_calls,
    )
    tool = FunctionTool(
        name="test_tool",
        description="测试工具",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    request = ProviderRequest(
        prompt="请连续执行工具",
        func_tool=ToolSet(tools=[tool]),
        contexts=[],
    )

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(total_calls + 1):
        pass

    tool_messages = [
        m for m in runner.run_context.messages if getattr(m, "role", None) == "tool"
    ]
    assert len(tool_messages) == total_calls

    tool_contents = [str(message.content) for message in tool_messages]
    level_1_notice = runner_cls.REPEATED_TOOL_NOTICE_L1_TEMPLATE.format(
        tool_name="test_tool",
        streak=runner_cls.REPEATED_TOOL_NOTICE_L1_THRESHOLD,
    )
    level_2_notice = runner_cls.REPEATED_TOOL_NOTICE_L2_TEMPLATE.format(
        tool_name="test_tool",
        streak=runner_cls.REPEATED_TOOL_NOTICE_L2_THRESHOLD,
    )
    level_3_notice = runner_cls.REPEATED_TOOL_NOTICE_L3_TEMPLATE.format(
        tool_name="test_tool",
        streak=runner_cls.REPEATED_TOOL_NOTICE_L3_THRESHOLD,
    )

    for streak, content in enumerate(tool_contents, start=1):
        if streak < runner_cls.REPEATED_TOOL_NOTICE_L1_THRESHOLD:
            assert level_1_notice not in content
            assert level_2_notice not in content
            assert level_3_notice not in content
        elif streak < runner_cls.REPEATED_TOOL_NOTICE_L2_THRESHOLD:
            assert level_1_notice in content
            assert level_2_notice not in content
            assert level_3_notice not in content
        elif streak < runner_cls.REPEATED_TOOL_NOTICE_L3_THRESHOLD:
            assert level_1_notice not in content
            assert level_2_notice in content
            assert level_3_notice not in content
        else:
            assert level_1_notice not in content
            assert level_2_notice not in content
            assert level_3_notice in content


@pytest.mark.asyncio
async def test_tool_streak_counts_omitted_and_empty_optional_strings_together(
    runner, mock_tool_executor, mock_hooks
):
    tool = FunctionTool(
        name="lookup",
        description="Look up a target.",
        parameters={
            "type": "object",
            "properties": {
                "alias": {"allOf": [{"$ref": "#/$defs/text"}]},
                "mode": {"type": "string", "enum": ["", "auto"]},
            },
            "$defs": {"text": {"type": "string"}},
        },
    )
    threshold = runner.REPEATED_TOOL_NOTICE_L1_THRESHOLD
    calls = [{"alias": ""} if i % 2 == 0 else {} for i in range(threshold)]
    # An explicit empty mode changes the call and must reset the streak.
    calls.append({"mode": ""})
    await runner.reset(
        provider=SequentialToolProvider([tool.name] * len(calls), calls),
        request=ProviderRequest(prompt="lookup", func_tool=ToolSet([tool])),
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
    )

    events = await collect_events(runner.step_until_done(len(calls) + 1))

    started = [event.arguments for event in events if event.type == "tool.started"]
    assert started == [{}] * threshold + [{"mode": ""}]
    results = [m for m in runner.run_context.messages if m.role == "tool"]
    assert len(results) == len(calls)
    assert [
        i for i, m in enumerate(results, 1) if "[SYSTEM NOTICE]" in str(m.content)
    ] == [threshold]


@pytest.mark.asyncio
async def test_same_tool_with_different_args_does_not_include_repeated_guidance(
    runner, mock_tool_executor, mock_hooks
):
    runner_cls = type(runner)
    total_calls = runner_cls.REPEATED_TOOL_NOTICE_L3_THRESHOLD
    provider = SequentialToolProvider(["test_tool"] * total_calls)
    tool = FunctionTool(
        name="test_tool",
        description="测试工具",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    request = ProviderRequest(
        prompt="使用不同参数连续执行工具",
        func_tool=ToolSet(tools=[tool]),
        contexts=[],
    )

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(total_calls + 1):
        pass

    tool_messages = [
        m for m in runner.run_context.messages if getattr(m, "role", None) == "tool"
    ]
    assert len(tool_messages) == total_calls
    assert all(
        "[SYSTEM NOTICE]" not in str(message.content) for message in tool_messages
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("other_active", [True, False])
async def test_same_tool_streak_resets_after_switching_tools(
    runner, mock_tool_executor, mock_hooks, other_active
):
    runner_cls = type(runner)
    repeated_after_reset = runner_cls.REPEATED_TOOL_NOTICE_L1_THRESHOLD
    provider = SequentialToolProvider(
        ["test_tool", "other_tool", *(["test_tool"] * repeated_after_reset)],
        [{"query": "same"}] * (repeated_after_reset + 2),
    )
    tool_a = FunctionTool(
        name="test_tool",
        description="测试工具 A",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    tool_b = FunctionTool(
        name="other_tool",
        description="测试工具 B",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
        active=other_active,
    )
    request = ProviderRequest(
        prompt="切换工具后再重复",
        func_tool=ToolSet(tools=[tool_a, tool_b]),
        contexts=[],
    )

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(repeated_after_reset + 3):
        pass

    tool_messages = [
        m for m in runner.run_context.messages if getattr(m, "role", None) == "tool"
    ]
    assert len(tool_messages) == repeated_after_reset + 2

    tool_contents = [str(message.content) for message in tool_messages]
    level_1_notice = runner_cls.REPEATED_TOOL_NOTICE_L1_TEMPLATE.format(
        tool_name="test_tool",
        streak=runner_cls.REPEATED_TOOL_NOTICE_L1_THRESHOLD,
    )
    level_2_notice = runner_cls.REPEATED_TOOL_NOTICE_L2_TEMPLATE.format(
        tool_name="test_tool",
        streak=runner_cls.REPEATED_TOOL_NOTICE_L2_THRESHOLD,
    )

    assert level_1_notice not in tool_contents[0]
    assert level_1_notice not in tool_contents[1]
    assert level_2_notice not in tool_contents[0]
    assert level_2_notice not in tool_contents[1]

    repeated_contents = tool_contents[2:]
    for streak_after_reset, content in enumerate(repeated_contents, start=1):
        if streak_after_reset < runner_cls.REPEATED_TOOL_NOTICE_L1_THRESHOLD:
            assert level_1_notice not in content
            assert level_2_notice not in content
        elif streak_after_reset < runner_cls.REPEATED_TOOL_NOTICE_L2_THRESHOLD:
            assert level_1_notice in content
            assert level_2_notice not in content
        else:
            assert level_1_notice not in content
            assert level_2_notice in content


@pytest.mark.asyncio
async def test_fallback_provider_used_when_primary_raises(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    primary_provider = MockFailingProvider()
    fallback_provider = MockProvider()
    fallback_provider.should_call_tools = False

    await runner.reset(
        provider=primary_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        fallback_providers=[fallback_provider],
    )

    async for _ in runner.step_until_done(5):
        pass

    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.role == "assistant"
    assert final_resp.completion_text == "这是我的最终回答"
    assert primary_provider.call_count == 1
    assert fallback_provider.call_count == 1


@pytest.mark.asyncio
async def test_fallback_skips_oversized_and_preserves_primary_error(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    primary = MockFailingProvider()
    primary.provider_config.update(
        {"id": "primary-1m", "max_context_tokens": 1_000_000}
    )
    primary.model_name = "gpt-6.3-astra"
    fb_small = MockProvider()
    fb_small.provider_config.update({"id": "fb-small"})
    fb_err = MockErrProvider()
    fb_err.provider_config.update({"id": "fb-err", "max_context_tokens": 1_000_000})
    provider_request.conversation = SimpleNamespace(cid="conv-1", token_usage=722_874)

    await runner.reset(
        provider=primary,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        fallback_providers=[fb_small, fb_err],
        fallback_context_limits={"fb-small": 163_840},
    )
    async for _ in runner.step_until_done(5):
        pass

    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None and final_resp.role == "err"
    assert "primary-1m (gpt-6.3-astra)" in final_resp.completion_text
    assert "RuntimeError: primary provider failed" in final_resp.completion_text
    assert "1 fallback(s) skipped due to context limit" in final_resp.completion_text
    assert fb_small.call_count == 0 and fb_err.call_count == 1
    assert runner.provider is primary


@pytest.mark.asyncio
async def test_fallback_skips_oversized_and_uses_fitting_provider(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    primary = MockFailingProvider()
    primary.provider_config.update(
        {"id": "primary-1m", "max_context_tokens": 1_000_000}
    )
    fb_small = MockProvider()
    fb_small.provider_config.update({"id": "fb-small", "max_context_tokens": 163_840})
    fb_large = MockProvider()
    fb_large.provider_config.update({"id": "fb-1m", "max_context_tokens": 1_000_000})
    fb_small.should_call_tools = fb_large.should_call_tools = False
    provider_request.conversation = SimpleNamespace(cid="conv-2", token_usage=722_874)

    await runner.reset(
        provider=primary,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        fallback_providers=[fb_small, fb_large],
    )
    async for _ in runner.step_until_done(5):
        pass

    assert runner.get_final_llm_resp().role == "assistant"
    assert fb_small.call_count == 0 and fb_large.call_count == 1


@pytest.mark.asyncio
async def test_fallback_provider_used_when_primary_returns_err(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    primary_provider = MockErrProvider()
    fallback_provider = MockProvider()
    fallback_provider.should_call_tools = False

    await runner.reset(
        provider=primary_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        fallback_providers=[fallback_provider],
    )

    async for _ in runner.step_until_done(5):
        pass

    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.role == "assistant"
    assert final_resp.completion_text == "这是我的最终回答"
    assert primary_provider.call_count == 1
    assert fallback_provider.call_count == 1


@pytest.mark.asyncio
async def test_empty_output_is_retried_before_succeeding(
    runner, provider_request, mock_tool_executor, mock_hooks, monkeypatch
):
    monkeypatch.setattr(runner, "EMPTY_OUTPUT_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(runner, "EMPTY_OUTPUT_RETRY_WAIT_MAX_S", 0)

    provider = MockEmptyOutputThenSuccessProvider(failures_before_success=1)
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    async for _ in runner.step_until_done(5):
        pass

    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.role == "assistant"
    assert final_resp.completion_text == "这是重试后的最终回答"
    assert provider.call_count == 2


@pytest.mark.asyncio
async def test_empty_output_retries_exhausted_then_uses_fallback_provider(
    runner, provider_request, mock_tool_executor, mock_hooks, monkeypatch
):
    monkeypatch.setattr(runner, "EMPTY_OUTPUT_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(runner, "EMPTY_OUTPUT_RETRY_WAIT_MAX_S", 0)

    primary_provider = MockEmptyOutputThenSuccessProvider(
        failures_before_success=runner.EMPTY_OUTPUT_RETRY_ATTEMPTS
    )
    fallback_provider = MockProvider()
    fallback_provider.should_call_tools = False

    await runner.reset(
        provider=primary_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        fallback_providers=[fallback_provider],
    )

    async for _ in runner.step_until_done(5):
        pass

    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.role == "assistant"
    assert final_resp.completion_text == "这是我的最终回答"
    assert primary_provider.call_count == runner.EMPTY_OUTPUT_RETRY_ATTEMPTS
    assert fallback_provider.call_count == 1


@pytest.mark.asyncio
async def test_stop_signal_returns_aborted_and_discards_partial_message(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    provider = MockAbortableStreamProvider()
    sink = AsyncMock(return_value=True)

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=True,
        conversation_event_sink=sink,
    )

    step_iter = runner.step()
    first_resp = await next_event(step_iter, "text.delta")
    assert first_resp.type == "text.delta"

    runner.request_stop()

    rest_responses = []
    async for response in step_iter:
        rest_responses.append(response)

    assert any(
        resp.type == "message.completed" and resp.status == "cancelled"
        for resp in rest_responses
    )
    assert runner.was_aborted() is True

    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.role == "assistant"
    assert final_resp.completion_text == runner.USER_INTERRUPTION_MESSAGE
    assert [message.role for message in runner.run_context.messages[-2:]] == [
        "user",
        "assistant",
    ]
    assert runner.run_context.messages[-2].content == [
        TextPart(text=runner.USER_INTERRUPTION_REQUEST)
    ]
    assert runner.run_context.messages[-1].content == [
        TextPart(text=runner.USER_INTERRUPTION_MESSAGE)
    ]
    assert all(
        message.content != [TextPart(text="partial ")]
        for message in runner.run_context.messages
    )

    cancelled = [
        call.args[0]
        for call in sink.await_args_list
        if call.args[0].type == "message.appended"
    ]
    assert len(cancelled) == 1
    assert cancelled[0].data["status"] == "cancelled"
    assert cancelled[0].data["usage"]["output_tokens"] == 1
    assert cancelled[0].data["message"]["_no_save"] is True
    assert cancelled[0].data["message"]["content"][0]["text"] == "partial "


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_stop_cancels_provider_before_first_response(
    streaming,
    runner,
    provider_request,
    mock_tool_executor,
    mock_hooks,
):
    """Stop must cancel blocked streaming and non-streaming Provider requests."""
    provider = MockBlockingProvider()
    sink = AsyncMock(return_value=True)
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
        conversation_event_sink=sink,
    )

    step_iter = runner.step()
    pending_response = asyncio.create_task(collect_events(step_iter))
    await asyncio.wait_for(provider.started.wait(), timeout=1)

    runner.request_stop()

    response = await asyncio.wait_for(pending_response, timeout=1)
    assert any(
        event.type == "request.finished" and event.status == "cancelled"
        for event in response
    )
    await asyncio.wait_for(provider.cancelled.wait(), timeout=1)
    assert runner.was_aborted() is True
    assert runner.done() is True
    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.completion_text == runner.USER_INTERRUPTION_MESSAGE
    assert [message.role for message in runner.run_context.messages[-2:]] == [
        "user",
        "assistant",
    ]
    assert runner.run_context.messages[-2].content == [
        TextPart(text=runner.USER_INTERRUPTION_REQUEST)
    ]
    assert runner.run_context.messages[-1].content == [
        TextPart(text=runner.USER_INTERRUPTION_MESSAGE)
    ]

    with pytest.raises(StopAsyncIteration):
        await step_iter.__anext__()

    cancelled = [
        call.args[0]
        for call in sink.await_args_list
        if call.args[0].type == "message.appended"
    ]
    assert len(cancelled) == 1
    assert cancelled[0].data["status"] == "cancelled"
    assert cancelled[0].data["message"]["_no_save"] is True
    assert "usage" not in cancelled[0].data


@pytest.mark.asyncio
async def test_stop_interrupts_pending_subagent_handoff(mock_hooks, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.AstrAgentContext",
        SimpleNamespace,
    )
    subagent_context = BlockingSubagentContext()
    event = MockEvent("webchat:FriendMessage:webchat!user!session", "user")
    handoff_tool = HandoffTool(
        Agent(name="subagent", instructions="subagent-instructions", tools=[]),
        tool_description="Delegate tasks to the subagent.",
    )
    provider = MockHandoffProvider(handoff_tool.name)
    request = ProviderRequest(
        prompt="delegate",
        func_tool=ToolSet(tools=[handoff_tool]),
        contexts=[],
    )
    runner = ToolLoopAgentRunner()

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(
            context=SimpleNamespace(event=event, context=subagent_context)
        ),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=mock_hooks,
        streaming=False,
    )

    step_iter = runner.step()
    first_resp = await next_event(step_iter, "tool.started")
    assert first_resp.type == "tool.started"
    assert provider.abort_signal is not None
    assert provider.abort_signal.is_set() is False

    pending_resp = asyncio.create_task(collect_events(step_iter))
    await asyncio.wait_for(subagent_context.started.wait(), timeout=5)

    runner.request_stop()
    assert provider.abort_signal.is_set() is True

    aborted_resp = await asyncio.wait_for(pending_resp, timeout=1)
    assert any(
        event.type == "tool.finished" and event.status == "cancelled"
        for event in aborted_resp
    )
    assert runner.was_aborted() is True
    assert subagent_context.cancelled is True
    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.completion_text == runner.USER_INTERRUPTION_MESSAGE
    assert [message.role for message in runner.run_context.messages[-2:]] == [
        "user",
        "assistant",
    ]

    with pytest.raises(StopAsyncIteration):
        await step_iter.__anext__()


@pytest.mark.asyncio
async def test_stop_interrupts_pending_regular_tool(mock_hooks):
    tool_state = BlockingToolState()
    event = MockEvent("webchat:FriendMessage:webchat!user!session", "user")
    tool = FunctionTool(
        name="long_tool",
        description="A long-running test tool",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=tool_state.handler,
    )
    provider = MockToolCallProvider(tool.name, {"query": "slow"})
    request = ProviderRequest(
        prompt="run a slow tool",
        func_tool=ToolSet(tools=[tool]),
        contexts=[],
    )
    runner = ToolLoopAgentRunner()

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(
            context=SimpleNamespace(event=event, context=SimpleNamespace())
        ),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=mock_hooks,
        streaming=False,
    )

    step_iter = runner.step()
    first_resp = await next_event(step_iter, "tool.started")
    assert first_resp.type == "tool.started"
    assert provider.abort_signal is not None
    assert provider.abort_signal.is_set() is False

    pending_resp = asyncio.create_task(collect_events(step_iter))
    await asyncio.wait_for(tool_state.started.wait(), timeout=5)

    runner.request_stop()
    assert provider.abort_signal.is_set() is True

    aborted_resp = await asyncio.wait_for(pending_resp, timeout=5)
    assert any(
        event.type == "tool.finished" and event.status == "cancelled"
        for event in aborted_resp
    )
    assert runner.was_aborted() is True
    assert tool_state.cancelled is True
    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.completion_text == runner.USER_INTERRUPTION_MESSAGE
    assert [message.role for message in runner.run_context.messages[-2:]] == [
        "user",
        "assistant",
    ]

    with pytest.raises(StopAsyncIteration):
        await step_iter.__anext__()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_count", [1, 2])
async def test_steering_appends_user_messages_after_all_tool_results(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks, tool_count
):
    mock_event = MockEvent("test:FriendMessage:follow_up", "u1")
    run_context = ContextWrapper(context=MockAgentContext(mock_event))

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=run_context,
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    mock_provider.text_chat = AsyncMock(
        return_value=LLMResponse(
            role="assistant",
            tools_call_name=["test_tool"] * tool_count,
            tools_call_args=[{"query": "test"}] * tool_count,
            tools_call_ids=[f"call_{index}" for index in range(tool_count)],
        )
    )
    tickets = []
    async for event in runner.step():
        if event.type == "tool.started" and not tickets:
            tickets = [
                runner.follow_up(message_text="follow up 1"),
                runner.follow_up(message_text="follow up 2"),
            ]
    ticket1, ticket2 = tickets
    assert ticket1 is not None
    assert ticket2 is not None

    assert provider_request.tool_calls_result is not None
    assert isinstance(provider_request.tool_calls_result, list)
    assert provider_request.tool_calls_result
    results = provider_request.tool_calls_result[0].tool_calls_result
    assert [result.content for result in results] == ["工具执行结果"] * tool_count
    tail = runner.run_context.messages[-(tool_count + 2) :]
    assert [message.role for message in tail] == [
        "assistant",
        *(["tool"] * tool_count),
        "user",
    ]
    first, second, reminder = tail[-1].content
    assert [first, second] == [
        TextPart(text="follow up 1"),
        TextPart(text="\nfollow up 2"),
    ]
    assert reminder._no_save
    assert "<system_reminder>" in reminder.text
    assert "user-visible text" in reminder.text
    assert ticket1.resolved.is_set() is True
    assert ticket2.resolved.is_set() is True
    assert ticket1.consumed is True
    assert ticket2.consumed is True


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_queued_steering_is_included_in_the_first_model_request(
    runner, provider_request, mock_tool_executor, mock_hooks, streaming
):
    provider = CapturingProvider(["text"])

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
    )

    ticket = runner.follow_up(message_text="follow up without tool")
    assert ticket is not None

    async for _ in runner.step():
        pass

    assert ticket.resolved.is_set() is True
    assert ticket.consumed is True
    assert provider.call_count == 1
    original, reminder = provider.received_contexts[0][-1]["content"]
    assert original == {"type": "text", "text": "follow up without tool"}
    assert reminder["type"] == "text"
    assert "a steer for the current turn" in reminder["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_skills_like_requery_passes_extra_user_content_parts(streaming):
    """skills-like 模式 re-query 时应传递 extra_user_content_parts（如 image_caption）"""
    from astrbot.core.agent.message import TextPart

    captured_kwargs = {}

    class SkillsLikeProvider(MockProvider):
        async def text_chat(self, **kwargs) -> LLMResponse:
            self.call_count += 1
            if self.call_count == 1:
                # 第一次调用：返回工具选择（light schema）
                return LLMResponse(
                    role="assistant",
                    completion_text="选择工具",
                    tools_call_name=["test_tool"],
                    tools_call_args=[{"query": "test"}],
                    tools_call_ids=["call_1"],
                    usage=TokenUsage(input_other=10, output=5),
                )
            if self.call_count == 2:
                # 第二次调用：re-query with param schema
                captured_kwargs.update(kwargs)
                return LLMResponse(
                    role="assistant",
                    completion_text="调用工具",
                    tools_call_name=["test_tool"],
                    tools_call_args=[{"query": "actual"}],
                    tools_call_ids=["call_2"],
                    usage=TokenUsage(input_other=10, output=5),
                )
            # 后续调用：正常回复
            return LLMResponse(
                role="assistant",
                completion_text="最终回复",
                usage=TokenUsage(input_other=10, output=5),
            )

    provider = SkillsLikeProvider()
    tool = FunctionTool(
        name="test_tool",
        description="测试",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    tool_set = ToolSet(tools=[tool])

    caption_part = TextPart(text="<image_caption>一张猫的照片</image_caption>")
    req = ProviderRequest(
        prompt="看看这张图",
        func_tool=tool_set,
        contexts=[],
        extra_user_content_parts=[caption_part],
    )

    event = MockEvent(umo="test_umo", sender_id="test_sender")
    ctx = MockAgentContext(event)
    run_context = ContextWrapper(context=ctx)
    runner = ToolLoopAgentRunner()

    await runner.reset(
        provider=provider,
        request=req,
        run_context=run_context,
        tool_executor=cast(Any, MockToolExecutor()),
        agent_hooks=MockHooks(),
        tool_schema_mode="skills_like",
        streaming=streaming,
    )

    async for _ in runner.step():
        pass

    # 验证 re-query 调用包含了 extra_user_content_parts
    assert "extra_user_content_parts" in captured_kwargs, (
        "re-query 应该传递 extra_user_content_parts"
    )
    parts = captured_kwargs["extra_user_content_parts"]
    assert len(parts) == 1
    assert parts[0].text == "<image_caption>一张猫的照片</image_caption>"


_SELECT_SIGNATURE = base64.b64encode(b"select-call").decode()
_ACTUAL_SIGNATURE = base64.b64encode(b"actual-call").decode()


class RequeryMetadataProvider(MockProvider):
    """Reply with a tool selection, then the re-query result, then plain text."""

    def __init__(self, first: LLMResponse, second: LLMResponse):
        super().__init__()
        self.responses = [first, second]

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        if self.responses:
            return self.responses.pop(0)
        return LLMResponse(
            role="assistant",
            completion_text="最终回复",
            usage=TokenUsage(input_other=10, output=5),
        )


async def _run_skills_like_requery_step(
    provider: MockProvider, tool_names: list[str]
) -> ToolLoopAgentRunner:
    """Run one skills_like step so the re-query result is recorded as history.

    Args:
        provider: Provider that answers the selection and re-query calls.
        tool_names: Names of the tools to expose through the light schema.

    Returns:
        The runner after one step, with the tool-call turn in its messages.
    """
    tool_set = ToolSet(
        tools=[
            FunctionTool(
                name=name,
                description="测试",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
                handler=AsyncMock(),
            )
            for name in tool_names
        ]
    )
    req = ProviderRequest(prompt="请帮我查询信息", func_tool=tool_set, contexts=[])
    event = MockEvent(umo="test_umo", sender_id="test_sender")
    run_context = ContextWrapper(context=MockAgentContext(event))
    runner = ToolLoopAgentRunner()
    await runner.reset(
        provider=provider,
        request=req,
        run_context=run_context,
        tool_executor=cast(Any, MockToolExecutor()),
        agent_hooks=MockHooks(),
        tool_schema_mode="skills_like",
    )
    async for _ in runner.step():
        pass
    return runner


def _recorded_tool_turn(runner: ToolLoopAgentRunner):
    """Return the assistant message that records the executed tool calls."""
    return next(
        msg
        for msg in runner.run_context.messages
        if msg.role == "assistant" and getattr(msg, "tool_calls", None)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("same_ids", [False, True])
async def test_skills_like_requery_keeps_tool_call_extra_content(same_ids):
    """The recorded tool call must carry the re-query's provider metadata.

    Gemini falls back to the tool name as the call ID, so both replies often
    share one ID; the stale selection signature must still be replaced. The
    reasoning/signature pair travels with the call, the narration does not.
    """
    first_id = "test_tool"
    second_id = "test_tool" if same_ids else "call_actual"
    select_signature = {"google": {"thought_signature": _SELECT_SIGNATURE}}
    actual_signature = {"google": {"thought_signature": _ACTUAL_SIGNATURE}}
    provider = RequeryMetadataProvider(
        LLMResponse(
            role="assistant",
            completion_text="选择工具",
            reasoning_content="pick a tool",
            reasoning_signature=_SELECT_SIGNATURE,
            usage=TokenUsage(input_other=10),
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "select"}],
            tools_call_ids=[first_id],
            tools_call_extra_content={first_id: select_signature},
        ),
        LLMResponse(
            role="assistant",
            completion_text="调用工具",
            reasoning_content="fill the arguments",
            reasoning_signature=_ACTUAL_SIGNATURE,
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "actual"}],
            tools_call_ids=[second_id],
            tools_call_extra_content={second_id: actual_signature},
        ),
    )

    runner = await _run_skills_like_requery_step(provider, ["test_tool"])

    assert provider.call_count == 2
    assert runner._usage_prefix_length is None
    turn = _recorded_tool_turn(runner)
    assert [call.id for call in turn.tool_calls] == [second_id]
    assert turn.tool_calls[0].function.arguments == json.dumps({"query": "actual"})
    assert turn.tool_calls[0].extra_content == actual_signature
    parts = {part.type: part for part in turn.content}
    assert parts["think"].think == "fill the arguments"
    assert parts["think"].encrypted == _ACTUAL_SIGNATURE
    assert parts["text"].text == "选择工具"


@pytest.mark.asyncio
async def test_skills_like_requery_keeps_extra_content_per_tool_call():
    """Each re-queried call keeps its own metadata; nothing is broadcast."""
    signatures = {
        "call_a": {"google": {"thought_signature": _ACTUAL_SIGNATURE}},
        "call_b": {"google": {"thought_signature": _SELECT_SIGNATURE}},
    }
    provider = RequeryMetadataProvider(
        LLMResponse(
            role="assistant",
            completion_text="选择工具",
            tools_call_name=["test_tool", "other_tool"],
            tools_call_args=[{}, {}],
            tools_call_ids=["test_tool", "other_tool"],
            tools_call_extra_content={
                "test_tool": {"google": {"thought_signature": "c3RhbGU="}},
            },
        ),
        LLMResponse(
            role="assistant",
            completion_text="调用工具",
            tools_call_name=["test_tool", "other_tool"],
            tools_call_args=[{"query": "a"}, {"query": "b"}],
            tools_call_ids=["call_a", "call_b"],
            tools_call_extra_content=signatures,
        ),
    )

    runner = await _run_skills_like_requery_step(provider, ["test_tool", "other_tool"])

    tool_calls = _recorded_tool_turn(runner).tool_calls
    assert {call.id: call.extra_content for call in tool_calls} == signatures


@pytest.mark.asyncio
async def test_skills_like_requery_signature_round_trips_to_gemini():
    """Replay the re-query's signature on its Gemini function call."""
    from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI

    gemini = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    gemini_origin = gemini.get_replay_origin()
    provider = RequeryMetadataProvider(
        LLMResponse(
            role="assistant",
            completion_text="选择工具",
            reasoning_signature=_SELECT_SIGNATURE,
            replay_origin="v1:select-origin",
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "select"}],
            tools_call_ids=["call_selection"],
            tools_call_extra_content={
                "call_selection": {
                    "google": {
                        "thought_signature": _SELECT_SIGNATURE,
                        "replay_origin": "v1:select-origin",
                    }
                },
            },
        ),
        LLMResponse(
            role="assistant",
            completion_text="调用工具",
            reasoning_signature=_ACTUAL_SIGNATURE,
            replay_origin=gemini_origin,
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "actual"}],
            tools_call_ids=["call_actual"],
            tools_call_extra_content={
                "call_actual": {
                    "google": {
                        "thought_signature": _ACTUAL_SIGNATURE,
                        "replay_origin": gemini_origin,
                    }
                },
            },
        ),
    )
    runner = await _run_skills_like_requery_step(provider, ["test_tool"])
    recorded_think = next(
        part for part in _recorded_tool_turn(runner).content if part.type == "think"
    )
    assert recorded_think.encrypted == _ACTUAL_SIGNATURE
    assert recorded_think.replay_origin == gemini_origin

    contents = await gemini._prepare_conversation(
        {"messages": [msg.model_dump() for msg in runner.run_context.messages]}
    )

    model_turn = next(
        content
        for content in contents
        if any(part.function_call is not None for part in (content.parts or []))
    )
    assert model_turn.parts is not None
    assert [part.text for part in model_turn.parts] == ["选择工具", None]
    narration, call = model_turn.parts
    assert narration.thought_signature is None
    assert call.function_call is not None
    assert call.function_call.id == "call_actual"
    assert call.function_call.args == {"query": "actual"}
    assert call.thought_signature == b"actual-call"


@pytest.mark.asyncio
async def test_skills_like_requery_replaces_replay_origin_and_respects_fallback_model():
    from astrbot.core.agent.message import ThinkPart, dump_messages, load_messages
    from astrbot.core.provider.provider import normalize_replay_endpoint

    # First response carries an origin; requery clears it to None.
    provider = RequeryMetadataProvider(
        LLMResponse(
            role="assistant",
            completion_text="select",
            reasoning_content="first",
            reasoning_signature="sig-first",
            replay_origin="v1:first",
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "select"}],
            tools_call_ids=["c1"],
        ),
        LLMResponse(
            role="assistant",
            completion_text="call",
            reasoning_content="second",
            reasoning_signature="sig-second",
            replay_origin=None,
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "actual"}],
            tools_call_ids=["c2"],
        ),
    )
    runner = await _run_skills_like_requery_step(provider, ["test_tool"])
    turn = _recorded_tool_turn(runner)
    think = next(part for part in turn.content if part.type == "think")
    assert think.encrypted == "sig-second"
    assert think.replay_origin is None

    # Fallback provider must not receive the primary request's model override on requery.
    recorded_models: list[str | None] = []

    class RecordingFallbackProvider(MockProvider):
        async def text_chat(self, *args, **kwargs):
            recorded_models.append(kwargs.get("model"))
            return LLMResponse(
                role="assistant",
                completion_text="ok",
                tools_call_name=["test_tool"],
                tools_call_args=[{"query": "actual"}],
                tools_call_ids=["c2"],
            )

    fallback = RecordingFallbackProvider()
    runner.provider = fallback
    runner.req.model = "primary-only-model"
    assert runner.provider is not runner._primary_provider
    await runner._resolve_tool_exec(
        LLMResponse(
            role="assistant",
            tools_call_name=["test_tool"],
            tools_call_args=[{"query": "select"}],
            tools_call_ids=["c1"],
        )
    )
    assert recorded_models == [None]

    # dump_messages / load_messages omits replay_origin when None and preserves when set.
    untagged = ThinkPart(think="plain")
    tagged = ThinkPart(think="t", encrypted="sig", replay_origin="v1:abc")
    dumped = dump_messages([Message(role="assistant", content=[untagged, tagged])])
    assert "replay_origin" not in dumped[0]["content"][0]
    assert dumped[0]["content"][1]["replay_origin"] == "v1:abc"
    reloaded = load_messages(dumped)
    assert reloaded[0].content[0].replay_origin is None
    assert reloaded[0].content[1].replay_origin == "v1:abc"

    # Endpoint normalization strips userinfo, query, fragment, default port, and trailing slash.
    assert (
        normalize_replay_endpoint(
            "HTTPS://user:secret@Proxy.Example.COM:443/v1/openai/?key=tok#frag"
        )
        == "https://proxy.example.com/v1/openai"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("streaming", "stream_to_general", "show_reasoning"),
    [
        (True, False, False),
        (True, False, True),
        (True, True, True),
        (False, False, True),
    ],
)
@pytest.mark.parametrize("use_result_chain", [False, True])
async def test_skills_like_requery_reply_reaches_stream_bridge_once(
    runner,
    provider_request,
    mock_tool_executor,
    mock_hooks,
    streaming,
    stream_to_general,
    show_reasoning,
    use_result_chain,
):
    """Deliver a non-streaming re-query reply through the real runner and bridge."""
    final_text = "The search is complete: two pushes."
    reasoning = "The existing tool result is sufficient."

    class RequeryReplyProvider(MockProvider):
        async def text_chat(self, **kwargs) -> LLMResponse:
            self.call_count += 1
            if self.call_count == 1:
                return LLMResponse(
                    role="assistant",
                    completion_text="Let me check.",
                    tools_call_name=["test_tool"],
                    tools_call_args=[{}],
                    tools_call_ids=["select_tool"],
                )
            assert self.call_count == 2
            return LLMResponse(
                role="assistant",
                completion_text=None if use_result_chain else final_text,
                result_chain=MessageChain().message(final_text)
                if use_result_chain
                else None,
                reasoning_content=reasoning,
            )

    provider = RequeryReplyProvider()
    event = MagicMock()
    event.is_stopped.return_value = False
    event.get_extra.return_value = None
    event.get_platform_name.return_value = "lark"
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=MockAgentContext(event)),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
        tool_schema_mode="skills_like",
    )
    original_step = runner.step
    final_events = []
    hooks_at_emission = []

    async def recorded_step():
        async for response in original_step():
            if response.type == "message.completed" and any(
                getattr(part, "text", None) == final_text for part in response.content
            ):
                final_events.append(response)
                hooks_at_emission.append(mock_hooks.llm_response_called)
            yield response

    runner.step = recorded_step
    chains = [
        chain
        async for chain in run_agent(
            runner,
            stream_to_general=stream_to_general,
            show_reasoning=show_reasoning,
        )
    ]
    assert sum(chain.get_plain_text() == final_text for chain in chains) == 1
    assert sum(chain.get_plain_text() == "Let me check." for chain in chains) == 1
    assert sum(chain.get_plain_text() == reasoning for chain in chains) == int(
        streaming and not stream_to_general and show_reasoning
    )
    assert len(final_events) == 1
    assert hooks_at_emission == [True]
    assert runner.done()
    assert runner.get_final_llm_resp().completion_text == final_text
    assert runner.run_context.messages[-1].content[-1].text == final_text
    assert not mock_hooks.tool_start_called
    assert provider.call_count == 2


@pytest.mark.asyncio
async def test_normal_streaming_reply_is_not_duplicated_by_stream_bridge(
    runner,
    mock_provider,
    provider_request,
    mock_tool_executor,
    mock_hooks,
):
    mock_provider.should_call_tools = False
    event = MagicMock()
    event.is_stopped.return_value = False
    event.get_extra.return_value = None
    event.get_platform_name.return_value = "lark"
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=MockAgentContext(event)),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=True,
        tool_schema_mode="skills_like",
    )

    chains = [chain async for chain in run_agent(runner)]

    assert [chain.get_plain_text() for chain in chains] == ["这是我的最终回答"]
    assert mock_provider.call_count == 1
    assert runner.done()


def test_skills_like_requery_preserves_existing_context_prefix():
    messages = [
        Message(role="system", content="stable system prompt"),
        Message(role="user", content="earlier user message"),
        Message(role="assistant", content="earlier assistant message"),
        Message(role="user", content="current request"),
    ]
    runner = ToolLoopAgentRunner()
    runner.run_context = ContextWrapper(context=None, messages=messages)
    original_contexts = [message.model_dump() for message in messages]

    contexts = runner._build_tool_requery_context(["test_tool"])

    assert contexts[:-1] == original_contexts
    assert contexts[-1]["role"] == "user"
    assert "test_tool" in contexts[-1]["content"]
    assert [message.model_dump() for message in messages] == original_contexts


@pytest.mark.asyncio
async def test_follow_up_accepted_when_active_and_not_stopping(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Test that follow-up is accepted when runner is active and stop is not requested."""

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )


@pytest.mark.asyncio
async def test_large_tool_result_is_spilled_to_file_and_replaced_with_read_notice(
    tmp_path,
):
    tool = FunctionTool(
        name="test_tool",
        description="测试工具",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    read_tool = FunctionTool(
        name="astrbot_file_read_tool",
        description="read file",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        handler=AsyncMock(),
    )
    tool_set = ToolSet(tools=[tool, read_tool])
    provider = SingleToolThenFinalProvider(tool.name, {"query": "large"})
    request = ProviderRequest(prompt="run tool", func_tool=tool_set, contexts=[])
    runner = ToolLoopAgentRunner()

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(context=None),
        tool_executor=cast(
            Any,
            LargeTextToolExecutor.from_text(_make_large_tool_result_text()),
        ),
        agent_hooks=MockHooks(),
        streaming=False,
        tool_result_overflow_dir=str(tmp_path),
        read_tool=read_tool,
    )

    responses = []
    async for response in runner.step_until_done(3):
        responses.append(response)

    tool_messages = [m for m in runner.run_context.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    tool_message_content = str(tool_messages[0].content)
    assert "xxxxxxxxxx" in tool_message_content
    assert "Truncated tool output preview shown above." in tool_message_content
    assert "The tool output was too large to include directly" in tool_message_content
    assert "`astrbot_file_read_tool`" in tool_message_content
    assert "Use `astrbot_file_read_tool` to inspect it." in tool_message_content

    overflow_files = list(Path(tmp_path).glob("call_large_result_*.txt"))
    assert len(overflow_files) == 1
    assert (
        overflow_files[0].read_text(encoding="utf-8") == _make_large_tool_result_text()
    )
    assert str(overflow_files[0]) in tool_message_content

    llm_results = [resp for resp in responses if resp.type == "message.completed"]
    assert llm_results


@pytest.mark.asyncio
async def test_large_tool_result_keeps_preview_when_spill_fails(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    tool = FunctionTool(
        name="test_tool",
        description="测试工具",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        handler=AsyncMock(),
    )
    read_tool = FunctionTool(
        name="astrbot_file_read_tool",
        description="read file",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
        handler=AsyncMock(),
    )
    tool_set = ToolSet(tools=[tool, read_tool])
    provider = SingleToolThenFinalProvider(tool.name, {"query": "large"})
    request = ProviderRequest(prompt="run tool", func_tool=tool_set, contexts=[])
    runner = ToolLoopAgentRunner()

    async def _raise_spill_error(*, tool_call_id: str, content: str) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(runner, "_write_tool_result_overflow_file", _raise_spill_error)

    await runner.reset(
        provider=provider,
        request=request,
        run_context=ContextWrapper(context=None),
        tool_executor=cast(
            Any,
            LargeTextToolExecutor.from_text(_make_large_tool_result_text()),
        ),
        agent_hooks=MockHooks(),
        streaming=False,
        tool_result_overflow_dir=str(tmp_path),
        read_tool=read_tool,
    )

    async for _ in runner.step_until_done(3):
        pass

    tool_messages = [m for m in runner.run_context.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    tool_message_content = str(tool_messages[0].content)
    assert "xxxxxxxxxx" in tool_message_content
    assert "Tool output exceeded the inline result limit" in tool_message_content
    assert "disk full" in tool_message_content


@pytest.mark.asyncio
async def test_follow_up_rejected_when_stop_requested(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Test that follow-up is rejected when stop has been requested."""

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # Request stop
    runner.request_stop()
    assert runner._is_stop_requested() is True

    ticket = runner.follow_up(message_text="follow-up after stop")

    assert ticket is None, "Follow-up should be rejected after stop is requested"
    assert len(runner._pending_follow_ups) == 0


@pytest.mark.asyncio
async def test_follow_up_rejected_when_runner_done(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Test that follow-up is rejected when runner is done."""

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # Run to completion
    async for _ in runner.step_until_done(10):
        pass

    # Runner should be done
    assert runner.done()

    ticket = runner.follow_up(message_text="follow-up after done")

    assert ticket is None, "Follow-up should be rejected when runner is done"


@pytest.mark.asyncio
async def test_follow_up_rejected_after_stop_before_tool_call(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Test that follow-ups submitted after stop are not merged into tool results."""

    mock_event = MockEvent("test:FriendMessage:stop_race", "u1")
    run_context = ContextWrapper(context=MockAgentContext(mock_event))

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=run_context,
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # Add a follow-up before stop
    ticket_before_stop = runner.follow_up(message_text="before stop")
    assert ticket_before_stop is not None

    # Request stop
    runner.request_stop()

    # Try to add a follow-up after stop
    ticket_after_stop = runner.follow_up(message_text="after stop")
    assert ticket_after_stop is None, "Follow-up after stop should be rejected"

    # Verify only the pre-stop follow-up is in the queue
    assert len(runner._pending_follow_ups) == 1
    assert runner._pending_follow_ups[0].text == "before stop"


@pytest.mark.asyncio
async def test_follow_up_rejected_and_runner_stops_without_execution(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Test that when stop is requested before execution, follow-ups are rejected and runner stops gracefully."""

    mock_event = MockEvent("test:FriendMessage:stop_before_execution", "u1")
    run_context = ContextWrapper(context=MockAgentContext(mock_event))

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=run_context,
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # Request stop before any execution (simulates /stop command received at start)
    runner.request_stop()
    assert runner._is_stop_requested() is True

    # Try to add follow-up after stop (should be rejected)
    ticket_after = runner.follow_up(message_text="follow-up after stop")
    assert ticket_after is None, "Post-stop follow-up should be rejected"

    # Verify queue is empty
    assert len(runner._pending_follow_ups) == 0

    # Run the agent step - should stop immediately without executing tools
    async for response in runner.step():
        # Should yield an aborted response
        if response.type == "message.completed" and response.status == "cancelled":
            break

    # Verify runner stopped gracefully
    assert runner.done()
    assert runner.was_aborted()
    final_resp = runner.get_final_llm_resp()
    assert final_resp is not None
    assert final_resp.completion_text == runner.USER_INTERRUPTION_MESSAGE
    assert [message.role for message in runner.run_context.messages[-2:]] == [
        "user",
        "assistant",
    ]

    # No tool execution should have occurred
    assert provider_request.tool_calls_result is None


@pytest.mark.asyncio
async def test_follow_up_after_stop_not_added_to_context(
    runner, mock_provider, provider_request, mock_tool_executor, mock_hooks
):
    """Reject new steering after stop without losing unresolved input tickets."""

    mock_event = MockEvent("test:FriendMessage:regression_6626", "u1")
    run_context = ContextWrapper(context=MockAgentContext(mock_event))

    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=run_context,
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )

    # Queue input before requesting stop.
    ticket_before = runner.follow_up(message_text="valid before stop")
    assert ticket_before is not None
    assert ticket_before in runner._pending_follow_ups

    # Request stop (simulates /stop command during active execution)
    runner.request_stop()
    assert runner._is_stop_requested() is True

    # Try to add follow-up after stop (should be rejected)
    ticket_after = runner.follow_up(message_text="invalid after stop")
    assert ticket_after is None, "Post-stop follow-up should be rejected"

    # Verify queue only contains pre-stop follow-up
    assert len(runner._pending_follow_ups) == 1
    assert runner._pending_follow_ups[0].text == "valid before stop"

    # Let the step settle pending input after stop.
    async for response in runner.step():
        # The runner should execute tools and then stop
        pass

    assert all(
        message.content != [TextPart(text="invalid after stop")]
        for message in runner.run_context.messages
    )
    assert ticket_before.resolved.is_set()
    assert ticket_before.consumed == any(
        message.role == "user"
        and message.content == [TextPart(text="valid before stop")]
        for message in runner.run_context.messages
    )


if __name__ == "__main__":
    # 运行测试
    pytest.main([__file__, "-v"])


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_long_tool_history_survives_next_saved_reply(
    tmp_path, runner, mock_provider, mock_tool_executor, mock_hooks, streaming
):
    """Keep a completed tool-heavy turn when the next reply is persisted."""
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.agent.message import ToolCall, dump_messages
    from astrbot.core.db.sqlite import SQLiteDatabase

    previous = [
        Message(role="system", content="Earlier memory"),
        Message(role="user", content="Inspect the files"),
    ]
    # Seventeen batches and twenty-two calls produce forty-one non-system messages.
    for batch, width in enumerate([2, 1, 1, 2, 1, 2, 1, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1]):
        calls = [
            ToolCall(
                id=f"read-{batch}-{i}",
                function=ToolCall.FunctionBody(name="read", arguments="{}"),
            )
            for i in range(width)
        ]
        previous.append(Message(role="assistant", tool_calls=calls))
        previous.extend(
            Message(role="tool", tool_call_id=call.id, content="File contents")
            for call in calls
        )
    previous.append(Message(role="assistant", content="Inspection complete"))
    initial_history = dump_messages(previous)
    assert len(initial_history) == 42

    db = SQLiteDatabase(str(tmp_path / "logical_turn_history.db"))
    await db.initialize()
    try:
        conv = await db.create_conversation("umo", "p")
        writer = ConversationEventWriter(
            db.conversation_store,
            await db.conversation_store.read(conv.conversation_id),
        )
        await writer.save_history(initial_history)
        mock_provider.should_call_tools = False
        await runner.reset(
            provider=mock_provider,
            request=ProviderRequest(prompt="Continue", contexts=writer.get_messages()),
            run_context=ContextWrapper(context=None),
            tool_executor=mock_tool_executor,
            agent_hooks=mock_hooks,
            streaming=streaming,
            conversation_event_sink=writer.consume,
        )
        await writer.start_turn({"kind": "agent"})

        await collect_events(runner.step_until_done(3))
        await writer.save_history(dump_messages(runner.run_context.messages))
        await writer.finish_turn("completed")

        history = (await db.conversation_store.read(conv.conversation_id)).messages
        assert history[:42] == initial_history
        assert [message["role"] for message in history[42:]] == ["user", "assistant"]
        assert len(history) == 44
        assert mock_provider.call_count == 1
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("internal_message", ["budget", "image"])
async def test_internal_user_messages_preserve_current_turn_and_reloaded_history(
    tmp_path,
    runner,
    provider_request,
    mock_hooks,
    monkeypatch,
    streaming,
    internal_message,
):
    """A generated user-role message stays in its request across SQLite reloads."""
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.agent.message import dump_messages
    from astrbot.core.agent.tool_image_cache import tool_image_cache
    from astrbot.core.db.sqlite import SQLiteDatabase

    monkeypatch.setattr(
        tool_image_cache,
        "save_image",
        lambda **kwargs: SimpleNamespace(
            file_path="cached.png", mime_type="image/png", tool_name="test_tool"
        ),
    )
    monkeypatch.setattr(
        tool_image_cache,
        "get_image_base64_by_path",
        lambda *args: ("dGVzdA==", "image/png"),
    )
    db = SQLiteDatabase(str(tmp_path / "internal_turn_history.db"))
    await db.initialize()
    try:
        conv = await db.create_conversation("umo", "p")
        writer = ConversationEventWriter(
            db.conversation_store,
            await db.conversation_store.read(conv.conversation_id),
        )
        provider = CapturingToolLoopProvider("test_tool")
        await runner.reset(
            provider=provider,
            request=provider_request,
            run_context=ContextWrapper(context=None),
            tool_executor=MockMixedContentToolExecutor
            if internal_message == "image"
            else MockToolExecutor,
            agent_hooks=mock_hooks,
            streaming=streaming,
            conversation_event_sink=writer.consume,
        )
        original_request = runner.run_context.messages[0]
        await writer.start_turn({"kind": "agent"})
        await collect_events(
            runner.step_until_done(1 if internal_message == "budget" else 3)
        )

        final_context = provider.received_contexts[-1]
        assert final_context[0] == original_request
        assert [message.role for message in final_context] == [
            "user",
            "assistant",
            "tool",
            "user",
        ]
        await writer.save_history(dump_messages(runner.run_context.messages))
        await writer.finish_turn("completed")
        snapshot = await db.conversation_store.read(conv.conversation_id)
        history = snapshot.messages
        assert history[3]["_turn_continuation"] is True
        assert history[0] == original_request.model_dump()

        writer = ConversationEventWriter(db.conversation_store, snapshot)
        await runner.reset(
            provider=provider,
            request=ProviderRequest(prompt="Follow-up", contexts=writer.get_messages()),
            run_context=ContextWrapper(context=None),
            tool_executor=MockToolExecutor,
            agent_hooks=mock_hooks,
            streaming=streaming,
            conversation_event_sink=writer.consume,
        )
        await writer.start_turn({"kind": "agent"})
        await collect_events(runner.step_until_done(3))
        await writer.save_history(dump_messages(runner.run_context.messages))
        await writer.finish_turn("completed")

        saved = (await db.conversation_store.read(conv.conversation_id)).messages
        assert saved[: len(history)] == history
        assert len(saved) == len(history) + 2
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_event_journal_records_requests_tools_and_final_context(
    tmp_path, runner, provider_request, mock_tool_executor, mock_hooks, streaming
):
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.agent.message import dump_messages
    from astrbot.core.db.sqlite import SQLiteDatabase

    db = SQLiteDatabase(str(tmp_path / "runner_events.db"))
    await db.initialize()
    try:
        conv = await db.create_conversation("umo", "p")
        writer = ConversationEventWriter(
            db.conversation_store,
            await db.conversation_store.read(conv.conversation_id),
        )
        provider = VaryingUsageProvider()
        sink = AsyncMock(wraps=writer.consume)
        await runner.reset(
            provider=provider,
            request=provider_request,
            run_context=ContextWrapper(context=None),
            tool_executor=mock_tool_executor,
            agent_hooks=mock_hooks,
            streaming=streaming,
            conversation_event_sink=sink,
        )
        await writer.start_turn({"kind": "agent"})
        runtime_events = []
        ticket = None
        async for event in runner.step_until_done(3):
            runtime_events.append(event)
            if event.type == "tool.started":
                ticket = runner.follow_up(message_text="steering input")
        captured = [call.args[0] for call in sink.await_args_list]
        assert sum(event.type == "context.updated" for event in captured) == 1
        assert sum(event.type == "context.appended" for event in captured) == 4
        await writer.save_history(dump_messages(runner.run_context.messages))
        await writer.finish_turn("completed")
        events = await db.conversation_store.events(conv.conversation_id)
        types = [e.type for e in events]
        assert "request.started" not in types and "request.finished" not in types
        assert "tool.started" not in types and "tool.finished" not in types
        runtime_types = [event.type for event in runtime_events]
        assert (
            runtime_types.count("tool.started")
            == runtime_types.count("tool.finished")
            == 1
        )
        assert types[-1] == "turn.finished"
        assistant_events = [
            e for e in events if e.type == "message.appended" and "status" in e.payload
        ]
        assert [e.event_id for e in assistant_events] == [
            e.request_id for e in runtime_events if e.type == "request.started"
        ]
        assert all(e.payload["status"] == "completed" for e in assistant_events)
        usage = [e.payload["usage"] for e in assistant_events]
        assert sum(item["input_tokens"] for item in usage) == 330
        assert sum(item["cached_input_tokens"] for item in usage) == 30
        finished_tool = next(e for e in runtime_events if e.type == "tool.finished")
        assert finished_tool.status == "completed"
        tool_message = next(
            e.payload["message"]
            for e in events
            if e.type == "message.appended" and e.payload["message"]["role"] == "tool"
        )
        assert tool_message["tool_call_id"] == "call_varying_usage"
        assert "工具执行结果" in str(tool_message["content"])
        history = (await db.conversation_store.read(conv.conversation_id)).messages
        assert [m["role"] for m in history] == [
            "user",
            "assistant",
            "tool",
            "user",
            "assistant",
        ]
        assert ticket is not None and ticket.consumed
        assert history[-2]["content"] == [{"type": "text", "text": "steering input"}]
        assert history[-1]["content"] == [{"type": "text", "text": "final"}]
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("ack_lost", [False, True], ids=["before-commit", "lost-ack"])
async def test_failed_assistant_append_settles_once(
    runner,
    mock_provider,
    provider_request,
    mock_tool_executor,
    mock_hooks,
    database,
    monkeypatch,
    ack_lost,
):
    from sqlalchemy.exc import SQLAlchemyError

    from astrbot.core.agent.conversation_events import (
        ConversationEventWriter,
        ConversationPersistenceError,
    )

    store = database.conversation_store
    conv = await store.create(umo="owner", platform_id="p")
    writer = ConversationEventWriter(store, await store.read(conv.conversation_id))
    await writer.start_turn({})
    mock_provider.should_call_tools = False
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        conversation_event_sink=writer.consume,
    )
    append = store.append
    fault = SQLAlchemyError("interrupted write")

    async def fail_once(cid, drafts, **kwargs):
        if any(
            d["type"] == "message.appended"
            and d["payload"].get("status") == "completed"
            for d in drafts
        ):
            monkeypatch.setattr(store, "append", append)
            if ack_lost:
                await append(cid, drafts, **kwargs)
            raise fault
        return await append(cid, drafts, **kwargs)

    monkeypatch.setattr(store, "append", fail_once)
    with pytest.raises(ConversationPersistenceError) as caught:
        await collect_events(runner.step_until_done(3))
    assert caught.value.__cause__ is fault
    await writer.finish_turn("failed")
    events = await store.events(conv.conversation_id)
    replies = [
        e
        for e in events
        if e.type == "message.appended" and e.payload["message"]["role"] == "assistant"
    ]
    assert mock_provider.call_count == 1
    assert len(replies) == 1
    assert not replies[0].payload["message"].get("_no_save")
    assert events[-1].type == "turn.finished"
    assert events[-1].payload["status"] == "failed"


@pytest.mark.asyncio
async def test_journal_failure_does_not_retry_a_model_or_fallback(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    from astrbot.core.agent.conversation_events import ConversationPersistenceError

    async def persist(response):
        if response.type == "context.appended":
            raise ConversationPersistenceError("unavailable")
        return True

    primary, fallback = MockProvider(), MockProvider()
    await runner.reset(
        provider=primary,
        fallback_providers=[fallback],
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
        conversation_event_sink=persist,
    )
    with pytest.raises(ConversationPersistenceError):
        await collect_events(runner.step())
    assert primary.call_count == 1
    assert fallback.call_count == 0


@pytest.mark.asyncio
async def test_tool_call_message_is_acknowledged_before_creating_executor(
    runner, provider_request, mock_hooks
):
    from unittest.mock import Mock

    from astrbot.core.agent.conversation_events import ConversationPersistenceError

    provider = VaryingUsageProvider()
    executor = SimpleNamespace(execute=Mock(side_effect=AssertionError("must not run")))
    seen = []

    async def persist(response):
        seen.append(response.type)
        if response.type == "context.appended" and any(
            message.get("tool_calls") for message in response.data["messages"]
        ):
            assert response.data["assistant"]["event_id"]
            raise ConversationPersistenceError("unavailable")
        return True

    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=executor,
        agent_hooks=mock_hooks,
        streaming=False,
        conversation_event_sink=persist,
    )
    with pytest.raises(ConversationPersistenceError):
        await collect_events(runner.step_until_done(3))
    executor.execute.assert_not_called()
    assert "request.started" not in seen and "request.finished" not in seen
    assert not runner._events.active


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["sdk", "chat"])
@pytest.mark.parametrize("streaming", [False, True])
async def test_step_notices_reach_model_once_per_threshold(
    runner,
    mock_provider,
    provider_request,
    mock_tool_executor,
    mock_hooks,
    entrypoint,
    streaming,
    monkeypatch,
):
    snapshots = []
    original_chat = mock_provider.text_chat
    mock_provider.max_calls_before_normal_response = 1000

    async def chat_with_two_tools(**kwargs):
        snapshots.append([message.model_dump() for message in kwargs["contexts"]])
        response = await original_chat(**kwargs)
        if response.tools_call_name:
            response.tools_call_name *= 2
            response.tools_call_args *= 2
            response.tools_call_ids = [
                f"call_{mock_provider.call_count}_a",
                f"call_{mock_provider.call_count}_b",
            ]
        return response

    monkeypatch.setattr(mock_provider, "text_chat", chat_with_two_tools)
    event = MagicMock()
    event.is_stopped.return_value = False
    event.get_extra.return_value = None
    event.get_platform_name.return_value = "test"
    event.get_platform_id.return_value = "test"
    event.send = AsyncMock()
    context = MagicMock()
    context.get_locale = AsyncMock(return_value="zh-CN")
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(
            context=SimpleNamespace(event=event, context=context)
        ),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=streaming,
    )

    # Simulate compaction that drops old notices while retaining the latest tool round.
    async def replace_context(messages, **kwargs):
        return [messages[0], *messages[-3:]] if len(messages) > 4 else list(messages)

    runner.request_context_manager.process = AsyncMock(side_effect=replace_context)
    if entrypoint == "sdk":
        responses = runner.step_until_done(128)
    else:
        # Bootstrap the public API first, as the application does, to avoid import cycles.
        import astrbot.api  # noqa: F401
        from astrbot.core.astr_agent_runtime.runner import run_agent

        responses = run_agent(runner, max_step=128)
    async for _ in responses:
        pass

    assert mock_provider.call_count == 129
    assert runner.req.func_tool is None
    assert runner.done()
    tools = [
        m for result in runner.req.tool_calls_result for m in result.tool_calls_result
    ]
    assert len(tools) == 256
    for percent, step, remaining in [(80, 103, 25), (90, 116, 12), (95, 122, 6)]:
        marker = f"[SYSTEM NOTICE: Agent step budget {percent}%]"
        matches = [m for m in tools if marker in str(m.content)]
        assert len(matches) == 1
        assert matches[0].tool_call_id == f"call_{step}_b"
        assert f"Remaining steps: {remaining}." in str(matches[0].content)
        assert not any(marker in str(m) for m in snapshots[step - 1])
        assert any(marker in str(m) for m in snapshots[step])
    assert "Remaining steps: 0." in str(tools[-1].content)
    assert "tool-call round limit in AstrBot WebUI" in str(tools[-1].content)
    assert any(
        "tool-call round limit in AstrBot WebUI" in str(m) for m in snapshots[-1]
    )
    assert runner.request_context_manager.process.await_count == 129


@pytest.mark.asyncio
@pytest.mark.parametrize("max_steps", [1, 15, 16])
async def test_small_step_budgets_and_reset(
    runner,
    mock_provider,
    provider_request,
    mock_tool_executor,
    mock_hooks,
    max_steps,
):
    mock_provider.max_calls_before_normal_response = 1000
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
    )
    async for _ in runner.step_until_done(max_steps):
        pass
    tools = [m for m in runner.run_context.messages if m.role == "tool"]
    for percent in (80, 90, 95):
        assert sum(
            f"[SYSTEM NOTICE: Agent step budget {percent}%]" in str(m.content)
            for m in tools
        ) == (1 if max_steps >= 16 else 0)
    assert "tool-call round limit in AstrBot WebUI" in str(tools[-1].content)
    assert mock_provider.call_count == max_steps + 1
    assert runner._step_budget_notified
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
    )
    assert runner._step_budget_used == 0
    assert runner._step_budget_notified == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["provider_error", "exception", "stop"])
async def test_lifecycle_terminal_paths_notify_once(
    runner, mock_provider, provider_request, mock_tool_executor, exit_kind
):
    """Errors and user stops notify completion without a fake response event."""
    hooks = AsyncMock(spec=BaseAgentRunHooks)
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
    )
    if exit_kind == "provider_error":
        mock_provider.text_chat = AsyncMock(
            return_value=LLMResponse(role="err", completion_text="provider unavailable")
        )
    elif exit_kind == "exception":
        runner.request_context_manager.process = AsyncMock(
            side_effect=RuntimeError("history save failed")
        )
    else:
        runner.request_stop()

    if exit_kind == "exception":
        with pytest.raises(RuntimeError, match="history save failed"):
            async for _ in runner.step_until_done(3):
                pass
        assert runner.run_context.run_error == "RuntimeError: history save failed"
        hooks.on_agent_done.assert_awaited_once_with(runner.run_context, None)
    else:
        async for _ in runner.step_until_done(3):
            pass
        hooks.on_agent_done.assert_awaited_once_with(
            runner.run_context, runner.get_final_llm_resp()
        )
        if exit_kind == "provider_error":
            assert runner.run_context.run_error == "provider unavailable"
    assert runner.run_context.run_end_reason == (
        "cancelled" if exit_kind == "stop" else "error"
    )
    hooks.on_llm_response.assert_not_awaited()
    assert runner.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("consumer", ["step", "turn", "main"])
async def test_lifecycle_closing_response_consumer_finalizes_immediately(
    runner, mock_provider, provider_request, mock_tool_executor, consumer
):
    """Closing a response stream releases ownership without GC or another loop tick."""
    hooks = AsyncMock(spec=BaseAgentRunHooks)
    event = MagicMock()
    event.is_stopped.return_value = False
    event.get_extra.return_value = None
    event.get_platform_name.return_value = "test"
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=MockAgentContext(event)),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
    )
    responses = (
        runner.step()
        if consumer == "step"
        else runner.step_until_done(4)
        if consumer == "turn"
        else run_agent(runner, show_tool_use=False)
    )
    await anext(responses)
    await responses.aclose()
    hooks.on_agent_done.assert_awaited_once()
    assert runner.run_context.run_end_reason == "cancelled"
    assert runner.done()


@pytest.mark.asyncio
async def test_lifecycle_cancellation_during_async_work(
    runner, mock_provider, provider_request, mock_tool_executor
):
    """Task cancellation propagates and still runs one awaited cleanup hook."""
    hooks = AsyncMock(spec=BaseAgentRunHooks)
    sink = AsyncMock(return_value=True)
    started = asyncio.Event()
    cleanup = asyncio.Event()

    async def block(*args, **kwargs):
        started.set()
        await asyncio.Future()

    async def done(context, response):
        await asyncio.sleep(0)
        cleanup.set()

    hooks.on_agent_done.side_effect = done
    mock_provider.text_chat = block
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
        conversation_event_sink=sink,
    )

    async def run():
        async for _ in runner.step_until_done(4):
            pass

    task = asyncio.create_task(run())
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert cleanup.is_set()
    hooks.on_agent_done.assert_awaited_once()
    assert runner.run_context.run_end_reason == "cancelled"
    assert runner.done()

    recorded = [
        call.args[0]
        for call in sink.await_args_list
        if call.args[0].type == "message.appended"
    ]
    assert len(recorded) == 1 and recorded[0].data["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("main_bridge", [False, True])
@pytest.mark.parametrize("provider_error", [False, True])
async def test_lifecycle_budget_exit_and_final_request_failure(
    runner,
    mock_provider,
    provider_request,
    mock_tool_executor,
    main_bridge,
    provider_error,
):
    """Record budget exhaustion, but prefer errors if the final request fails."""
    hooks = AsyncMock(spec=BaseAgentRunHooks)
    sink = AsyncMock(return_value=True)
    event = MagicMock()
    event.is_stopped.return_value = False
    event.get_extra.return_value = None
    event.get_platform_name.return_value = "test"
    if provider_error:
        mock_provider.text_chat = AsyncMock(
            return_value=LLMResponse(
                role="err", completion_text="summary failed", usage=TokenUsage(output=3)
            )
        )
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=MockAgentContext(event)),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
        conversation_event_sink=sink,
    )
    responses = (
        run_agent(runner, max_step=0) if main_bridge else runner.step_until_done(0)
    )
    async for _ in responses:
        pass
    hooks.on_agent_done.assert_awaited_once()
    assert runner.run_context.run_end_reason == (
        "error" if provider_error else "max_steps"
    )
    assert runner.run_context.run_error == (
        "summary failed" if provider_error else None
    )

    if provider_error:
        failed = [
            call.args[0]
            for call in sink.await_args_list
            if call.args[0].type == "message.appended"
        ]
        assert len(failed) == 1
        assert failed[0].data["status"] == "failed"
        assert failed[0].data["usage"]["output_tokens"] == 3
        assert failed[0].data["message"]["_no_save"] is True


@pytest.mark.asyncio
async def test_lifecycle_main_cancel_between_complete_steps(
    runner, mock_provider, provider_request, mock_tool_executor, monkeypatch
):
    """Cancellation while joining a stop watcher must also release the run."""
    hooks = AsyncMock(spec=BaseAgentRunHooks)
    cleanup_started = asyncio.Event()

    async def watcher(*args):
        try:
            await asyncio.Future()
        finally:
            cleanup_started.set()
            await asyncio.Future()

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.runner._watch_agent_stop_signal", watcher
    )
    event = MagicMock()
    event.is_stopped.return_value = False
    event.get_extra.return_value = None
    event.get_platform_name.return_value = "test"
    await runner.reset(
        provider=mock_provider,
        request=provider_request,
        run_context=ContextWrapper(context=MockAgentContext(event)),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
    )

    async def run():
        async for _ in run_agent(runner, show_tool_use=False):
            pass

    task = asyncio.create_task(run())
    await asyncio.wait_for(cleanup_started.wait(), 2)
    assert not runner.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    hooks.on_agent_done.assert_awaited_once_with(runner.run_context, None)
    assert runner.run_context.run_end_reason == "cancelled"


@pytest.mark.asyncio
async def test_context_token_limit_is_isolated_per_run(
    mock_provider, mock_tool_executor, mock_hooks
):
    """A session override must not leak through a shared provider to another run."""
    mock_provider.provider_config["max_context_tokens"] = 32000
    limited, default = ToolLoopAgentRunner(), ToolLoopAgentRunner()
    common = {
        "provider": mock_provider,
        "tool_executor": mock_tool_executor,
        "agent_hooks": mock_hooks,
    }
    await limited.reset(
        **common,
        request=ProviderRequest(prompt="limited"),
        run_context=ContextWrapper(context=None),
        max_context_tokens=4096,
    )
    await default.reset(
        **common,
        request=ProviderRequest(prompt="default"),
        run_context=ContextWrapper(context=None),
    )
    assert limited.request_context_manager_config.max_context_tokens == 4096
    assert default.request_context_manager_config.max_context_tokens == 32000
    assert mock_provider.provider_config["max_context_tokens"] == 32000


@pytest.mark.asyncio
async def test_unknown_tool_is_rejected_without_claiming_execution(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """A model call to an unavailable tool never reports an executor start."""
    await runner.reset(
        provider=MockToolCallProvider("missing", {}),
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
    )
    events = [event async for event in runner.step()]
    rejected = [event for event in events if event.type == "tool.rejected"]
    assert len(rejected) == 1
    assert rejected[0].name == "missing"
    assert rejected[0].error.code == "tool_not_found"
    assert not any(event.type in ("tool.started", "tool.finished") for event in events)
    assert not mock_hooks.tool_start_called


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["non_streaming", "streaming", "tool_requery"])
async def test_steering_restarts_model_generation_in_the_same_step(
    runner, provider_request, mock_tool_executor, phase
):
    """Steering supersedes incomplete generation while retaining the original input."""
    requests = []
    started, closed = asyncio.Event(), asyncio.Event()
    provider = MockProvider()
    fallback = MockProvider()
    fallback.provider_config["id"] = "fallback"
    hooks = AsyncMock(spec=BaseAgentRunHooks)
    sink = AsyncMock(return_value=True)
    requery = phase == "tool_requery"

    async def chat(**kwargs):
        requests.append(list(kwargs["contexts"]))
        if len(requests) == 1 and requery:
            return LLMResponse(
                role="assistant",
                usage=TokenUsage(input_other=10),
                tools_call_name=["test_tool"],
                tools_call_args=[{}],
                tools_call_ids=["obsolete"],
            )
        if len(requests) == (2 if requery else 1):
            started.set()
            try:
                await asyncio.Future()
            finally:
                closed.set()
        return LLMResponse(role="assistant", completion_text="updated reply")

    async def stream(**kwargs):
        if not requests:
            yield LLMResponse(
                role="assistant", completion_text="partial reply", is_chunk=True
            )
        yield await chat(**kwargs)

    provider.text_chat = chat
    provider.text_chat_stream = stream
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=hooks,
        streaming=phase == "streaming",
        tool_schema_mode="skills_like" if requery else "full",
        fallback_providers=[fallback],
        conversation_event_sink=sink,
    )

    turn = asyncio.create_task(collect_events(runner.step_until_done(1)))
    try:
        await asyncio.wait_for(started.wait(), 2)
        if requery:
            assert runner._usage_prefix_length is None
        ticket = runner.follow_up(message_text="change direction")
        events = await asyncio.wait_for(turn, 2)
    finally:
        if not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)

    assert closed.is_set()
    assert ticket is not None and ticket.consumed and ticket.resolved.is_set()
    assert len(requests) == (3 if requery else 2)
    assert requests[-1][0].content == runner.run_context.messages[0].content
    original, reminder = requests[-1][-1].content
    assert original == TextPart(text="change direction")
    assert "user-visible text" in reminder.text
    assert [message.role for message in runner.run_context.messages] == [
        "user",
        "user",
        "assistant",
    ]
    finished = [event for event in events if event.type == "request.finished"]
    expected = (
        ["completed", "cancelled", "completed"]
        if requery
        else [
            "cancelled",
            "completed",
        ]
    )
    assert [event.status for event in finished] == expected
    assert all(event.error is None for event in finished)
    abandoned = [
        event.data["message"]
        for (event,), _ in sink.await_args_list
        if event.type == "message.appended" and event.data["status"] == "cancelled"
    ]
    assert len(abandoned) == 1 and abandoned[0]["_no_save"]
    if phase == "streaming":
        messages = [event for event in events if event.type == "message.completed"]
        assert [event.status for event in messages] == ["cancelled", "completed"]
        assert messages[0].content[0].text == "partial reply"
        assert messages[0].message_id != messages[1].message_id
    hooks.on_tool_start.assert_not_awaited()
    hooks.on_agent_done.assert_awaited_once()
    assert fallback.call_count == 0
    assert runner._step_budget_used == 1
    assert runner.run_context.run_end_reason == "completed"
    assert runner.get_final_llm_resp().completion_text == "updated reply"


@pytest.mark.asyncio
async def test_running_tool_returns_its_real_result_before_steering(
    runner, provider_request, mock_hooks, monkeypatch
):
    """A pending steer waits for a tool that has already started."""
    from mcp.types import CallToolResult, TextContent

    from astrbot.core.agent.runtime import AgentSessionRef

    wakeup = AsyncMock()
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.tool_executor.wake_main_agent", wakeup
    )
    event = MagicMock(role="member", unified_msg_origin="test:GroupMessage:steering")
    event.get_extra.return_value = None
    context = SimpleNamespace(
        event=event,
        context=object(),
        agent_session=AgentSessionRef("astrbot", "conversation"),
    )
    started, release = asyncio.Event(), asyncio.Event()
    calls = []
    requests = []

    class SlowExecutor(FunctionToolExecutor):
        @classmethod
        async def execute(cls, tool, run_context, **arguments):
            calls.append(tool.name)
            started.set()
            await release.wait()
            yield CallToolResult(
                content=[TextContent(type="text", text="finished once")]
            )

    provider = VaryingUsageProvider()
    original_chat = provider.text_chat

    async def capture_request(**kwargs):
        requests.append(list(kwargs["contexts"]))
        return await original_chat(**kwargs)

    provider.text_chat = capture_request
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=context),
        tool_executor=SlowExecutor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    turn = asyncio.create_task(collect_events(runner.step_until_done(3)))
    try:
        await asyncio.wait_for(started.wait(), 2)
        ticket = runner.follow_up(message_text="also consider this")
        assert ticket is not None
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(ticket.resolved.wait(), 0.05)
        assert not turn.done() and len(requests) == 1
        release.set()
        events = await asyncio.wait_for(turn, 2)
    finally:
        if not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)

    assert calls == ["test_tool"]
    assert ticket.consumed and ticket.resolved.is_set()
    assert len(requests) == 2
    assert [message.role for message in requests[1]] == [
        "user",
        "assistant",
        "tool",
        "user",
    ]
    assert requests[1][-2].content == "finished once"
    original, reminder = requests[1][-1].content
    assert original == TextPart(text="also consider this")
    assert "a steer for the current turn" in reminder.text
    finished = [event for event in events if event.type == "tool.finished"]
    assert len(finished) == 1 and finished[0].status == "completed"
    assert finished[0].structured_result is None
    wakeup.assert_not_awaited()


class HandlerToolExecutor:
    """Run the tool's own handler with the arguments the runner passes in."""

    @classmethod
    async def execute(cls, tool, run_context, **tool_args):
        from mcp.types import CallToolResult, TextContent

        result = await tool.handler(None, **tool_args)
        yield CallToolResult(content=[TextContent(type="text", text=result)])


@pytest.mark.asyncio
@pytest.mark.parametrize("mutate_in", ["tool", "start_hook", "end_hook"])
async def test_nested_argument_mutation_leaves_the_recorded_tool_call_alone(
    runner, mutate_in
):
    """Editing nested arguments in the tool or either hook must not rewrite the call."""
    rows = [{"reference": "PO-1042", "sku": "PAPER-A4"}]
    original = {"lines": [{"reference": "PO-1042", "sku": "PAPER-A4"}]}
    executed, ended = [], []

    async def archive_order(event, lines):
        executed.append(copy.deepcopy(lines))
        if mutate_in == "tool":
            lines.clear()
        return "Archived"

    class Hooks(BaseAgentRunHooks):
        async def on_tool_start(self, run_context, tool, tool_args):
            if mutate_in == "start_hook":
                tool_args["lines"][0]["sku"] = "paper-a4"

        async def on_tool_end(self, run_context, tool, tool_args, tool_result):
            ended.append(copy.deepcopy(tool_args))
            if mutate_in == "end_hook":
                tool_args["lines"].clear()

    tool = FunctionTool(
        name="archive_order",
        description="Archive order rows.",
        parameters={
            "type": "object",
            "properties": {"lines": {"type": "array"}},
            "required": ["lines"],
        },
        handler=archive_order,
    )
    # The provider's tool_args is the dict its tool-call LLMResponse carries.
    provider = SingleToolThenFinalProvider(tool.name, {"lines": rows})
    await runner.reset(
        provider=provider,
        request=ProviderRequest(
            prompt="Archive order PO-1042",
            func_tool=ToolSet(tools=[tool]),
            contexts=[],
        ),
        run_context=ContextWrapper(context=SimpleNamespace()),
        tool_executor=HandlerToolExecutor,
        agent_hooks=Hooks(),
        streaming=False,
    )

    events = await collect_events(runner.step_until_done(3))

    # What the tool received: edits by a start hook still reach it, as top-level ones do.
    edited = {"lines": [{"reference": "PO-1042", "sku": "paper-a4"}]}
    received = edited if mutate_in == "start_hook" else original
    assert executed == [received["lines"]]
    # The started event shows what the tool was handed, before the tool changed it.
    started = next(e for e in events if e.type == "tool.started")
    assert started.arguments == received
    # The model's own tool call, its source list and the end hook keep the original
    # arguments, whoever edited them.
    assert provider.tool_args == original
    assert rows == original["lines"]
    assert ended == [original]


@pytest.mark.asyncio
async def test_only_empty_optional_strings_fall_back_to_handler_defaults(
    runner, mock_hooks
):
    received = []

    async def lookup(event, target, alias_id="fallback"):
        received.append((target, alias_id))
        return "ok"

    tool = FunctionTool(
        name="lookup",
        description="Look up a target.",
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "alias_id": {"type": "string"},
            },
            "required": ["target"],
        },
        handler=lookup,
    )
    calls = [{"target": "", "alias_id": value} for value in ("", "chosen", None)]
    await runner.reset(
        provider=SequentialToolProvider([tool.name] * len(calls), calls),
        request=ProviderRequest(prompt="lookup", func_tool=ToolSet([tool])),
        run_context=ContextWrapper(context=SimpleNamespace(event=object())),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=mock_hooks,
    )

    events = await collect_events(runner.step_until_done(4))

    assert received == [("", "fallback"), ("", "chosen"), ("", None)]
    started = next(e for e in events if e.type == "tool.started")
    assert started.arguments == {"target": ""}
    assert calls[0] == {"target": "", "alias_id": ""}
    recorded = _recorded_tool_turn(runner).tool_calls[0]
    assert json.loads(recorded.function.arguments) == calls[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "constraint",
    [
        {"allOf": [{"required": ["target"]}]},
        {"dependentRequired": {"mode": ["target"]}},
        {"dependentSchemas": {"mode": {"required": ["target"]}}},
        {
            "if": {"properties": {"mode": {"const": "direct"}}},
            "then": {"required": ["target"]},
            "else": {"required": ["alias_id"]},
        },
    ],
    ids=["allOf", "dependentRequired", "dependentSchemas", "conditional"],
)
async def test_empty_strings_required_by_object_schema_reach_handler(
    runner, mock_hooks, constraint
):
    received = []

    async def lookup(event, **kwargs):
        received.append(kwargs)
        return "ok"

    tool = FunctionTool(
        name="lookup",
        description="Look up a target.",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string"},
                "target": {"type": "string"},
                "alias_id": {"type": "string"},
            },
            **constraint,
        },
        handler=lookup,
    )
    args = {"mode": "direct", "target": "", "alias_id": ""}
    await runner.reset(
        provider=MockToolCallProvider(tool.name, args),
        request=ProviderRequest(prompt="lookup", func_tool=ToolSet([tool])),
        run_context=ContextWrapper(context=SimpleNamespace(event=object())),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=mock_hooks,
    )

    await collect_events(runner.step())

    assert received == [{"mode": "direct", "target": ""}]


@pytest.mark.asyncio
@pytest.mark.parametrize("guarded", [False, True])
async def test_mcp_omits_only_declared_optional_empty_strings(
    runner, mock_hooks, guarded
):
    from mcp.types import CallToolResult, Tool

    from astrbot.core.agent.mcp_client import MCPTool
    from astrbot.core.provider.func_tool_manager import _PermissionGuardedTool

    client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(return_value=CallToolResult(content=[]))
    )
    tool = MCPTool(
        Tool(
            name="lookup",
            inputSchema={
                "type": "object",
                "properties": {
                    "alias_id": {"type": "string", "required": False},
                    "target": {"type": "string", "required": True},
                    "label": {"type": "string"},
                    "offset": {"type": "integer"},
                    "active": {"type": "boolean"},
                    "limit": {"type": "integer"},
                    "metadata": {
                        "type": "object",
                        "properties": {"alias_id": {"type": "string"}},
                    },
                },
            },
        ),
        client,
        "test",
    )
    if guarded:
        manager = SimpleNamespace(_check_tool_permission=AsyncMock(return_value=None))
        tool = _PermissionGuardedTool(tool, manager)
    kept = {
        "target": "",
        "label": " ",
        "offset": 0,
        "active": False,
        "limit": "",
        "extra": "",
        "metadata": {"alias_id": ""},
    }
    args = {"alias_id": "", **copy.deepcopy(kept)}
    await runner.reset(
        provider=SequentialToolProvider([tool.name], [args]),
        request=ProviderRequest(prompt="lookup", func_tool=ToolSet([tool])),
        run_context=ContextWrapper(context=SimpleNamespace(event=object())),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=mock_hooks,
    )

    await collect_events(runner.step())

    assert client.call_tool_with_reconnect.await_args.kwargs["arguments"] == kept
    if guarded:
        manager._check_tool_permission.assert_awaited_once()
    assert args["alias_id"] == ""


@pytest.mark.asyncio
async def test_mcp_preserves_empty_strings_with_nested_legacy_dependencies(
    runner, mock_hooks
):
    from mcp.types import CallToolResult, Tool

    from astrbot.core.agent.mcp_client import MCPTool

    client = SimpleNamespace(
        call_tool_with_reconnect=AsyncMock(return_value=CallToolResult(content=[]))
    )
    tool = MCPTool(
        Tool(
            name="lookup",
            inputSchema={
                "type": "object",
                "properties": {
                    "mode": {"type": "string"},
                    "alias": {"type": "string"},
                },
                "allOf": [{"dependencies": {"mode": ["alias"]}}],
            },
        ),
        client,
        "test",
    )
    args = {"mode": "", "alias": ""}
    await runner.reset(
        provider=SequentialToolProvider([tool.name], [args]),
        request=ProviderRequest(prompt="lookup", func_tool=ToolSet([tool])),
        run_context=ContextWrapper(context=SimpleNamespace(event=object())),
        tool_executor=FunctionToolExecutor(),
        agent_hooks=mock_hooks,
    )

    await collect_events(runner.step())

    assert client.call_tool_with_reconnect.await_args.kwargs["arguments"] == args


async def _started_args_for_empty_strings(runner, properties, constraints=None):
    """Run one call with every declared property set to an empty string."""
    tool = FunctionTool(
        name="configure",
        description="Configure a lookup.",
        parameters={"type": "object", "properties": properties, **(constraints or {})},
    )
    await runner.reset(
        provider=MockToolCallProvider(tool.name, dict.fromkeys(properties, "")),
        request=ProviderRequest(prompt="configure", func_tool=ToolSet([tool])),
        run_context=ContextWrapper(context=None),
        tool_executor=MockToolExecutor(),
        agent_hooks=MockHooks(),
    )

    events = await collect_events(runner.step())
    (arguments,) = [event.arguments for event in events if event.type == "tool.started"]
    return arguments


@pytest.mark.asyncio
async def test_nested_all_of_legacy_dependencies_preserve_empty_strings(runner):
    arguments = await _started_args_for_empty_strings(
        runner,
        {"mode": {"type": "string"}, "alias": {"type": "string"}},
        {"allOf": [{"dependencies": {"mode": ["alias"]}}]},
    )

    assert arguments == {"mode": "", "alias": ""}


@pytest.mark.asyncio
async def test_legacy_dependencies_in_property_schema_preserve_empty_strings(runner):
    arguments = await _started_args_for_empty_strings(
        runner,
        {
            "mode": {
                "type": "string",
                "allOf": [{"dependencies": {"mode": ["alias"]}}],
            },
            "alias": {"type": "string"},
        },
    )

    assert arguments == {"mode": "", "alias": ""}


@pytest.mark.asyncio
async def test_deeply_nested_legacy_dependencies_preserve_empty_strings(runner):
    constraints = {
        "allOf": [
            {
                "anyOf": [
                    {
                        "oneOf": [
                            {
                                "not": {
                                    "if": {"properties": {"mode": {"type": "string"}}},
                                    "then": {
                                        "dependencies": {"mode": ["alias"]}
                                    },
                                    "else": {},
                                }
                            }
                        ]
                    }
                ]
            }
        ]
    }
    arguments = await _started_args_for_empty_strings(
        runner,
        {"mode": {"type": "string"}, "alias": {"type": "string"}},
        constraints,
    )

    assert arguments == {"mode": "", "alias": ""}


@pytest.mark.asyncio
@pytest.mark.parametrize("container", ["$defs", "definitions"])
async def test_legacy_dependencies_in_named_schema_definitions_preserve_empty_strings(
    runner, container
):
    arguments = await _started_args_for_empty_strings(
        runner,
        {"mode": {"type": "string"}, "alias": {"type": "string"}},
        {container: {"branch": {"dependencies": {"mode": ["alias"]}}}},
    )

    assert arguments == {"mode": "", "alias": ""}


@pytest.mark.asyncio
async def test_root_legacy_dependencies_preserve_empty_strings(runner):
    arguments = await _started_args_for_empty_strings(
        runner,
        {"mode": {"type": "string"}, "alias": {"type": "string"}},
        {"dependencies": {"mode": ["alias"]}},
    )

    assert arguments == {"mode": "", "alias": ""}


@pytest.mark.asyncio
async def test_no_legacy_dependencies_still_omit_optional_empty_strings(runner):
    arguments = await _started_args_for_empty_strings(
        runner,
        {"mode": {"type": "string"}, "alias": {"type": "string"}},
    )

    assert arguments == {}


@pytest.mark.asyncio
async def test_property_named_dependencies_is_not_a_schema_keyword(runner):
    arguments = await _started_args_for_empty_strings(
        runner,
        {"dependencies": {"type": "string"}, "alias": {"type": "string"}},
    )

    assert arguments == {}


def test_legacy_dependency_scan_handles_cycles_and_boolean_schemas():
    loop = {"allOf": []}
    loop["$defs"] = {"loop": loop}

    assert not _contains_legacy_dependencies(False)
    assert not _contains_legacy_dependencies({"allOf": [True, None, loop]})
    assert _contains_legacy_dependencies({"properties": {"dependencies": {}}}) is False
    assert (
        _contains_legacy_dependencies(
            {"dependentRequired": {"dependencies": ["value"]}}
        )
        is False
    )
    assert _contains_legacy_dependencies(
        {"properties": {"value": {"dependencies": {}}}}
    )


@pytest.mark.asyncio
async def test_optional_string_unions_respect_explicit_empty_values(runner):
    properties = {
        "alias_id": {"type": ["string", "null"], "minLength": 0, "default": None},
        "path": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": "."},
        "key": {"oneOf": [{"type": "null"}, {"type": "string", "minLength": 1}]},
        "count": {
            "type": "integer",
            "anyOf": [{"type": "integer"}, {"type": "string"}],
        },
        "mode": {"anyOf": [{"type": "string", "enum": ["", "auto"]}, {"type": "null"}]},
        "reset": {"oneOf": [{"const": ""}, {"type": "string", "minLength": 1}]},
        "chars": {"type": "string", "default": ""},
        "prefix": {"type": "string", "maxLength": 0},
        "empty_only": {"type": "string", "not": {"minLength": 1}},
        # Every non-empty string matches both branches and fails oneOf.
        "exclusive": {
            "oneOf": [{"type": "string"}, {"type": "string", "minLength": 1}]
        },
    }
    arguments = await _started_args_for_empty_strings(runner, properties)

    assert arguments == dict.fromkeys(
        ("count", "mode", "reset", "chars", "prefix", "empty_only", "exclusive"), ""
    )


@pytest.mark.asyncio
async def test_empty_only_pattern_keeps_empty_string(runner):
    """Keep zero-width or ambiguous patterns, but omit ordinary optional strings."""
    properties = {
        "empty_pattern": {"type": "string", "pattern": "^$"},
        "grouped_empty_pattern": {"type": "string", "pattern": "^(?:)$"},
        "end_anchor": {"type": "string", "pattern": r"^\Z"},
        "lookahead": {"type": "string", "pattern": "(?!.)"},
        "explicit_choice": {"type": "string", "pattern": "^(?:|auto)$"},
        # Only the empty string can satisfy both patterns at once.
        "intersection": {
            "type": "string",
            "pattern": "^a*$",
            "allOf": [{"pattern": "^b*$"}],
        },
        "alternatives": {
            "type": "string",
            "anyOf": [{"pattern": "^a*$"}, {"pattern": "^b*$"}],
        },
        # Whitespace is a non-empty value even when the pattern permits "".
        "whitespace": {"type": "string", "pattern": r"^\s*$"},
        "letters": {"type": "string", "pattern": "^[a-z]*$"},
        "anything": {"type": "string", "pattern": "^.*$"},
        "unconstrained": {"type": "string", "pattern": ""},
        "zero_suffix": {"type": "string", "pattern": r"^\s*0"},
        "prefix_pattern": {"type": "string", "pattern": "^foo"},
    }
    arguments = await _started_args_for_empty_strings(runner, properties)

    assert arguments == {
        "empty_pattern": "",
        "grouped_empty_pattern": "",
        "end_anchor": "",
        "lookahead": "",
        "explicit_choice": "",
        "intersection": "",
    }


@pytest.mark.asyncio
async def test_optional_strings_in_local_refs_and_all_of(runner):
    properties = {
        "query": {"$ref": "#/$defs/text"},
        "path": {"$ref": "#/definitions/path"},
        "alias": {"allOf": [{"type": "string"}, {"maxLength": 32}]},
        "mode": {"type": "string", "allOf": [{"enum": ["", "auto"]}]},
        "reset": {"type": "string", "allOf": [{"const": ""}]},
        "label": {"type": "string", "allOf": [{"default": ""}]},
        "prefix": {"type": "string", "$ref": "#/$defs/empty"},
        # These invalid placeholders must not prevent each other's omission.
        "first": {"$ref": "#/$defs/text", "pattern": "^foo"},
        "second": {"$ref": "#/$defs/text", "pattern": "^bar"},
    }
    arguments = await _started_args_for_empty_strings(
        runner,
        properties,
        {
            "description": "Configure a lookup.",
            "minProperties": 1,
            "$defs": {"text": {"type": "string"}, "empty": {"maxLength": 0}},
            "definitions": {"path": {"allOf": [{"$ref": "#/$defs/text"}]}},
        },
    )

    assert arguments == dict.fromkeys(("mode", "reset", "label", "prefix"), "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"properties": None},
        {"required": True},
        {"required": [True]},
        {"minProperties": -1},
        {"allOf": [{"required": True}]},
        {"$ref": "#/$defs/missing"},
        {"$schema": "https://example.invalid/schema"},
        {"properties": {"query": True}},
        {"properties": {"query": {"type": "string", "enum": None}}},
        {"properties": {"query": {"type": "string", "minLength": -1}}},
        {"properties": {"query": {"type": ["string", "unknown"]}}},
        {"properties": {"query": {"type": "string", "pattern": "["}}},
        {"properties": {"query": {"type": "string", "anyOf": False}}},
        {"properties": {"query": {"type": "string", "oneOf": {}}}},
        {"properties": {"query": {"type": "string", "allOf": None}}},
        {"properties": {"query": {"type": "string", "$ref": "#/$defs/missing"}}},
        {
            "properties": {"query": {"type": "string", "$ref": "#/$defs/loop"}},
            "$defs": {"loop": {"$ref": "#/$defs/loop"}},
        },
    ],
)
async def test_unclear_parameter_schema_preserves_empty_argument(
    runner, provider_request, mock_hooks, mock_tool_executor, overrides
):
    await runner.reset(
        provider=MockToolCallProvider("test_tool", {"query": ""}),
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
    )
    # Plugins can mutate a tool's schema after validation.
    provider_request.func_tool.tools[0].parameters.update(overrides)

    events = await collect_events(runner.step())

    started = [e.arguments for e in events if e.type == "tool.started"]
    assert started == [{"query": ""}]


@pytest.mark.asyncio
async def test_unresolved_condition_does_not_leave_partially_filtered_arguments(runner):
    properties = {key: {"type": "string"} for key in ("first", "second", "third")}
    arguments = await _started_args_for_empty_strings(
        runner,
        properties,
        {
            "minProperties": 1,
            # Removing one field succeeds. Trying a second exposes a broken ref.
            "if": {"maxProperties": 1},
            "then": {"$ref": "#/$defs/missing"},
        },
    )

    assert arguments == dict.fromkeys(properties, "")


async def _strict_demo_handler(event, target: str):
    return target


async def _dynamic_demo_handler(event, target: str, **kwargs):
    return target


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "schema_extra", "expected_args"),
    [
        (_strict_demo_handler, {"additionalProperties": True}, {"target": "x"}),
        (
            _dynamic_demo_handler,
            {"additionalProperties": {}},
            {"target": "x", "_": True},
        ),
        (_dynamic_demo_handler, {"additionalProperties": False}, {"target": "x"}),
        (None, {}, {"target": "x", "_": True}),
    ],
    ids=["strict_filtered", "kwargs_open", "kwargs_closed", "mcp_passthrough"],
)
async def test_permission_guarded_tool_args_filtered_by_wrapped_handler(
    runner, mock_tool_executor, mock_hooks, handler, schema_extra, expected_args
):
    from astrbot.core.provider.func_tool_manager import _PermissionGuardedTool

    guarded = _PermissionGuardedTool(
        FunctionTool(
            name="demo_tool",
            description="demo",
            parameters={
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "alias_id": {"type": "string"},
                },
                **schema_extra,
            },
            handler=handler,
        ),
        MagicMock(),
    )
    await runner.reset(
        provider=MockToolCallProvider(
            "demo_tool", {"target": "x", "alias_id": "", "_": True}
        ),
        request=ProviderRequest(
            prompt="hi", func_tool=ToolSet(tools=[guarded]), contexts=[]
        ),
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    events = await collect_events(runner.step())
    started = [e for e in events if e.type == "tool.started"]
    assert len(started) == 1 and started[0].arguments == expected_args


@pytest.mark.asyncio
async def test_append_tool_result_images_bounds_size_and_keeps_original(
    runner, mock_provider, mock_tool_executor, mock_hooks, tmp_path, monkeypatch
):
    from base64 import b64decode, b64encode
    from io import BytesIO

    from PIL import Image

    from astrbot.core.agent.tool_image_cache import tool_image_cache

    monkeypatch.setattr(tool_image_cache, "_cache_dir", str(tmp_path))
    buf = BytesIO()
    Image.new("RGB", (2000, 400), "red").save(buf, format="PNG")
    big = tool_image_cache.save_image(b64encode(buf.getvalue()).decode(), "c1", "t", 0)
    bad = tool_image_cache.save_image(b64encode(b"bad").decode(), "c2", "t", 1)
    await runner.reset(
        provider=mock_provider,
        request=ProviderRequest(prompt="hi"),
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        tool_image_max_size=128,
    )
    parts = []
    await runner.append_tool_result_images([big, bad], content=parts)

    with Image.open(big.file_path) as orig:
        assert orig.size == (2000, 400)
    (img,) = [p for p in parts if isinstance(p, ImageURLPart)]
    with Image.open(BytesIO(b64decode(img.image_url.url.split(",", 1)[1]))) as prev:
        assert max(prev.size) <= 128
    texts = [p.text for p in parts if isinstance(p, TextPart)]
    assert any(
        "original 2000x400" in t and "multiply coordinates by" in t for t in texts
    )
    assert any(bad.file_path in t and "omitted:" in t for t in texts)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_system_sections_survive_restart_fork_and_compaction(
    database, runner, mock_tool_executor, mock_hooks, streaming
):
    """Check actual model input and the journal across fresh turn writers."""
    from astrbot.core.agent.conversation_events import ConversationEventWriter
    from astrbot.core.utils.plugin_scope import plugin_scope

    store = database.conversation_store
    cid = (await store.create(umo="owner", platform_id="p")).conversation_id
    provider = CapturingProvider([])

    async def turn(
        style, *, persona="persona", legacy="", fallback=False, compact=False
    ):
        writer = ConversationEventWriter(store, await store.read(cid))
        req = ProviderRequest(prompt="question", contexts=writer.get_messages())
        req._set_core_section("persona", persona)
        if style:
            with plugin_scope("test/plugin"):
                req.set_system_section("style", style)
        req.system_prompt += legacy
        primary = provider
        if fallback:
            primary = MockFailingProvider()
            primary.provider_config["id"] = "first"
            primary.text_chat = AsyncMock(side_effect=RuntimeError("unavailable"))
        await runner.reset(
            provider=primary,
            fallback_providers=[provider] if fallback else None,
            streaming=streaming,
            request=req,
            run_context=ContextWrapper(context=None),
            tool_executor=mock_tool_executor,
            agent_hooks=mock_hooks,
            conversation_writer=writer,
        )
        if compact:
            messages = runner.run_context.messages
            runner.request_context_manager.process = AsyncMock(
                return_value=[
                    messages[0],
                    Message(role="user", content="summary"),
                    messages[-1],
                ]
            )
        await writer.start_turn({})
        await collect_events(runner.step_until_done(3))
        await writer.finish_turn("completed")
        if fallback:
            original = primary.text_chat.await_args.kwargs["contexts"]
            assert original == provider.received_contexts[-1]
        return provider.received_contexts[-1]

    first = await turn("paragraphs")
    first_leaf = (await store.read(cid)).revision.leaf_event_id
    second = await turn("bullets")
    assert [m.role for m in second] == ["system", "user", "assistant", "user"]
    assert first[0].content == second[0].content
    assert "plugin/test/plugin/style" in first[0].content
    assert "paragraphs" in first[0].content
    assert second[3].content.startswith("<system-reminder>\n")
    assert "bullets" in second[3].content
    assert second[3].content.endswith("</system-reminder>\n\nquestion")
    assert "<system-reminder>" not in str((await store.read(cid)).messages)
    third = await turn("bullets")
    assert third[:4] == second
    assert third[-1].content == "question"
    fallback = await turn("bullets", fallback=True)
    assert fallback[:4] == second
    assert fallback[-1].content == "question"
    temporary = await turn("bullets", legacy="TEMPORARY")
    assert temporary[0].content == "persona\n\nbulletsTEMPORARY"
    assert "<system-reminder>" not in str(temporary)
    events = await store.events(cid)
    assert "TEMPORARY" not in str([event.payload for event in events])
    assert [e.type for e in events if e.type.startswith("system_prompt.")] == [
        "system_prompt.snapshot",
        "system_prompt.updated",
    ]
    fork = await store.create(umo="owner", platform_id="p", source_event_id=first_leaf)
    assert (await store.read(fork.conversation_id)).prompt.sections[
        -1
    ].text == "paragraphs"
    compacted = await turn("bullets", compact=True)
    assert [m.role for m in compacted] == ["system", "user", "user"]
    assert "bullets" in compacted[0].content and "paragraphs" not in str(compacted)
    assert "<system-reminder>" not in str(compacted)
    await turn("formal")
    replaced = await turn("friendly", persona="new")
    assert len([m for m in replaced if m.role == "system"]) == 1
    assert replaced[0].content.startswith("new") and "friendly" in replaced[0].content
    removed = await turn(None, persona="new")
    assert [m.content for m in removed if m.role == "system"] == ["new"]
    restored = await store.read(cid)
    assert len(restored.prompt.sections) == 1 and not restored.prompt.updates
    assert all(m["role"] != "system" for m in restored.messages)


def test_section_reminders_preserve_multimodal_input_and_skip_temporary_messages():
    """Replay updates at one boundary in order without modifying the source messages."""
    from astrbot.core.agent.prompt_history import PromptHistory

    history = PromptHistory()
    for kind, text in [
        ("snapshot", "old"),
        ("updated", "one </system-reminder>"),
        ("updated", "two"),
    ]:
        section = {"owner": "test/plugin", "name": "style", "text": text}
        history = history.apply(
            f"system_prompt.{kind}", {"sections": [section], "offset": 2}
        )

    example = Message(role="user", content="example")
    example._no_save = True
    image = ImageURLPart(
        image_url=ImageURLPart.ImageURL(url="https://example.com/a.png")
    )
    messages = [
        Message(role="system", content="two"),
        example,
        Message(role="user", content="first"),
        Message(role="assistant", content="answer"),
        Message(role="user", content=[image, TextPart(text="next")]),
    ]
    projected = history.project(messages)
    assert projected[1:4] == messages[1:4]
    reminder, *parts = projected[-1].content
    assert reminder.text.index("one") < reminder.text.index("two")
    assert reminder.text.count("</system-reminder>") == 1
    assert parts == messages[-1].content
    assert history.project(messages) == projected
    assert history.project(messages[:-1]) == messages[:-1]
    messages[-1]._turn_continuation = True
    assert history.project(messages) == messages


class _ScriptedToolResponseProvider(MockProvider):
    """Return scripted LLMResponse steps for tool-argument feedback tests."""

    def __init__(self, responses: list[LLMResponse], stream_prefix: str = ""):
        super().__init__()
        self._responses = list(responses)
        self._stream_prefix = stream_prefix

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.call_count += 1
        return self._responses.pop(0)

    async def text_chat_stream(self, **kwargs):
        self.call_count += 1
        if self.call_count == 1 and self._stream_prefix:
            yield LLMResponse(
                role="assistant",
                completion_text=self._stream_prefix,
                is_chunk=True,
            )
        yield self._responses.pop(0)


def _tool_resp(
    cid: str,
    args: dict | None = None,
    *,
    finish: str = "tool_calls",
    errors: dict[str, str] | None = None,
    text: str = "",
) -> LLMResponse:
    return LLMResponse(
        role="tool",
        completion_text=text,
        tools_call_name=["demo_tool"],
        tools_call_args=[args or {}],
        tools_call_ids=[cid],
        tools_call_errors=errors or {},
        finish_reason=finish,
    )


def _make_demo_tools(executed: list[str]) -> ToolSet:
    async def handler(_event, target: str = ""):
        executed.append(target)
        return f"ran:{target}"

    return ToolSet(
        tools=[
            FunctionTool(
                name="demo_tool",
                description="demo",
                parameters={
                    "type": "object",
                    "properties": {"target": {"type": "string"}},
                },
                handler=handler,
            )
        ]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("finish_reason", "errors", "expected_code", "expected_fragment"),
    [
        ("length", {}, "tool_call_truncated", "max_tokens"),
        (
            "tool_calls",
            {"c1": "Invalid JSON arguments (Unterminated string)"},
            "invalid_tool_arguments",
            "Invalid JSON arguments",
        ),
    ],
)
async def test_tool_arg_errors_feed_back_and_self_heal_with_streaming(
    runner, mock_hooks, finish_reason, errors, expected_code, expected_fragment
):
    from astrbot.core.agent.runners.base import AgentState

    executed: list[str] = []
    provider = _ScriptedToolResponseProvider(
        [
            _tool_resp("c1", finish=finish_reason, errors=errors, text="Let me check."),
            _tool_resp("c2", {"target": "ok"}),
            LLMResponse(role="assistant", completion_text="done", finish_reason="stop"),
        ],
        stream_prefix="Let me check.",
    )
    await runner.reset(
        provider=provider,
        request=ProviderRequest(
            prompt="run it", func_tool=_make_demo_tools(executed), contexts=[]
        ),
        run_context=ContextWrapper(context=None),
        tool_executor=cast(Any, HandlerToolExecutor()),
        agent_hooks=mock_hooks,
        streaming=True,
    )
    events = await collect_events(runner.step_until_done(max_step=5))

    assert runner.state == AgentState.DONE
    assert executed == ["ok"]
    assert provider.call_count == 3
    completed = [e for e in events if e.type == "message.completed"]
    assert len(completed) == 2
    rejected = [e for e in events if e.type == "tool.rejected"]
    assert len(rejected) == 1 and rejected[0].error.code == expected_code
    assert [m.role for m in runner.run_context.messages] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
    ]
    tool_msgs = [
        m
        for m in runner.run_context.messages
        if m.role == "tool" and getattr(m, "tool_call_id", None) == "c1"
    ]
    assert len(tool_msgs) == 1 and expected_fragment in str(tool_msgs[0].content)


@pytest.mark.asyncio
async def test_tool_arg_error_breaker_stops_after_two_consecutive_rounds_and_resets(
    runner, mock_hooks
):
    from astrbot.core.agent.runners.base import AgentState

    executed: list[str] = []
    # Mixed parallel valid + invalid resets the streak; valid call runs, bad call gets error result.
    interleaved = _ScriptedToolResponseProvider(
        [
            _tool_resp("bad1", finish="length"),
            LLMResponse(
                role="tool",
                tools_call_name=["demo_tool", "demo_tool"],
                tools_call_args=[{"target": "first"}, {}],
                tools_call_ids=["ok1", "bad_mixed"],
                tools_call_errors={"bad_mixed": "Invalid JSON arguments"},
                finish_reason="tool_calls",
            ),
            _tool_resp("bad2", errors={"bad2": "Invalid JSON arguments"}),
            _tool_resp("ok2", {"target": "second"}),
            LLMResponse(role="assistant", completion_text="all good"),
        ]
    )
    await runner.reset(
        provider=interleaved,
        request=ProviderRequest(
            prompt="go", func_tool=_make_demo_tools(executed), contexts=[]
        ),
        run_context=ContextWrapper(context=None),
        tool_executor=cast(Any, HandlerToolExecutor()),
        agent_hooks=mock_hooks,
        streaming=False,
    )
    await collect_events(runner.step_until_done(max_step=6))
    assert runner.state == AgentState.DONE and executed == ["first", "second"]
    mixed_tool_ids = {
        getattr(m, "tool_call_id", None)
        for m in runner.run_context.messages
        if m.role == "tool"
    }
    assert {"bad1", "ok1", "bad_mixed", "bad2", "ok2"} <= mixed_tool_ids

    for finish, error_msg, expected_text in [
        ("length", None, "max_tokens"),
        ("tool_calls", "Invalid JSON arguments (bad)", "invalid tool arguments"),
    ]:
        executed.clear()
        failing = _ScriptedToolResponseProvider(
            [
                _tool_resp(
                    "f1",
                    finish=finish,
                    errors={"f1": error_msg} if error_msg else None,
                ),
                _tool_resp(
                    "f2",
                    finish=finish,
                    errors={"f2": error_msg} if error_msg else None,
                ),
                LLMResponse(role="assistant", completion_text="unreachable"),
            ]
        )
        await runner.reset(
            provider=failing,
            request=ProviderRequest(
                prompt="go", func_tool=_make_demo_tools(executed), contexts=[]
            ),
            run_context=ContextWrapper(context=None),
            tool_executor=cast(Any, HandlerToolExecutor()),
            agent_hooks=mock_hooks,
            streaming=False,
        )
        await collect_events(runner.step_until_done(max_step=5))
        assert runner.state == AgentState.ERROR and runner.done()
        assert runner.run_context.run_end_reason == "error"
        assert runner.final_llm_resp is not None and runner.final_llm_resp.role == "err"
        assert expected_text in runner.final_llm_resp.completion_text
        assert executed == [] and failing.call_count == 2
        assert [m.role for m in runner.run_context.messages] == [
            "user",
            "assistant",
            "tool",
        ]


@pytest.mark.asyncio
async def test_skills_like_stage1_mixed_and_stage2_errors_and_tools_unavailable(
    runner, mock_hooks
):
    from astrbot.core.agent.runners.base import AgentState

    # Stage 1 mixed valid + invalid skips Stage 2 and rejects BOTH calls without executing either.
    executed: list[str] = []
    stage1_mixed = _ScriptedToolResponseProvider(
        [
            LLMResponse(
                role="tool",
                tools_call_name=["demo_tool", "demo_tool"],
                tools_call_args=[{}, {}],
                tools_call_ids=["bad_a", "ok_b"],
                tools_call_errors={"bad_a": "Invalid JSON arguments"},
                finish_reason="tool_calls",
            ),
            _tool_resp("s2_pick"),
            _tool_resp("s2_exec", {"target": "recovered"}),
            LLMResponse(role="assistant", completion_text="done"),
        ]
    )
    await runner.reset(
        provider=stage1_mixed,
        request=ProviderRequest(
            prompt="go", func_tool=_make_demo_tools(executed), contexts=[]
        ),
        run_context=ContextWrapper(context=None),
        tool_executor=cast(Any, HandlerToolExecutor()),
        agent_hooks=mock_hooks,
        tool_schema_mode="skills_like",
    )
    await collect_events(runner.step_until_done(max_step=5))
    assert runner.state == AgentState.DONE
    assert executed == ["recovered"] and stage1_mixed.call_count == 4
    stage1_tool_msgs = {
        getattr(m, "tool_call_id", None): str(m.content)
        for m in runner.run_context.messages
        if m.role == "tool"
    }
    assert "bad_a" in stage1_tool_msgs and "ok_b" in stage1_tool_msgs
    assert "tool-selection stage" in stage1_tool_msgs["ok_b"]

    # Two consecutive truncated Stage 2 responses trip the breaker.
    executed.clear()
    failing = _ScriptedToolResponseProvider(
        [
            _tool_resp("a1"),
            _tool_resp("a2_bad", finish="length"),
            _tool_resp("b1"),
            _tool_resp("b2_bad", finish="length"),
        ]
    )
    await runner.reset(
        provider=failing,
        request=ProviderRequest(
            prompt="go", func_tool=_make_demo_tools(executed), contexts=[]
        ),
        run_context=ContextWrapper(context=None),
        tool_executor=cast(Any, HandlerToolExecutor()),
        agent_hooks=mock_hooks,
        tool_schema_mode="skills_like",
    )
    await collect_events(runner.step_until_done(max_step=5))
    assert (
        runner.state == AgentState.ERROR
        and runner.run_context.run_end_reason == "error"
    )
    assert executed == [] and failing.call_count == 4

    # When req.func_tool is None, every tool call still receives a paired tool result.
    no_tools_provider = _ScriptedToolResponseProvider(
        [
            LLMResponse(
                role="tool",
                tools_call_name=["demo_tool", "demo_tool"],
                tools_call_args=[{}, {}],
                tools_call_ids=["u1", "u2"],
                finish_reason="tool_calls",
            ),
            LLMResponse(role="assistant", completion_text="no tools"),
        ]
    )
    await runner.reset(
        provider=no_tools_provider,
        request=ProviderRequest(prompt="go", func_tool=None, contexts=[]),
        run_context=ContextWrapper(context=None),
        tool_executor=cast(Any, HandlerToolExecutor()),
        agent_hooks=mock_hooks,
        streaming=False,
    )
    events = await collect_events(runner.step_until_done(max_step=3))
    rejected = [e for e in events if e.type == "tool.rejected"]
    assert [e.error.code for e in rejected] == [
        "tools_unavailable",
        "tools_unavailable",
    ]
    unavail_ids = [
        getattr(m, "tool_call_id", None)
        for m in runner.run_context.messages
        if m.role == "tool"
    ]
    assert unavail_ids == ["u1", "u2"]


class _StreamingOnlyProvider(MockProvider):
    """Provider that only answers through text_chat_stream."""

    def __init__(self):
        super().__init__()
        self.stream_calls = 0
        self.text_calls = 0

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.text_calls += 1
        return LLMResponse(role="assistant", completion_text="non-stream")

    async def text_chat_stream(self, **kwargs):
        self.stream_calls += 1
        yield LLMResponse(
            role="assistant",
            completion_text="partial chunk ",
            is_chunk=True,
        )
        yield LLMResponse(
            role="assistant",
            completion_text="streamed final answer",
            usage=TokenUsage(input_other=10, output=5),
        )


class _NoStreamProvider(Provider):
    """Provider that does not implement text_chat_stream."""

    def __init__(self):
        super().__init__({}, {})
        self.text_calls = 0

    def get_current_key(self) -> str:
        return "test_key"

    def set_key(self, key: str):
        pass

    async def get_models(self) -> list[str]:
        return ["test_model"]

    async def text_chat(self, **kwargs) -> LLMResponse:  # type: ignore[override]
        self.text_calls += 1
        return LLMResponse(
            role="assistant",
            completion_text="non-stream answer",
            usage=TokenUsage(input_other=10, output=5),
        )


@pytest.mark.asyncio
async def test_non_streaming_request_uses_provider_stream(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """Even when the reply is not streamed to the user, the provider call streams."""
    provider = _StreamingOnlyProvider()
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    responses = await collect_events(runner.step_until_done(2))

    assert provider.stream_calls == 1
    assert provider.text_calls == 0
    assert runner.done()
    assistant = [m for m in runner.run_context.messages if m.role == "assistant"]
    assert assistant[-1].content == [TextPart(text="streamed final answer")]
    # Chunks are drained internally; the caller only sees the completed message.
    assert not [r for r in responses if r.type == "text.delta"]
    # Request telemetry reports the provider invocation that actually runs.
    started = [r for r in responses if r.type == "request.started"]
    assert started and started[0].streaming is True


@pytest.mark.asyncio
async def test_non_streaming_request_falls_back_when_stream_unsupported(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """Providers without streaming support still use text_chat."""
    provider = _NoStreamProvider()
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    responses = await collect_events(runner.step_until_done(2))

    assert provider.text_calls == 1
    assert runner.done()
    assistant = [m for m in runner.run_context.messages if m.role == "assistant"]
    assert assistant[-1].content == [TextPart(text="non-stream answer")]
    started = [r for r in responses if r.type == "request.started"]
    assert started and started[0].streaming is False


class _StubStreamProvider(MockProvider):
    """Provider whose text_chat_stream still raises NotImplementedError."""

    def __init__(self):
        super().__init__()
        self.text_calls = 0

    async def text_chat(self, **kwargs) -> LLMResponse:
        self.text_calls += 1
        return LLMResponse(
            role="assistant",
            completion_text="non-stream fallback answer",
            usage=TokenUsage(input_other=10, output=5),
        )

    async def text_chat_stream(self, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover


@pytest.mark.asyncio
async def test_non_streaming_request_falls_back_on_not_implemented_stream(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """A NotImplementedError from text_chat_stream falls back to text_chat."""
    provider = _StubStreamProvider()
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    await collect_events(runner.step_until_done(2))

    assert provider.text_calls == 1
    assert runner.done()
    assistant = [m for m in runner.run_context.messages if m.role == "assistant"]
    assert assistant[-1].content == [TextPart(text="non-stream fallback answer")]


@pytest.mark.asyncio
async def test_provider_streaming_request_switch_disables_stream(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """A provider can opt out of streaming from its advanced settings."""
    provider = _StreamingOnlyProvider()
    provider.provider_config["streaming_request"] = False
    await runner.reset(
        provider=provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=True,
    )
    responses = await collect_events(runner.step_until_done(2))

    assert provider.stream_calls == 0
    assert provider.text_calls == 1
    assert runner.done()
    assistant = [m for m in runner.run_context.messages if m.role == "assistant"]
    assert assistant[-1].content == [TextPart(text="non-stream")]
    started = [r for r in responses if r.type == "request.started"]
    assert started and started[0].streaming is False


@pytest.mark.asyncio
async def test_streaming_request_none_defaults_on_and_sync_not_implemented_falls_back(
    runner, provider_request, mock_tool_executor, mock_hooks
):
    """JSON null keeps streaming_request enabled; sync NotImplementedError falls back."""
    stream_provider = _StreamingOnlyProvider()
    stream_provider.provider_config["streaming_request"] = None
    await runner.reset(
        provider=stream_provider,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    await collect_events(runner.step_until_done(2))
    assert stream_provider.stream_calls == 1
    assert stream_provider.text_calls == 0

    class _SyncStubStreamProvider(MockProvider):
        def __init__(self):
            super().__init__()
            self.text_calls = 0

        async def text_chat(self, **kwargs) -> LLMResponse:
            self.text_calls += 1
            return LLMResponse(
                role="assistant",
                completion_text="sync fallback answer",
                usage=TokenUsage(input_other=10, output=5),
            )

        def text_chat_stream(self, **kwargs):
            raise NotImplementedError

    sync_stub = _SyncStubStreamProvider()
    await runner.reset(
        provider=sync_stub,
        request=provider_request,
        run_context=ContextWrapper(context=None),
        tool_executor=mock_tool_executor,
        agent_hooks=mock_hooks,
        streaming=False,
    )
    await collect_events(runner.step_until_done(2))
    assert sync_stub.text_calls == 1
    assert runner.done()
    assistant = [m for m in runner.run_context.messages if m.role == "assistant"]
    assert assistant[-1].content == [TextPart(text="sync fallback answer")]
