"""Focused tests for aiohttp rerank TLS/proxy consistency and truststore compatibility."""

from __future__ import annotations

from unittest.mock import MagicMock

import aiohttp
import certifi
import pytest

from astrbot.core.provider.sources.bailian_rerank_source import BailianRerankProvider
from astrbot.core.provider.sources.nvidia_rerank_source import NvidiaRerankProvider
from astrbot.core.provider.sources.tei_rerank_source import TEIRerankProvider
from astrbot.core.provider.sources.vllm_rerank_source import VLLMRerankProvider
from astrbot.core.utils.http_ssl import build_ssl_context_with_certifi
from astrbot.utils import http_ssl_common


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_cls", "config"),
    [
        (VLLMRerankProvider, {"rerank_api_key": "k"}),
        (BailianRerankProvider, {"rerank_api_key": "k"}),
        (NvidiaRerankProvider, {"nvidia_rerank_api_key": "k"}),
        (TEIRerankProvider, {"rerank_api_key": "k"}),
    ],
)
async def test_aiohttp_rerank_providers_use_tls_connector_trust_env_and_close_cleanly(
    provider_cls, config
):
    provider = provider_cls(config, {})
    client = provider.client or await provider._get_client()
    assert isinstance(client, aiohttp.ClientSession)
    connector = client.connector
    try:
        assert client.trust_env is True
        assert client.connector_owner is True
        assert isinstance(connector, aiohttp.TCPConnector)
        assert connector._ssl is build_ssl_context_with_certifi()
    finally:
        await provider.terminate()

    assert client.closed is True
    assert connector is not None and connector.closed is True
    assert provider.client is None
    if hasattr(provider, "_get_client"):
        assert await provider._get_client() is None


def test_http_ssl_common_skips_certifi_load_for_truststore_context(monkeypatch):
    class _FakeTruststoreContext:
        __module__ = "truststore._api"

        def load_verify_locations(self, **_kwargs):
            raise AssertionError("truststore context should not load certifi bundle")

    ts_ctx = _FakeTruststoreContext()
    monkeypatch.setattr(http_ssl_common.ssl, "create_default_context", lambda: ts_ctx)
    assert http_ssl_common.build_ssl_context_with_certifi() is ts_ctx

    std_ctx = MagicMock()
    monkeypatch.setattr(http_ssl_common.ssl, "create_default_context", lambda: std_ctx)
    assert http_ssl_common.build_ssl_context_with_certifi() is std_ctx
    std_ctx.load_verify_locations.assert_called_once_with(cafile=certifi.where())
