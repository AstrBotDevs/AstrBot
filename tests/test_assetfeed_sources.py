"""Verify AssetFeed embedding and rerank requests against a local HTTP server."""

import pytest
import pytest_asyncio
from aiohttp import web

from astrbot.core.provider.headers import DEFAULT_USER_AGENT
from astrbot.core.provider.sources.assetfeed_embedding_source import (
    AssetFeedEmbeddingProvider,
)
from astrbot.core.provider.sources.assetfeed_rerank_source import (
    AssetFeedRerankProvider,
)


@pytest_asyncio.fixture
async def assetfeed_server(monkeypatch, unused_tcp_port):
    """Serve canned AssetFeed responses and record every request.

    Args:
        monkeypatch: Fixture for bypassing proxies for the local test server.
        unused_tcp_port: Available port for the local test server.

    Yields:
        The API base URL, captured (request, payload) pairs and a mutable
        response config with ``status`` and ``body`` keys.
    """
    requests: list[tuple[web.Request, dict]] = []
    response: dict = {"status": 200, "body": None}
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    async def handle(http_request: web.Request) -> web.Response:
        payload = await http_request.json()
        requests.append((http_request, payload))
        body = response["body"]
        if body is None and http_request.path.endswith("/embeddings"):
            # Reversed order checks that the provider sorts by index.
            body = {
                "data": [
                    {"index": i, "embedding": [float(i), 0.5]}
                    for i in reversed(range(len(payload["input"])))
                ]
            }
        elif body is None:
            body = {
                "results": [
                    {"index": 0, "relevance_score": 0.2},
                    {"index": 1, "relevance_score": 0.9},
                    {"index": 2, "relevance_score": 0.5},
                ]
            }
        return web.json_response(body, status=response["status"])

    app = web.Application()
    app.router.add_post("/{path:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
        yield f"http://127.0.0.1:{unused_tcp_port}/api/v1/models", requests, response
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_embedding_query_and_document_input_types(assetfeed_server):
    base, requests, _ = assetfeed_server
    provider = AssetFeedEmbeddingProvider(
        {"embedding_api_key": "test-key", "embedding_api_base": base + "/"}, {}
    )
    try:
        assert await provider.get_embeddings([]) == []
        assert requests == []
        assert await provider.get_embedding("hello") == [0.0, 0.5]
        assert await provider.get_embeddings(["a", "b"]) == [[0.0, 0.5], [1.0, 0.5]]
    finally:
        await provider.terminate()
    (query_request, query), (document_request, documents) = requests
    assert query_request.path == "/api/v1/models/embeddings"
    assert query_request.headers["Authorization"] == "Bearer test-key"
    assert query_request.headers["User-Agent"] == DEFAULT_USER_AGENT
    assert query == {
        "model": "assetfeed/assetfeed-embed-v1",
        "input": ["hello"],
        "input_type": "query",
        "encoding_format": "float",
    }
    assert documents["input_type"] == "document"
    assert documents["input"] == ["a", "b"]
    assert provider.get_model() == "assetfeed/assetfeed-embed-v1"


@pytest.mark.asyncio
async def test_embedding_dimensions_and_batch_split(assetfeed_server):
    base, requests, _ = assetfeed_server
    provider = AssetFeedEmbeddingProvider(
        {
            "embedding_api_key": "test-key",
            "embedding_api_base": base + "/embeddings",
            "embedding_dimensions": 512,
        },
        {},
    )
    try:
        vectors = await provider.get_embeddings([str(i) for i in range(70)])
    finally:
        await provider.terminate()
    assert len(vectors) == 70
    assert [len(payload["input"]) for _, payload in requests] == [64, 6]
    assert all(payload["dimensions"] == 512 for _, payload in requests)
    assert provider.get_dim() == 512


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, label",
    [
        (401, "AssetFeed rejected the API key"),
        (402, "Not enough AssetFeed credits"),
        (429, "AssetFeed rate limit exceeded"),
    ],
)
async def test_embedding_error_status_is_labelled_without_key(
    assetfeed_server, status, label
):
    base, _, response = assetfeed_server
    response.update(status=status, body={"error": {"message": "secret-key bad"}})
    provider = AssetFeedEmbeddingProvider(
        {"embedding_api_key": "secret-key", "embedding_api_base": base}, {}
    )
    try:
        with pytest.raises(Exception, match=label) as error:
            await provider.get_embedding("hello")
    finally:
        await provider.terminate()
    assert "secret-key" not in str(error.value)


@pytest.mark.asyncio
async def test_embedding_mismatched_response_is_rejected(assetfeed_server):
    base, _, response = assetfeed_server
    response["body"] = {"data": []}
    provider = AssetFeedEmbeddingProvider(
        {"embedding_api_key": "test-key", "embedding_api_base": base}, {}
    )
    try:
        with pytest.raises(ValueError, match="no matching vectors"):
            await provider.get_embedding("hello")
    finally:
        await provider.terminate()


@pytest.mark.asyncio
async def test_rerank_sorts_and_limits_results(assetfeed_server):
    base, requests, _ = assetfeed_server
    provider = AssetFeedRerankProvider(
        {"rerank_api_key": "test-key", "rerank_api_base": base + "/rerank"}, {}
    )
    try:
        assert await provider.rerank("", ["a"]) == []
        assert await provider.rerank("query", []) == []
        assert requests == []
        results = await provider.rerank("query", ["a", "b", "c"], top_n=2)
    finally:
        await provider.terminate()
    assert [(r.index, r.relevance_score) for r in results] == [(1, 0.9), (2, 0.5)]
    http_request, payload = requests[0]
    assert http_request.path == "/api/v1/models/rerank"
    assert http_request.headers["Authorization"] == "Bearer test-key"
    assert payload == {
        "model": "assetfeed/assetfeed-rerank-v1",
        "query": "query",
        "documents": ["a", "b", "c"],
        "top_n": 2,
    }


@pytest.mark.asyncio
async def test_rerank_error_status_is_labelled(assetfeed_server):
    base, _, response = assetfeed_server
    response.update(status=402, body={"message": "no credits"})
    provider = AssetFeedRerankProvider(
        {"rerank_api_key": "test-key", "rerank_api_base": base}, {}
    )
    try:
        with pytest.raises(Exception, match="Not enough AssetFeed credits"):
            await provider.rerank("query", ["a"])
    finally:
        await provider.terminate()
