"""Unresolvable media parts must be dropped, never forwarded to the provider.

OpenAI-compatible endpoints accept only ``http(s)`` and ``data:`` image URLs. A
local path (or ``file://`` / ``base64://`` reference) that the local stage could
not turn into base64 is rejected with HTTP 400, and once such a part sits in
history every later request fails the same way. So a part whose reference is not
a URL at all has to leave the request, not ride along as the original block.

``http(s)`` references are kept: failing to fetch one locally says nothing about
whether the provider can fetch it.
"""

import pytest

from astrbot.core.provider.sources.openai_source import ProviderOpenAIOfficial


def _make_provider() -> ProviderOpenAIOfficial:
    return ProviderOpenAIOfficial(
        provider_config={
            "id": "test-openai",
            "type": "openai_chat_completion",
            "model": "gpt-4o-mini",
            "key": ["test-key"],
        },
        provider_settings={},
    )


@pytest.mark.asyncio
async def test_unresolvable_local_image_is_dropped_and_text_kept(monkeypatch):
    provider = _make_provider()
    try:

        async def fake_resolve(image_url: str, *, image_detail: str | None = None):
            return None

        monkeypatch.setattr(provider, "_resolve_image_part", fake_resolve)

        context_query = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look at this"},
                    {
                        "type": "image_url",
                        "image_url": {"url": r"C:\missing\cache\image.webp"},
                    },
                ],
            }
        ]

        materialized = await provider._materialize_context_image_parts(context_query)
        content = materialized[0]["content"]

        assert content == [{"type": "text", "text": "look at this"}]
        assert not any(
            part.get("type") == "image_url"
            for part in content
            if isinstance(part, dict)
        )
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_unresolvable_remote_url_is_kept_for_the_provider(monkeypatch):
    """An http(s) reference is the provider's to fetch; a local miss proves nothing."""
    provider = _make_provider()
    try:

        async def fake_resolve(image_url: str, *, image_detail: str | None = None):
            return None

        monkeypatch.setattr(provider, "_resolve_image_part", fake_resolve)

        context_query = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "https://example.com/expired.png"},
                    },
                ],
            }
        ]

        materialized = await provider._materialize_context_image_parts(context_query)
        content = materialized[0]["content"]

        assert content[0] == {"type": "text", "text": "look"}
        assert content[1] == {
            "type": "image_url",
            "image_url": {"url": "https://example.com/expired.png"},
        }
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_message_with_only_unresolvable_images_keeps_placeholder(monkeypatch):
    provider = _make_provider()
    try:

        async def fake_resolve(image_url: str, *, image_detail: str | None = None):
            return None

        monkeypatch.setattr(provider, "_resolve_image_part", fake_resolve)

        context_query = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": r"C:\missing\cache\a.webp"},
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": r"C:\missing\cache\b.webp"},
                    },
                ],
            }
        ]

        materialized = await provider._materialize_context_image_parts(context_query)
        content = materialized[0]["content"]

        assert content == [{"type": "text", "text": "[图片]"}]
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_resolvable_image_is_replaced_with_data_url(monkeypatch):
    provider = _make_provider()
    try:

        async def fake_resolve(image_url: str, *, image_detail: str | None = None):
            return {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abcd"},
            }

        monkeypatch.setattr(provider, "_resolve_image_part", fake_resolve)

        context_query = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "https://example.com/a.png"},
                    },
                ],
            }
        ]

        materialized = await provider._materialize_context_image_parts(context_query)
        content = materialized[0]["content"]

        assert content[0] == {"type": "text", "text": "look"}
        assert content[1]["image_url"]["url"] == "data:image/png;base64,abcd"
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_original_message_is_not_mutated(monkeypatch):
    provider = _make_provider()
    try:

        async def fake_resolve(image_url: str, *, image_detail: str | None = None):
            return None

        monkeypatch.setattr(provider, "_resolve_image_part", fake_resolve)

        context_query = [
            {
                "role": "user",
                "metadata": {"source": "quoted"},
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {"url": r"C:\missing\cache\a.webp"},
                    },
                ],
            }
        ]

        materialized = await provider._materialize_context_image_parts(context_query)

        assert materialized[0] is not context_query[0]
        assert materialized[0]["metadata"] is context_query[0]["metadata"]
        # 原消息里的坏图片块必须原封不动，历史上由别处决定怎么清理
        assert len(context_query[0]["content"]) == 2
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_real_missing_local_file_is_dropped_without_patching():
    """不替换解析函数：真的给一个不存在的本地路径，验证走的是真实解析链路。"""
    provider = _make_provider()
    try:
        context_query = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {
                        "type": "image_url",
                        "image_url": {"url": r"C:\definitely\missing\image.webp"},
                    },
                ],
            }
        ]

        materialized = await provider._materialize_context_image_parts(context_query)
        content = materialized[0]["content"]

        assert content == [{"type": "text", "text": "look"}]
    finally:
        await provider.terminate()
