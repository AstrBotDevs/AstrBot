import json

import httpx
import pytest
from openai import AsyncOpenAI

from astrbot.core.provider.sources.openai_embedding_source import (
    OpenAIEmbeddingProvider,
    _normalize_api_base,
)


def test_openai_embedding_api_base_keeps_version_suffixes():
    assert (
        _normalize_api_base("https://ark.cn-beijing.volces.com/api/plan/v3")
        == "https://ark.cn-beijing.volces.com/api/plan/v3"
    )
    assert _normalize_api_base("https://example.test/v4") == "https://example.test/v4"


def test_openai_embedding_api_base_adds_default_version():
    assert _normalize_api_base("https://example.test/openai") == (
        "https://example.test/openai/v1"
    )
    assert _normalize_api_base("https://example.test/v1/embeddings") == (
        "https://example.test/v1"
    )


def test_openai_embedding_dimensions_auto_sends_for_official_openai_embedding_3():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {"embedding_dimensions": 1024}
    provider.model = "text-embedding-3-small"

    assert provider.get_dim() == 1024
    assert provider._embedding_kwargs() == {"dimensions": 1024}


def test_openai_embedding_dimensions_invalid_mode_falls_back_to_auto():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "foo",
    }
    provider.model = "text-embedding-3-small"

    assert provider.get_dim() == 1024
    assert provider._embedding_kwargs() == {"dimensions": 1024}


def test_openai_embedding_dimensions_auto_skips_for_official_openai_non_3_model():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_api_base": "https://api.openai.com/v1",
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "auto",
    }
    provider.model = "text-embedding-ada-002"

    assert provider._embedding_kwargs() == {}


def test_openai_embedding_dimensions_auto_skips_custom_api_base():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_api_base": "https://api.siliconflow.cn/v1",
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "auto",
    }
    provider.model = "BAAI/bge-m3"

    assert provider._embedding_kwargs() == {}


def test_openai_embedding_dimensions_auto_sends_for_siliconflow_qwen():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_api_base": "https://api.siliconflow.cn/v1",
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "auto",
    }
    provider.model = "Qwen/Qwen3-Embedding-4B"

    assert provider._embedding_kwargs() == {"dimensions": 1024}


def test_openai_embedding_dimensions_auto_skips_siliconflow_lookalike_host():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_api_base": "https://api.siliconflow.cn.evil.test/v1",
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "auto",
    }
    provider.model = "Qwen/Qwen3-Embedding-4B"

    assert provider._embedding_kwargs() == {}


def test_openai_embedding_dimensions_auto_handles_empty_model():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {"embedding_dimensions": 1024}
    provider.model = None

    assert provider._embedding_kwargs() == {"dimensions": 1024}


def test_openai_embedding_dimensions_are_sent_when_mode_is_always():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "always",
    }

    assert provider.get_dim() == 1024
    assert provider._embedding_kwargs() == {"dimensions": 1024}


def test_openai_embedding_dimensions_always_mode_without_dimensions_sends_nothing():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {"embedding_dimensions_mode": "always"}

    assert provider._embedding_kwargs() == {}


def test_openai_embedding_dimensions_invalid_value_is_ignored():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_dimensions": "not-a-number",
        "embedding_dimensions_mode": "always",
    }

    assert provider.get_dim() == 0
    assert provider._embedding_kwargs() == {}


def test_openai_embedding_dimensions_are_local_when_mode_is_never():
    provider = OpenAIEmbeddingProvider.__new__(OpenAIEmbeddingProvider)
    provider.provider_config = {
        "embedding_dimensions": 1024,
        "embedding_dimensions_mode": "never",
    }
    provider.model = "text-embedding-3-small"

    assert provider.get_dim() == 1024
    assert provider._embedding_kwargs() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response_indices", "valid", "mode"),
    [
        ([0, 1], True, "direct"),
        ([1, 0], True, "direct"),
        ([0, 0], False, "direct"),
        ([0, 2], False, "direct"),
        ([1], False, "direct"),
        ([0, 0], False, "batch"),
        ([1, 0], True, "transient"),
    ],
)
async def test_openai_batch_embeddings_match_input_indices(
    response_indices, valid, mode
):
    vectors = {0: [1.0, 0.0], 1: [0.0, 1.0], 2: [0.5, 0.5]}
    requests = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        assert json.loads(request.content)["input"] == ["first", "second"]
        if mode == "transient" and requests == 1:
            return httpx.Response(503, json={"error": {"message": "unavailable"}})
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "test-embedding",
                "usage": {"prompt_tokens": 2, "total_tokens": 2},
                "data": [
                    {"object": "embedding", "index": index, "embedding": vectors[index]}
                    for index in response_indices
                ],
            },
        )

    provider = OpenAIEmbeddingProvider(
        {
            "embedding_api_base": "https://example.test/v1",
            "embedding_api_key": "test-key",
            "embedding_model": "test-embedding",
        },
        {},
    )
    await provider.terminate()
    provider.client = AsyncOpenAI(
        api_key="test-key",
        base_url="https://example.test/v1",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        max_retries=0,
    )
    try:
        get_embeddings = (
            provider.get_embeddings
            if mode == "direct"
            else provider.get_embeddings_batch
        )
        if valid:
            assert await get_embeddings(["first", "second"]) == [vectors[0], vectors[1]]
        else:
            error_type = ValueError if mode == "direct" else Exception
            with pytest.raises(error_type, match="embedding indices"):
                await get_embeddings(["first", "second"])
        assert requests == (2 if mode == "transient" else 1)
    finally:
        await provider.terminate()
