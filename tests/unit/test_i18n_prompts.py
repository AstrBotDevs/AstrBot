"""Unit tests for localized LLM and fallback prompts."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.genai import types

import astrbot.core.message.components as Comp
from astrbot.builtin_stars.astrbot.i18n import MESSAGES as BUILTIN_MESSAGES
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runners.base import AgentState
from astrbot.core.agent.runners.dify.dify_agent_runner import DifyAgentRunner
from astrbot.core.agent_input import _apply_file_extract
from astrbot.core.i18n import CORE_MESSAGES, get_config_locale, translate
from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager
from astrbot.core.knowledge_base.retrieval.manager import RetrievalResult
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from astrbot.core.provider.sources.gemini_source import ProviderGoogleGenAI


def test_i18n_prompt_key_parity():
    assert set(CORE_MESSAGES["zh-CN"]) == set(CORE_MESSAGES["en-US"])
    assert set(BUILTIN_MESSAGES["zh-CN"]) == set(BUILTIN_MESSAGES["en-US"])

    for locale, entries in CORE_MESSAGES.items():
        for key, value in entries.items():
            assert isinstance(value, str) and value.strip(), (
                f"CORE_MESSAGES[{locale!r}][{key!r}] must be non-empty"
            )

    for locale, entries in BUILTIN_MESSAGES.items():
        for key, value in entries.items():
            assert isinstance(value, str) and value.strip(), (
                f"BUILTIN_MESSAGES[{locale!r}][{key!r}] must be non-empty"
            )


def test_get_config_locale_and_translate():
    assert get_config_locale({"platform_settings": {"locale": "en-US"}}) == "en-US"
    assert get_config_locale({"platform_settings": {"locale": "zh-CN"}}) == "zh-CN"
    assert get_config_locale({}) == "zh-CN"

    assert (
        translate("file_extract_default_prompt", locale="zh-CN")
        == "总结一下文件里面讲了什么？"
    )
    assert (
        translate("file_extract_default_prompt", locale="en-US")
        == "Please summarize what this file is about."
    )
    assert translate("dify_image_default_prompt", locale="zh-CN") == "请描述这张图片。"
    assert (
        translate("dify_image_default_prompt", locale="en-US")
        == "Please describe this image."
    )
    assert translate("gemini_image_fallback", locale="zh-CN") == "这是图片"
    assert translate("gemini_image_fallback", locale="en-US") == "Here is the image."


def test_kb_format_context_localization():
    results = [
        RetrievalResult(
            chunk_id="c1",
            doc_id="d1",
            doc_name="doc1.md",
            kb_id="kb1",
            kb_name="Docs",
            content="Alpha content",
            score=0.95,
            metadata={},
        ),
        RetrievalResult(
            chunk_id="c2",
            doc_id="d2",
            doc_name="doc2.md",
            kb_id="kb1",
            kb_name="Docs",
            content="Beta content",
            score=0.82,
            metadata={},
        ),
    ]
    mgr = KnowledgeBaseManager.__new__(KnowledgeBaseManager)

    zh_text = mgr._format_context(results, locale="zh-CN")
    expected_zh = "\n".join(
        [
            "以下是相关的知识库内容,请参考这些信息回答用户的问题:\n",
            "【知识 1】",
            "来源: Docs / doc1.md",
            "内容: Alpha content",
            "相关度: 0.95",
            "",
            "【知识 2】",
            "来源: Docs / doc2.md",
            "内容: Beta content",
            "相关度: 0.82",
            "",
        ]
    )
    assert zh_text == expected_zh

    en_text = mgr._format_context(results, locale="en-US")
    assert en_text.startswith(
        "Here is the relevant knowledge base content. "
        "Please refer to this information when answering the user's question:\n"
    )
    assert "[Knowledge 1]" in en_text
    assert "Source: Docs / doc1.md" in en_text
    assert "Content: Alpha content" in en_text
    assert "Relevance: 0.95" in en_text
    assert "[Knowledge 2]" in en_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "expected_prompt"),
    [
        ("zh-CN", "总结一下文件里面讲了什么？"),
        ("en-US", "Please summarize what this file is about."),
    ],
)
async def test_apply_file_extract_uses_locale_default_prompt(
    monkeypatch: pytest.MonkeyPatch,
    locale: str,
    expected_prompt: str,
):
    file_comp = Comp.File(name="notes.txt", file="/tmp/notes.txt")
    monkeypatch.setattr(Comp.File, "get_file", AsyncMock(return_value="/tmp/notes.txt"))

    event = MagicMock()
    event.message_obj = SimpleNamespace(message=[file_comp])
    req = ProviderRequest(prompt="")
    config = SimpleNamespace(file_extract_prov="unsupported", file_extract_msh_api_key="")

    await _apply_file_extract(event, req, config, locale=locale)
    assert req.prompt == expected_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "expected_query"),
    [
        ("zh-CN", "请描述这张图片。"),
        ("en-US", "Please describe this image."),
    ],
)
async def test_dify_agent_runner_uses_locale_image_prompt(
    monkeypatch: pytest.MonkeyPatch,
    locale: str,
    expected_query: str,
):
    captured: dict[str, str] = {}

    class _FakeDifyClient:
        async def chat_messages(self, **kwargs):
            captured["query"] = kwargs["query"]
            yield {"event": "message_end"}

    monkeypatch.setattr(
        "astrbot.core.agent.runners.dify.dify_agent_runner.sp.get_async",
        AsyncMock(return_value={}),
    )

    runner = DifyAgentRunner()
    runner._state = AgentState.IDLE
    runner.agent_hooks = SimpleNamespace(
        on_llm_response=AsyncMock(),
        on_agent_done=AsyncMock(),
    )
    runner.req = ProviderRequest(prompt="", session_id="s1", image_urls=[], system_prompt="")
    runner.streaming = False
    runner.variables = {}
    runner.timeout = 30
    runner.api_type = "chat"
    runner.api_client = _FakeDifyClient()
    runner.run_context = ContextWrapper(
        context=SimpleNamespace(
            event=SimpleNamespace(unified_msg_origin="tg:FriendMessage:1"),
            context=SimpleNamespace(
                get_config=lambda umo=None: {"platform_settings": {"locale": locale}}
            ),
        )
    )

    chunks = []
    async for chunk in runner._execute_dify_request():
        chunks.append(chunk)

    assert captured["query"] == expected_query


@pytest.mark.parametrize(
    ("locale", "expected_text"),
    [
        ("zh-CN", "这是图片"),
        ("en-US", "Here is the image."),
    ],
)
def test_gemini_image_fallback_uses_locale(
    monkeypatch: pytest.MonkeyPatch,
    locale: str,
    expected_text: str,
):
    monkeypatch.setitem(
        __import__("astrbot.core.provider.sources.gemini_source", fromlist=["astrbot_config"]).astrbot_config,
        "platform_settings",
        {"locale": locale},
    )
    provider = ProviderGoogleGenAI.__new__(ProviderGoogleGenAI)
    candidate = types.Candidate(
        content=types.Content(
            parts=[
                types.Part(
                    inline_data=types.Blob(mime_type="image/png", data=b"\x89PNG\r\n")
                )
            ]
        )
    )
    llm_response = LLMResponse(role="assistant")

    chain = provider._process_content_parts(candidate, llm_response)
    plain_texts = [c.text for c in chain.chain if isinstance(c, Comp.Plain)]
    assert expected_text in plain_texts


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
async def test_empty_mention_prompt_uses_locale(locale: str):
    from astrbot.builtin_stars.astrbot.main import Main

    plugin = Main.__new__(Main)
    plugin.group_chat_context = None
    captured: dict[str, object] = {}

    conv_mgr = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value="cid-1"),
        get_conversation=AsyncMock(return_value=None),
    )
    plugin.context = SimpleNamespace(
        get_config=lambda umo=None: {
            "platform_settings": {
                "empty_mention_waiting": True,
                "empty_mention_waiting_need_reply": True,
                "locale": locale,
            },
            "wake_prefix": ["piko"],
            "provider_ltm_settings": {"group_icl_enable": False},
        },
        get_locale=AsyncMock(return_value=locale),
        conversation_manager=conv_mgr,
    )

    event = SimpleNamespace(
        unified_msg_origin="tg:GroupMessage:1",
        get_messages=lambda: [Comp.Plain("piko")],
        get_self_id=lambda: "bot-1",
        get_platform_id=lambda: "tg",
        request_llm=lambda **kwargs: captured.update(kwargs) or kwargs,
        plain_result=lambda text: text,
        stop_event=lambda: None,
    )

    results = []
    async for res in plugin.handle_empty_mention(event):
        results.append(res)

    assert captured["prompt"] == BUILTIN_MESSAGES[locale]["empty_mention_prompt"]
