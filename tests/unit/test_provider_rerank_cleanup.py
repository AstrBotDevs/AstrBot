from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.provider import EmbeddingProvider, RerankProvider
from astrbot.core.star.context import Context


class _DummyEmbeddingProvider(EmbeddingProvider):
    def __init__(self) -> None:
        self.terminate = AsyncMock()

    async def get_embedding(self, text: str) -> list[float]:
        return []

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        return []

    def get_dim(self) -> int:
        return 0


class _DummyRerankProvider(RerankProvider):
    def __init__(self) -> None:
        self.terminate = AsyncMock()

    async def rerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list:
        return []


def _make_manager() -> ProviderManager:
    mgr = ProviderManager.__new__(ProviderManager)
    mgr.provider_insts = []
    mgr.stt_provider_insts = []
    mgr.tts_provider_insts = []
    mgr.embedding_provider_insts = []
    mgr.rerank_provider_insts = []
    mgr.decision_provider_insts = []
    mgr.inst_map = {}
    mgr.curr_provider_inst = None
    mgr.curr_stt_provider_inst = None
    mgr.curr_tts_provider_inst = None
    mgr.curr_decision_provider_inst = None
    mgr._mcp_init_task = None
    mgr.llm_tools = SimpleNamespace(disable_mcp_server=AsyncMock())
    return mgr


@pytest.mark.asyncio
async def test_terminate_provider_cleans_embedding_and_rerank_lists() -> None:
    mgr = _make_manager()
    emb_old, emb_live = _DummyEmbeddingProvider(), _DummyEmbeddingProvider()
    rr_old, rr_live = _DummyRerankProvider(), _DummyRerankProvider()
    mgr.embedding_provider_insts.extend([emb_old, emb_live])
    mgr.rerank_provider_insts.extend([rr_old, rr_live])
    mgr.inst_map.update(
        {
            "emb_old": emb_old,
            "emb_live": emb_live,
            "rr_old": rr_old,
            "rr_live": rr_live,
        }
    )

    await mgr.terminate_provider("emb_old")
    await mgr.terminate_provider("rr_old")

    assert mgr.embedding_provider_insts == [emb_live]
    assert mgr.rerank_provider_insts == [rr_live]
    assert "emb_old" not in mgr.inst_map
    assert "rr_old" not in mgr.inst_map
    emb_old.terminate.assert_awaited_once()
    rr_old.terminate.assert_awaited_once()
    emb_live.terminate.assert_not_awaited()
    rr_live.terminate.assert_not_awaited()


@pytest.mark.asyncio
async def test_terminate_releases_embedding_and_rerank_providers() -> None:
    mgr = _make_manager()
    emb = _DummyEmbeddingProvider()
    rr = _DummyRerankProvider()
    mgr.embedding_provider_insts.append(emb)
    mgr.rerank_provider_insts.append(rr)

    await mgr.terminate()

    emb.terminate.assert_awaited_once()
    rr.terminate.assert_awaited_once()
    mgr.llm_tools.disable_mcp_server.assert_awaited_once()


def test_context_get_all_rerank_providers_returns_manager_list() -> None:
    rr = _DummyRerankProvider()
    ctx = Context.__new__(Context)
    ctx.provider_manager = SimpleNamespace(rerank_provider_insts=[rr])

    assert ctx.get_all_rerank_providers() == [rr]
