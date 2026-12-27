import asyncio
import time
import uuid

import numpy as np
from sqlmodel import select

from astrbot import logger
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.provider.provider import EmbeddingProvider, RerankProvider

from ..base import BaseVecDB, Result
from .document_storage import Document, DocumentStorage, PendingVectorRestore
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
        """Recover interrupted edits before serving any searches."""
        await self.document_storage.initialize()
        async with (
            self.io_lock,
            self.document_storage.get_session() as session,
            session.begin(),
        ):
            pending = await session.scalars(select(PendingVectorRestore))
            for undo in pending.all():
                document = await session.get(Document, undo.id)
                await session.delete(undo)
                # A deleted row's integer ID may now belong to another chunk.
                if document is None or document.doc_id != undo.doc_id:
                    continue
                previous = np.frombuffer(undo.vector, dtype=np.float32)
                current = self.embedding_storage.get_vector(undo.id)
                if np.array_equal(current, previous):
                    continue
                async with self.embedding_storage.replace_vector(
                    undo.id, previous, current
                ):
                    await session.flush()

    async def insert(
        self,
        content: str,
        metadata: dict | None = None,
        id: str | None = None,
    ) -> int:
        """Store a chunk in SQLite and index its embedding in FAISS.

        Args:
            content: Chunk text to store and embed.
            metadata: Optional attributes for filtering search results.
            id: External chunk ID. Defaults to a new UUID.

        Returns:
            The internal ID shared by the SQLite row and the FAISS vector.
        """
        metadata = metadata or {}
        str_id = id or str(uuid.uuid4())

        vector = await self.embedding_provider.get_embedding(content)
        vector = np.array(vector, dtype=np.float32)

        async with self.io_lock:
            # Let SQLite assign the integer ID that FAISS will use.
            int_id = await self.document_storage.insert_document(
                str_id, content, metadata
            )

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
        """Embed and validate all chunks before writing to SQLite and FAISS.

        Args:
            contents: Original chunk texts to store in SQLite.
            metadatas: Optional metadata for each chunk, in input order.
            ids: External chunk IDs. Defaults to a new UUID for each chunk.
            batch_size: Number of texts per embedding request.
            tasks_limit: Maximum number of concurrent embedding requests.
            max_retries: Maximum number of attempts per batch.
            progress_callback: Async callback receiving the completed and total
                text counts after each successful batch.
            embedding_contents: Optional enriched texts used only for embeddings.

        Returns:
            Internal document IDs in input order, or an empty list for an empty batch.

        Raises:
            KnowledgeBaseUploadError: If input lengths, vector counts, vector
                dimensions, or the number of stored IDs do not match.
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

        start = time.time()
        logger.debug(f"Generating embeddings for {len(contents)} contents...")
        vectors = await self.embedding_provider.get_embeddings_batch(
            embedding_contents,
            batch_size=batch_size,
            tasks_limit=tasks_limit,
            max_retries=max_retries,
            progress_callback=progress_callback,
        )
        end = time.time()
        logger.debug(
            f"Generated embeddings for {len(contents)} contents in {end - start:.2f} seconds.",
        )
        if len(vectors) != content_count:
            raise KnowledgeBaseUploadError(
                stage="embedding",
                user_message=(
                    "向量化失败：嵌入模型返回的向量数量与文本分块数量不一致"
                    f"（期望 {content_count}，实际 {len(vectors)}）。"
                    "这通常说明当前 Embedding 接口未完整返回批量结果，"
                    "或该服务不兼容当前批量请求格式。"
                ),
                details={
                    "expected_contents": content_count,
                    "actual_vectors": len(vectors),
                },
            )

        # Validate vector format/dimension before any local write so validation
        # failures never leave a half-written document store.
        try:
            vectors_array = np.asarray(vectors, dtype=np.float32)
        except (TypeError, ValueError) as exc:
            raise KnowledgeBaseUploadError(
                stage="embedding",
                user_message=(
                    "向量化失败：嵌入模型返回的向量格式不正确，"
                    "无法转换为统一的浮点向量矩阵。"
                ),
                details={"vector_count": len(vectors)},
            ) from exc
        if vectors_array.ndim != 2:
            raise KnowledgeBaseUploadError(
                stage="embedding",
                user_message=(
                    "向量化失败：嵌入模型返回的向量格式不正确，无法构造成二维向量矩阵。"
                ),
                details={"actual_ndim": int(vectors_array.ndim)},
            )
        if vectors_array.shape[1] != self.embedding_storage.dimension:
            raise KnowledgeBaseUploadError(
                stage="embedding",
                user_message=(
                    "向量化失败：返回向量维度与当前知识库索引维度不一致"
                    f"（期望 {self.embedding_storage.dimension}，"
                    f"实际 {vectors_array.shape[1]}）。"
                ),
                details={
                    "expected_dimension": self.embedding_storage.dimension,
                    "actual_dimension": int(vectors_array.shape[1]),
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

    async def update_document(
        self, original: dict, content: str, *, embedding: list[float]
    ) -> None:
        """Update a single chunk and preserve its SQLite and FAISS IDs.

        Args:
            original: Snapshot from DocumentStorage before editing.
            content: Replacement text for storage and keyword search.
            embedding: Replacement embedding for this chunk.
        """
        vector = np.asarray(embedding, dtype=np.float32)
        dimension = self.embedding_storage.dimension
        if vector.shape != (dimension,) or not np.isfinite(vector).all():
            raise ValueError("向量化失败：返回向量无效或维度与知识库索引不一致")

        async def persist() -> None:
            async with self.document_storage.get_session() as session:
                previous = self.embedding_storage.get_vector(original["id"])
                await self.document_storage.update_document_text(
                    session, original, content, previous.tobytes()
                )
                async with self.embedding_storage.replace_vector(
                    original["id"], vector, previous
                ):
                    await session.commit()

        async with self.io_lock:
            # A disconnected request must not release the lock while a background
            # index write or SQLite commit is still in flight.
            task = asyncio.create_task(persist())
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    async def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        fetch_k: int = 20,
        rerank: bool = False,
        metadata_filters: dict | None = None,
        *,
        k: int | None = None,
    ) -> list[Result]:
        """Retrieve similar documents from FAISS.

        Args:
            query: Text to search for.
            top_k: Maximum number of results to return. Defaults to five.
            fetch_k: Number of candidates to fetch before filtering.
            rerank: Whether to rerank matches when a reranker is available.
            metadata_filters: Metadata constraints on matching documents.
            k: Legacy keyword for top_k.

        Returns:
            Matching documents in ranked order.

        Raises:
            TypeError: If both top_k and k are supplied.
        """
        if top_k is None:
            top_k = k if k is not None else 5
        elif k is not None:
            raise TypeError("Specify only one of top_k and k")

        embedding = await self.embedding_provider.get_embedding(query)
        # Read scores and text from the same side of a concurrent edit.
        async with self.io_lock:
            scores, indices = await self.embedding_storage.search(
                vector=np.array(embedding).astype("float32"),
                k=fetch_k if metadata_filters else top_k,
            )
            if len(indices[0]) == 0 or indices[0][0] == -1:
                return []
            # normalize scores
            scores[0] = 1.0 - (scores[0] / 2.0)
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

        top_k_results = result_docs[:top_k]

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

    async def delete(self, doc_id: str) -> bool:
        """Delete a chunk and its vector.

        Args:
            doc_id: External ID of the chunk.

        Returns:
            True if the chunk was deleted, or False if it did not exist.
        """
        async with self.io_lock:
            # Resolve the FAISS ID before deleting the SQLite row that holds it.
            result = await self.document_storage.get_document_by_doc_id(doc_id)
            int_id = result["id"] if result else None
            if int_id is None:
                return False

            await self.document_storage.delete_document_by_doc_id(doc_id)
            await self.embedding_storage.delete([int_id])
            return True

    async def close(self) -> None:
        await self.document_storage.close()

    async def count_documents(self, metadata_filter: dict | None = None) -> int:
        """Count documents that match the metadata filter.

        Args:
            metadata_filter: Optional metadata constraints.

        Returns:
            The number of matching documents, or the total if no filter is given.
        """
        count = await self.document_storage.count_documents(
            metadata_filters=metadata_filter or {},
        )
        return count

    async def delete_documents(self, metadata_filters: dict) -> None:
        """Delete matching documents and their FAISS vectors.

        Args:
            metadata_filters: Metadata constraints that select documents to delete.
        """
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
