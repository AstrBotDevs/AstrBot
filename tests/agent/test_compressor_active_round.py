"""Regression: the summary compressor must not swallow the active tool round.

When the context is a mid-loop tool round (last message is ``tool`` or an
``assistant`` carrying ``tool_calls``) and the ratio budget would otherwise
summarise every round, the compressor keeps the original user request and the
last whole tool exchange exact, summarising only earlier steps.
"""
import pytest

from astrbot.core.agent.context.compressor import LLMSummaryCompressor
from astrbot.core.agent.message import Message
from astrbot.core.provider.entities import LLMResponse


class _MockProvider:
    provider_config = {"id": "mock", "modalities": None}

    def get_model(self):
        return "mock-summary-model"

    async def text_chat(self, contexts=None, request_max_retries=1):
        return LLMResponse(role="assistant", completion_text="摘要：用户排查磁盘。")


def _big():
    return "2026-12-07 19:00:00 INFO worker step ok\n" * 40


def _tool_call(cid, name="list_dir"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": "{}"}}


def _orphan_tool_ids(messages):
    seen = set()
    orphans = []
    for msg in messages:
        if msg.role == "assistant" and msg.tool_calls:
            for tc in msg.tool_calls:
                seen.add(tc.get("id") if isinstance(tc, dict) else tc.id)
        if msg.role == "tool" and msg.tool_call_id not in seen:
            orphans.append(msg.tool_call_id)
    return orphans


@pytest.mark.asyncio
async def test_active_tool_round_is_preserved():
    big = _big()
    messages = [
        Message(role="system", content="你是运维助手，请使用中文回复。"),
        Message(role="user", content="帮我排查磁盘占用"),
        Message(role="assistant", content=None, tool_calls=[_tool_call("c1")]),
        Message(role="tool", content=big, tool_call_id="c1"),
        Message(role="assistant", content=None, tool_calls=[_tool_call("c2")]),
        Message(role="tool", content=big, tool_call_id="c2"),
    ]
    compressor = LLMSummaryCompressor(_MockProvider(), keep_recent_ratio=0.15)
    out = await compressor(messages)

    roles = [m.role for m in out]
    assert "tool" in roles, f"active tool round was swallowed: {roles}"
    assert messages[1].content in [m.content for m in out], "original user request lost"
    assert _orphan_tool_ids(out) == []


@pytest.mark.asyncio
async def test_parallel_tool_group_is_not_split():
    big = _big()
    messages = [
        Message(role="system", content="你是运维助手，请使用中文回复。"),
        Message(role="user", content="帮我排查磁盘占用"),
        Message(role="assistant", content=None, tool_calls=[_tool_call("c1", "df_h"),
                                                            _tool_call("c2", "ps_mem")]),
        Message(role="tool", content=big, tool_call_id="c1"),
        Message(role="tool", content=big, tool_call_id="c2"),
    ]
    compressor = LLMSummaryCompressor(_MockProvider(), keep_recent_ratio=0.15)
    out = await compressor(messages)

    assert _orphan_tool_ids(out) == [], "assistant(tool_calls) was split from its tool results"


@pytest.mark.asyncio
async def test_summary_template_is_language_neutral():
    messages = [
        Message(role="system", content="你是运维助手，请使用中文回复。"),
        Message(role="user", content="帮我排查磁盘占用"),
        Message(role="assistant", content=None, tool_calls=[_tool_call("c1")]),
        Message(role="tool", content=_big(), tool_call_id="c1"),
    ]
    compressor = LLMSummaryCompressor(_MockProvider(), keep_recent_ratio=0.15)
    out = await compressor(messages)
    joined = "\n".join(m.content for m in out if isinstance(m.content, str))

    assert "Our previous history conversation summary" not in joined
    assert "Acknowledged the summary of our previous conversation history" not in joined
    assert "<conversation_summary>" in joined
    assert "<summary_acknowledged/>" in joined
