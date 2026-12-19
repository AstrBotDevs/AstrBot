import asyncio
import time
import uuid

import numpy as np

from astrbot import logger
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.provider.provider import EmbeddingProvider, RerankProvider

from ..base import BaseVecDB, Result
from .document_storage import DocumentStorage
from .embedding_storage import EmbeddingStorage


class FaissVecDB(BaseVecDB):
    """A class to represent a vector database."""

    def __init__(
        self,
        doc_store_path: str,
        index_store_path: str,
        embedding_provider: EmbeddingProvider,
        rerank_provider: RerankProvider | None = None,
    ) -> None:
        self.doc_store_path = doc_store_path
        self.index_store_path = index_store_path
        self.embedding_provider = embedding_provider
        self.document_storage = DocumentStorage(doc_store_path)
        self.embedding_storage = EmbeddingStorage(
            embedding_provider.get_dim(),
            index_store_path,
        )
        self.embedding_provider = embedding_provider
        self.rerank_provider = rerank_provider
        self._io_lock: asyncio.Lock | None = asyncio.Lock()

    @property
    def io_lock(self) -> asyncio.Lock:
        """Lock serializing local DocumentStorage and FAISS mutations/snapshots."""
        lock = self.__dict__.get("_io_lock")
        if lock is None:
            lock = asyncio.Lock()
            self.__dict__["_io_lock"] = lock
        return lock

    async def initialize(self) -> None:
        await self.document_storage.initialize()

    async def insert(
        self,
        content: str,
        metadata: dict | None = None,
        id: str | None = None,
    ) -> int:
        """插入一条文本和其对应向量，自动生成 ID 并保持一致性。"""
        metadata = metadata or {}
        str_id = id or str(uuid.uuid4())  # 使用 UUID 作为原始 ID

        vector = await self.embedding_provider.get_embedding(content)
        vector = np.array(vector, dtype=np.float32)

        async with self.io_lock:
            # 使用 DocumentStorage 的方法插入文档
            int_id = await self.document_storage.insert_document(
                str_id, content, metadata
            )

            # 插入向量到 FAISS
            await self.embedding_storage.insert(vector, int_id)
            return int_id

    async def insert_batch(
        self,
        contents: list[str],
        metadatas: list[dict] | None = None,
        ids: list[str] | None = None,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
        embedding_contents: list[str] | None = None,
    ) -> list[int]:
        """批量插入文本和其对应向量，自动生成 ID 并保持一致性。

        Args:
            progress_callback: 进度回调函数，接收参数 (current, total)
            embedding_contents: Optional enriched texts used only for embeddings.

        """
        metadatas = metadatas or [{} for _ in contents]
        ids = ids or [str(uuid.uuid4()) for _ in contents]
        if embedding_contents is None:
            embedding_contents = contents

        if not contents:
            logger.debug(
                "No contents provided for batch insert; skipping embedding generation."
            )
            return []

        content_count = len(contents)
        if len(metadatas) != content_count:
            raise KnowledgeBaseUploadError(
                stage="storage",
                user_message=(
                    f"存储失败：文本分块数量与元数据数量不一致（期望 {content_count}，"
                    f"实际 {len(metadatas)}）。"
                ),
                details={
                    "expected_contents": content_count,
                    "actual_metadatas": len(metadatas),
                },
            )
        if len(ids) != content_count:
            raise KnowledgeBaseUploadError(
                stage="storage",
                user_message=(
                    f"存储失败：文本分块数量与文档 ID 数量不一致（期望 {content_count}，"
                    f"实际 {len(ids)}）。"
                ),
                details={
                    "expected_contents": content_count,
                    "actual_ids": len(ids),
                },
            )
        if len(embedding_contents) != content_count:
            raise KnowledgeBaseUploadError(
                stage="storage",
                user_message=(
                    f"存储失败：文本分块数量与向量化文本数量不一致（期望 {content_count}，"
                    f"实际 {len(embedding_contents)}）。"
                ),
                details={
                    "expected_contents": content_count,
                    "actual_embedding_contents": len(embedding_contents),
                },
            )

        expected_dim = self.embedding_storage.dimension
        use_preallocated = (
            isinstance(expected_dim, int)
            and expected_dim > 0
            and isinstance(self.embedding_provider, EmbeddingProvider)
            and getattr(type(self.embedding_provider), "get_embeddings_batch", None)
            is EmbeddingProvider.get_embeddings_batch
            and "get_embeddings_batch" not in self.embedding_provider.__dict__
        )

        start = time.time()
        logger.debug(f"Generating embeddings for {len(contents)} contents...")
        actual_vectors = 0
        written_vectors = 0
        validation_error: tuple[str, object] | None = None
        if use_preallocated:
            vectors_array = np.empty((content_count, expected_dim), dtype=np.float32)

            def _consume_batch(
                start_idx: int, batch_len: int, batch_embeddings: list[list[float]]
            ) -> None:
                nonlocal actual_vectors, written_vectors, validation_error
                actual_vectors += len(batch_embeddings)
                if validation_error is not None or len(batch_embeddings) != batch_len:
                    return
                try:
                    batch_array = np.asarray(batch_embeddings, dtype=np.float32)
                except (TypeError, ValueError) as exc:
                    validation_error = ("format", exc)
                    return
                if batch_array.ndim != 2:
                    validation_error = ("ndim", int(batch_array.ndim))
                    return
                if batch_array.shape[1] != expected_dim:
                    validation_error = ("dim", int(batch_array.shape[1]))
                    return
                vectors_array[start_idx : start_idx + batch_len] = batch_array
                written_vectors += batch_len

            await self.embedding_provider.get_embeddings_batch(
                embedding_contents,
                batch_size=batch_size,
                tasks_limit=tasks_limit,
                max_retries=max_retries,
                progress_callback=progress_callback,
                on_batch=_consume_batch,
            )
        else:
            vectors = await self.embedding_provider.get_embeddings_batch(
                embedding_contents,
                batch_size=batch_size,
                tasks_limit=tasks_limit,
                max_retries=max_retries,
                progress_callback=progress_callback,
            )
            actual_vectors = len(vectors)
            vectors_array = np.empty((0, 0), dtype=np.float32)
            if actual_vectors == content_count:
                try:
                    vectors_array = np.asarray(vectors, dtype=np.float32)
                except (TypeError, ValueError) as exc:
                    validation_error = ("format", exc)
                else:
                    if vectors_array.ndim != 2:
                        validation_error = ("ndim", int(vectors_array.ndim))
                    elif vectors_array.shape[1] != expected_dim:
                        validation_error = ("dim", int(vectors_array.shape[1]))
                    else:
                        written_vectors = content_count
            del vectors

        end = time.time()
        logger.debug(
            f"Generated embeddings for {len(contents)} contents in {end - start:.2f} seconds.",
        )
        # Validate vector count/format/dimension before any local write so validation
        # failures never leave a half-written document store.
        if actual_vectors != content_count or (
            validation_error is None and written_vectors != content_count
        ):
            raise KnowledgeBaseUploadError(
                stage="embedding",
                user_message=(
                    "向量化失败：嵌入模型返回的向量数量与文本分块数量不一致"
                    f"（期望 {content_count}，实际 {actual_vectors}）。"
                    "这通常说明当前 Embedding 接口未完整返回批量结果，"
                    "或该服务不兼容当前批量请求格式。"
                ),
                details={
                    "expected_contents": content_count,
                    "actual_vectors": actual_vectors,
                },
            )
        if validation_error is not None:
            kind, detail = validation_error
            if kind == "format":
                assert isinstance(detail, BaseException)
                raise KnowledgeBaseUploadError(
                    stage="embedding",
                    user_message=(
                        "向量化失败：嵌入模型返回的向量格式不正确，"
                        "无法转换为统一的浮点向量矩阵。"
                    ),
                    details={"vector_count": actual_vectors},
                ) from detail
            if kind == "ndim":
                raise KnowledgeBaseUploadError(
                    stage="embedding",
                    user_message=(
                        "向量化失败：嵌入模型返回的向量格式不正确，无法构造成二维向量矩阵。"
                    ),
                    details={"actual_ndim": detail},
                )
            raise KnowledgeBaseUploadError(
                stage="embedding",
                user_message=(
                    "向量化失败：返回向量维度与当前知识库索引维度不一致"
                    f"（期望 {expected_dim}，"
                    f"实际 {detail}）。"
                ),
                details={
                    "expected_dimension": expected_dim,
                    "actual_dimension": detail,
                },
            )

        # DocumentStorage and FAISS cannot share a transaction. Hold _io_lock
        # across the local dual-store write and rollback so concurrent readers
        # (such as backup export) see a consistent document/vector pair.
        async with self.io_lock:
            int_ids = await self.document_storage.insert_documents_batch(
                ids,
                contents,
                metadatas,
            )
            try:
                if len(int_ids) != content_count:
                    raise KnowledgeBaseUploadError(
                        stage="storage",
                        user_message=(
                            f"存储失败：写入文档索引后返回的内部 ID 数量与文本分块数量不一致"
                            f"（期望 {content_count}，实际 {len(int_ids)}）。"
                        ),
                        details={
                            "expected_contents": content_count,
                            "actual_int_ids": len(int_ids),
                        },
                    )
                await self.embedding_storage.insert_batch(vectors_array, int_ids)
            except Exception:
                await self._rollback_partial_insert(ids=ids, int_ids=int_ids)
                raise
            return int_ids

    async def retrieve(
        self,
        query: str,
        k: int = 5,
        fetch_k: int = 20,
        rerank: bool = False,
        metadata_filters: dict | None = None,
    ) -> list[Result]:
        """搜索最相似的文档。

        Args:
            query (str): 查询文本
            k (int): 返回的最相似文档的数量
            fetch_k (int): 在根据 metadata 过滤前从 FAISS 中获取的数量
            rerank (bool): 是否使用重排序。这需要在实例化时提供 rerank_provider, 如果未提供并且 rerank 为 True, 不会抛出异常。
            metadata_filters (dict): 元数据过滤器

        Returns:
            List[Result]: 查询结果

        """
        embedding = await self.embedding_provider.get_embedding(query)
        scores, indices = await self.embedding_storage.search(
            vector=np.array(embedding).astype("float32"),
            k=fetch_k if metadata_filters else k,
        )
        if len(indices[0]) == 0 or indices[0][0] == -1:
            return []
        # normalize scores
        scores[0] = 1.0 - (scores[0] / 2.0)
        # NOTE: maybe the size is less than k.
        fetched_docs = await self.document_storage.get_documents(
            metadata_filters=metadata_filters or {},
            ids=indices[0],
            # The ids already bound the result set. Without this, the storage
            # default limit silently drops ranked candidates when fetch_k > 100.
            limit=None,
        )
        if not fetched_docs:
            return []
        result_docs: list[Result] = []

        idx_pos = {fetch_doc["id"]: idx for idx, fetch_doc in enumerate(fetched_docs)}
        for i, indice_idx in enumerate(indices[0]):
            pos = idx_pos.get(indice_idx)
            if pos is None:
                continue
            fetch_doc = fetched_docs[pos]
            score = scores[0][i]
            result_docs.append(Result(similarity=float(score), data=fetch_doc))

        top_k_results = result_docs[:k]

        if rerank and self.rerank_provider:
            documents = [doc.data["text"] for doc in top_k_results]
            reranked_results = await self.rerank_provider.rerank(query, documents)
            reranked_results = sorted(
                reranked_results,
                key=lambda x: x.relevance_score,
                reverse=True,
            )
            top_k_results = [
                top_k_results[reranked_result.index]
                for reranked_result in reranked_results
            ]

        return top_k_results

    async def _rollback_partial_insert(
        self,
        ids: list[str],
        int_ids: list[int],
    ) -> None:
        """Best-effort cleanup after a partial ``insert_batch`` write.

        DocumentStorage commits independently from FAISS. When FAISS insertion
        fails after documents are written — or after vectors were added in
        memory but not flushed — remove those rows/ids so the two stores do
        not diverge.

        Args:
            ids: Chunk UUID strings written to DocumentStorage.
            int_ids: Internal integer ids returned by DocumentStorage, also
                used as FAISS ids when any vectors may have been added.
        """
        if int_ids:
            try:
                await self.embedding_storage.delete(int_ids)
            except Exception as exc:
                logger.warning(
                    f"Failed to roll back FAISS vectors for partial insert: {exc}",
                )

        for doc_id in ids:
            try:
                await self.document_storage.delete_document_by_doc_id(doc_id)
            except Exception as exc:
                logger.warning(
                    f"Failed to roll back document storage entry {doc_id}: {exc}",
                )

    async def delete(self, doc_id: str) -> None:
        """删除一条文档块（chunk）"""
        async with self.io_lock:
            # 获得对应的 int id
            result = await self.document_storage.get_document_by_doc_id(doc_id)
            int_id = result["id"] if result else None
            if int_id is None:
                return

            # 使用 DocumentStorage 的删除方法
            await self.document_storage.delete_document_by_doc_id(doc_id)
            await self.embedding_storage.delete([int_id])

    async def close(self) -> None:
        await self.document_storage.close()

    async def count_documents(self, metadata_filter: dict | None = None) -> int:
        """计算文档数量

        Args:
            metadata_filter (dict | None): 元数据过滤器

        """
        count = await self.document_storage.count_documents(
            metadata_filters=metadata_filter or {},
        )
        return count

    async def delete_documents(self, metadata_filters: dict) -> None:
        """根据元数据过滤器删除文档"""
        async with self.io_lock:
            docs = await self.document_storage.get_documents(
                metadata_filters=metadata_filters,
                offset=None,
                limit=None,
            )
            doc_ids: list[int] = [doc["id"] for doc in docs]
            await self.embedding_storage.delete(doc_ids)
            await self.document_storage.delete_documents(
                metadata_filters=metadata_filters
            )
