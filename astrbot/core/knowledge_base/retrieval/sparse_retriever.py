"""稀疏检索器

使用 BM25 算法进行基于关键词的文档检索
"""

import json
import os
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
from astrbot.core.knowledge_base.retrieval.tokenizer import (
    load_stopwords,
    tokenize_text,
)

if TYPE_CHECKING:
    from astrbot.core.db.vec_db.faiss_impl import FaissVecDB


def _bm25_token(token: str) -> str:
    """Fold case and Latin accents like the FTS5 unicode61 index."""
    if token.isascii():
        return token.lower()
    return "".join(
        unicodedata.normalize("NFD", char)[0]
        if unicodedata.name(char, "").startswith("LATIN ")
        else char
        for char in token
    ).lower()


@dataclass
class SparseResult:
    """稀疏检索结果"""

    chunk_index: int
    chunk_id: str
    doc_id: str
    kb_id: str
    content: str
    score: float
    rank: int | None = None


class SparseRetriever:
    """BM25 稀疏检索器

    职责:
    - 基于关键词的文档检索
    - 使用 BM25 算法计算相关度
    """

    def __init__(self, kb_db: KBSQLiteDatabase) -> None:
        """初始化稀疏检索器

        Args:
            kb_db: 知识库数据库实例

        """
        self.kb_db = kb_db

        self.hit_stopwords = load_stopwords(
            os.path.join(os.path.dirname(__file__), "hit_stopwords.txt"),
        )

    async def retrieve(
        self,
        query: str,
        kb_ids: list[str],
        kb_options: dict,
    ) -> list[SparseResult]:
        """执行稀疏检索

        Args:
            query: 查询文本
            kb_ids: 知识库 ID 列表
            kb_options: 每个知识库的检索选项

        Returns:
            List[SparseResult]: 检索结果列表

        """
        fts_results = []
        fallback_kb_ids = []
        query_tokens = tokenize_text(query, self.hit_stopwords)
        # Repeated bases would duplicate chunks and consume their own result slots.
        for kb_id in dict.fromkeys(kb_ids):
            vec_db: FaissVecDB | None = kb_options.get(kb_id, {}).get("vec_db")
            if not vec_db:
                continue
            top_k_sparse = kb_options.get(kb_id, {}).get("top_k_sparse", 50)
            result = await vec_db.document_storage.search_sparse(
                query_tokens=query_tokens,
                limit=top_k_sparse,
            )
            if result is None:
                fallback_kb_ids.append(kb_id)
                continue

            # BM25 scores from independent FTS5 indexes are not comparable.
            # Preserve each index's local rank for the later RRF stage.
            for rank, doc in enumerate(result, start=1):
                chunk_md = json.loads(doc["metadata"])
                fts_results.append(
                    SparseResult(
                        chunk_id=doc["doc_id"],
                        chunk_index=chunk_md["chunk_index"],
                        doc_id=chunk_md["kb_doc_id"],
                        kb_id=kb_id,
                        content=doc["text"],
                        score=-float(doc["score"]),
                        rank=rank,
                    ),
                )

        fallback_results = []
        if fallback_kb_ids:
            fallback_results = await self._retrieve_with_bm25(
                query=query,
                kb_ids=fallback_kb_ids,
                kb_options=kb_options,
                query_tokens=query_tokens,
            )
        results = fts_results + fallback_results
        results.sort(key=lambda x: x.score, reverse=True)
        return results

    async def _retrieve_with_bm25(
        self,
        query: str,
        kb_ids: list[str],
        kb_options: dict,
        query_tokens: list[str] | None = None,
    ) -> list[SparseResult]:
        if query_tokens is None:
            query_tokens = tokenize_text(query, self.hit_stopwords)
        if not query_tokens:
            return []

        query_tokens = [_bm25_token(token) for token in query_tokens]
        query_terms = set(query_tokens)
        remaining: dict[str, int] = {}
        results: list[SparseResult] = []
        tokenized_corpus: list[list[str]] = []
        matching_indices: list[int] = []
        for kb_id in kb_ids:
            vec_db: FaissVecDB | None = kb_options.get(kb_id, {}).get("vec_db")
            if not vec_db:
                continue
            for doc in await vec_db.document_storage.get_documents(
                metadata_filters={}, limit=None, offset=None
            ):
                tokens = [
                    _bm25_token(token)
                    for token in tokenize_text(doc["text"], self.hit_stopwords)
                ]
                tokenized_corpus.append(tokens)
                if query_terms.isdisjoint(tokens):
                    continue
                matching_indices.append(len(tokenized_corpus) - 1)
                chunk_md = json.loads(doc["metadata"])
                results.append(
                    SparseResult(
                        chunk_id=doc["doc_id"],
                        chunk_index=chunk_md["chunk_index"],
                        doc_id=chunk_md["kb_doc_id"],
                        kb_id=kb_id,
                        content=doc["text"],
                        score=0.0,
                    )
                )
            remaining[kb_id] = kb_options[kb_id].get("top_k_sparse", 50)

        if not results:
            return []

        from rank_bm25 import BM25Okapi

        bm25 = BM25Okapi(tokenized_corpus)
        scores = bm25.get_batch_scores(query_tokens, matching_indices)
        for result, score in zip(results, scores):
            result.score = float(score)

        results.sort(key=lambda x: x.score, reverse=True)
        # Preserve ranks in the shared BM25 corpus, but limit hits per KB like FTS5.
        selected: list[SparseResult] = []
        for rank, result in enumerate(results, start=1):
            if remaining[result.kb_id] <= 0:
                continue
            result.rank = rank
            selected.append(result)
            remaining[result.kb_id] -= 1
        return selected
