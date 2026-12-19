"""DSML text tool calls must be restored to native tool calls.

Some DeepSeek-compatible endpoints emit tool calls as DSML markup in
``content`` instead of the OpenAI ``tool_calls`` field. The foreground
agent loop only understands native tool calls, so without this guard the
raw markup is delivered to the user as an ordinary reply.
"""

import pytest
from openai.types.chat.chat_completion import ChatCompletion

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.provider.dsml_tool_calls import (
    canonical_tool_name,
    parse_dsml_tool_calls,
    strip_dsml_markup,
)
from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial

# Exactly the shape observed in the wild: doubled delimiters and
# closing tags written without a slash.
DEGRADED_DSML = """<｜｜DSML｜｜ calls>
<｜｜DSML｜｜ invoke name="mcpars-wikipaint_search">
<｜｜DSML｜｜ parameter name="query" string="true">衣褶 褶皱 布料 画法<｜｜DSML｜｜ parameter>
</｜｜DSML｜｜ invoke>
</｜｜DSML｜｜ calls>"""

# The official DeepSeek shape uses single delimiters.
OFFICIAL_DSML = """<｜DSML｜tool_calls>
<｜DSML｜invoke name="paint_search">
<｜DSML｜parameter name="query" string="true">色彩 光线<｜DSML｜parameter>
</｜DSML｜invoke>
</｜DSML｜tool_calls>"""


def test_parse_degraded_dsml_call():
    calls = parse_dsml_tool_calls(DEGRADED_DSML)
    assert len(calls) == 1
    assert calls[0].name == "mcpars-wikipaint_search"
    assert calls[0].arguments == {"query": "衣褶 褶皱 布料 画法"}


def test_parse_official_dsml_call():
    calls = parse_dsml_tool_calls(OFFICIAL_DSML)
    assert len(calls) == 1
    assert calls[0].name == "paint_search"
    assert calls[0].arguments == {"query": "色彩 光线"}


def test_parse_ignores_ordinary_text():
    assert parse_dsml_tool_calls("这是一段普通正文，里面没有工具调用。") == []
    assert parse_dsml_tool_calls("讨论 <｜DSML｜> 这种标记本身") == []


def test_strip_dsml_keeps_surrounding_text():
    text = f"先说一句。\n{DEGRADED_DSML}\n再说一句。"
    assert strip_dsml_markup(text) == "先说一句。\n\n再说一句。"


def test_canonical_tool_name_maps_mcp_prefix():
    tools = ToolSet(
        [
            FunctionTool(
                name="paint_search",
                description="检索绘画图库",
                parameters={"type": "object", "properties": {}},
                handler=None,
            )
        ]
    )
    assert canonical_tool_name("mcpars-wikipaint_search", tools) == "paint_search"
    assert canonical_tool_name("unknown_tool", tools) == "unknown_tool"


@pytest.mark.asyncio
async def test_parse_completion_restores_dsml_tool_call():
    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "deepseek-v4.1-flash",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    try:
        completion = ChatCompletion.model_validate(
            {
                "id": "chatcmpl-dsml",
                "object": "chat.completion",
                "created": 0,
                "model": "deepseek-v4.1-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": DEGRADED_DSML,
                            "tool_calls": None,
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )
        tools = ToolSet(
            [
                FunctionTool(
                    name="paint_search",
                    description="检索绘画图库",
                    parameters={
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                    },
                    handler=None,
                )
            ]
        )

        response = await provider._parse_openai_completion(completion, tools)

        assert response.role == "tool"
        assert response.tools_call_name == ["paint_search"]
        assert response.tools_call_args == [{"query": "衣褶 褶皱 布料 画法"}]
        assert response.completion_text == ""
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_native_tool_calls_win_over_dsml():
    provider = ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["test-key"],
        },
        provider_settings={},
    )
    try:
        completion = ChatCompletion.model_validate(
            {
                "id": "chatcmpl-native",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_native",
                                    "type": "function",
                                    "function": {
                                        "name": "paint_books",
                                        "arguments": "{}",
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )
        tools = ToolSet(
            [
                FunctionTool(
                    name="paint_books",
                    description="列出书目",
                    parameters={"type": "object", "properties": {}},
                    handler=None,
                )
            ]
        )

        response = await provider._parse_openai_completion(completion, tools)

        assert response.tools_call_name == ["paint_books"]
        assert response.tools_call_ids == ["call_native"]
    finally:
        await provider.terminate()
