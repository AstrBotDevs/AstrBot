import asyncio
import importlib
import json
import sys
from types import SimpleNamespace

import pytest

from astrbot.core.knowledge_base.retrieval import sparse_retriever
from astrbot.core.knowledge_base.retrieval.sparse_retriever import SparseRetriever


def make_doc(
    chunk_id: str,
    text: str,
    chunk_index: int = 0,
    kb_id: str = "kb-1",
) -> dict:
    return {
        "doc_id": chunk_id,
        "text": text,
        "metadata": json.dumps(
            {
                "chunk_index": chunk_index,
                "kb_doc_id": f"doc-{chunk_index}",
                "kb_id": kb_id,
            },
        ),
    }


class FTSStorage:
    def __init__(self):
        self.search_sparse_calls = 0
        self.get_documents_calls = 0

    async def search_sparse(self, query_tokens: list[str], limit: int):
        self.search_sparse_calls += 1
        assert query_tokens == ["apple"]
        assert limit == 1
        return [
            {
                **make_doc("chunk-1", "apple banana", 0),
                "score": -1.0,
            },
        ]

    async def get_documents(self, *args, **kwargs):
        self.get_documents_calls += 1
        return []


class FallbackStorage:
    def __init__(self):
        self.search_sparse_calls = 0
        self.get_documents_calls = 0

    async def search_sparse(self, query_tokens: list[str], limit: int):
        self.search_sparse_calls += 1
        return None

    async def get_documents(self, metadata_filters: dict, limit: int | None, offset):
        self.get_documents_calls += 1
        return [
            make_doc("chunk-1", "apple banana", 0),
            make_doc("chunk-2", "orange pear", 1),
            make_doc("chunk-3", "grape melon", 2),
        ]


class StaticFTSStorage:
    def __init__(self, documents: list[dict]):
        self.documents = documents

    async def search_sparse(self, query_tokens: list[str], limit: int):
        return self.documents[:limit]


@pytest.mark.asyncio
async def test_sparse_retriever_uses_fts5_without_importing_bm25(monkeypatch):
    storage = FTSStorage()
    vec_db = SimpleNamespace(document_storage=storage)
    retriever = SparseRetriever(kb_db=None)
    monkeypatch.setitem(sys.modules, "rank_bm25", None)

    results = await retriever.retrieve(
        query="apple",
        kb_ids=["kb-1"],
        kb_options={"kb-1": {"vec_db": vec_db, "top_k_sparse": 1}},
    )

    assert [result.chunk_id for result in results] == ["chunk-1"]
    assert storage.search_sparse_calls == 1
    assert storage.get_documents_calls == 0


def test_sparse_retriever_module_import_does_not_load_bm25(monkeypatch):
    monkeypatch.setitem(sys.modules, "rank_bm25", None)

    importlib.reload(sparse_retriever)


@pytest.mark.asyncio
async def test_sparse_retriever_falls_back_to_bm25_when_fts5_is_unavailable():
    storage = FallbackStorage()
    vec_db = SimpleNamespace(document_storage=storage)
    retriever = SparseRetriever(kb_db=None)

    results = await retriever.retrieve(
        query="apple",
        kb_ids=["kb-1"],
        kb_options={"kb-1": {"vec_db": vec_db, "top_k_sparse": 1}},
    )

    assert [result.chunk_id for result in results] == ["chunk-1"]
    assert storage.search_sparse_calls == 1
    assert storage.get_documents_calls == 1


@pytest.mark.asyncio
async def test_sparse_retriever_preserves_per_kb_fts_ranks():
    large_storage = StaticFTSStorage(
        [
            {
                **make_doc("large-1", "管理员账号安全说明", 0, "kb-large"),
                "score": -12.0,
            },
            {
                **make_doc("large-2", "密码策略说明", 1, "kb-large"),
                "score": -10.0,
            },
        ],
    )
    small_storage = StaticFTSStorage(
        [
            {
                **make_doc(
                    "small-exact",
                    "如何重置管理员密码？",
                    0,
                    "kb-small",
                ),
                "score": -0.00001,
            },
        ],
    )
    retriever = SparseRetriever(kb_db=None)

    results = await retriever.retrieve(
        query="如何重置管理员密码？",
        kb_ids=["kb-large", "kb-small"],
        kb_options={
            "kb-large": {
                "vec_db": SimpleNamespace(document_storage=large_storage),
                "top_k_sparse": 2,
            },
            "kb-small": {
                "vec_db": SimpleNamespace(document_storage=small_storage),
                "top_k_sparse": 1,
            },
        },
    )

    ranks = {result.chunk_id: result.rank for result in results}
    assert ranks == {"large-1": 1, "large-2": 2, "small-exact": 1}


@pytest.mark.asyncio
async def test_sparse_retriever_bm25_fallback_tokenizes_query_once(monkeypatch):
    """BM25 fallback reuses query_tokens computed in retrieve()."""
    storage = FallbackStorage()
    vec_db = SimpleNamespace(document_storage=storage)
    retriever = SparseRetriever(kb_db=None)
    assert not hasattr(retriever, "_index_cache")

    real_tokenize = sparse_retriever.tokenize_text
    tokenized_inputs: list[str] = []

    def spy_tokenize(text: str, stopwords: set[str]) -> list[str]:
        tokenized_inputs.append(text)
        return real_tokenize(text, stopwords)

    monkeypatch.setattr(sparse_retriever, "tokenize_text", spy_tokenize)

    results = await retriever.retrieve(
        query="grape",
        kb_ids=["kb-1"],
        kb_options={"kb-1": {"vec_db": vec_db, "top_k_sparse": 1}},
    )

    assert [result.chunk_id for result in results] == ["chunk-3"]
    assert tokenized_inputs.count("grape") == 1


@pytest.mark.asyncio
async def test_sparse_failure_stops_in_flight_dense_retrieval():
    from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB
    from astrbot.core.knowledge_base.models import KnowledgeBase
    from astrbot.core.knowledge_base.retrieval.manager import RetrievalManager

    started = asyncio.Event()
    stopped = asyncio.Event()

    async def get_embedding(query):
        started.set()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            stopped.set()

    async def sparse(**kwargs):
        await started.wait()
        raise RuntimeError("sparse search failed")

    kb = KnowledgeBase(kb_name="test")
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = SimpleNamespace(get_embedding=get_embedding)
    vec_db.document_storage = SimpleNamespace(search_sparse=sparse)
    helper = SimpleNamespace(kb=kb, vec_db=vec_db)
    manager = RetrievalManager(SparseRetriever(None), rank_fusion=None, kb_db=None)

    async with asyncio.timeout(5):
        with pytest.raises(RuntimeError, match="sparse search failed"):
            await manager.retrieve("apple", [kb.kb_id], {kb.kb_id: helper})
    assert stopped.is_set()
