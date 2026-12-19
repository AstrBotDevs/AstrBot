import asyncio
from unittest.mock import AsyncMock

import numpy as np
import pytest

from astrbot.core.db.vec_db.faiss_impl.embedding_storage import EmbeddingStorage
from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.provider.provider import EmbeddingProvider


class DelayedEmbeddingProvider(EmbeddingProvider):
    def __init__(self) -> None:
        super().__init__({}, {})

    async def get_embedding(self, text: str) -> list[float]:
        return [float(text.removeprefix("chunk-"))]

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        if text[0] == "chunk-0":
            await asyncio.sleep(0.02)
        return [[float(item.removeprefix("chunk-"))] for item in text]

    def get_dim(self) -> int:
        return 1


@pytest.mark.asyncio
async def test_insert_batch_skips_empty_contents() -> None:
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = AsyncMock()
    vec_db.document_storage = AsyncMock()
    vec_db.embedding_storage = AsyncMock()

    result = await FaissVecDB.insert_batch(vec_db, [])

    assert result == []
    vec_db.embedding_provider.get_embeddings_batch.assert_not_awaited()
    vec_db.document_storage.insert_documents_batch.assert_not_awaited()
    vec_db.embedding_storage.insert_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_insert_batch_raises_friendly_error_for_embedding_count_mismatch() -> (
    None
):
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = AsyncMock()
    vec_db.embedding_provider.get_embeddings_batch.return_value = [[0.1, 0.2]]
    vec_db.document_storage = AsyncMock()
    vec_db.embedding_storage = AsyncMock()
    vec_db.embedding_storage.dimension = 2

    with pytest.raises(KnowledgeBaseUploadError) as exc_info:
        await FaissVecDB.insert_batch(
            vec_db,
            contents=["chunk-1", "chunk-2"],
            metadatas=[{}, {}],
            ids=["doc-1", "doc-2"],
        )

    assert "向量化失败" in str(exc_info.value)
    assert "期望 2，实际 1" in str(exc_info.value)
    vec_db.document_storage.insert_documents_batch.assert_not_awaited()
    vec_db.embedding_storage.insert_batch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("embedding_contents", "expected_embedding_contents"),
    [
        (None, ["chunk one", "chunk two"]),
        (
            ["guide\n\nchunk one", "guide\n\nchunk two"],
            ["guide\n\nchunk one", "guide\n\nchunk two"],
        ),
    ],
)
async def test_insert_batch_uses_embedding_contents_without_changing_storage(
    embedding_contents: list[str] | None,
    expected_embedding_contents: list[str],
) -> None:
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = AsyncMock()
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2],
        [0.3, 0.4],
    ]
    vec_db.document_storage = AsyncMock()
    vec_db.document_storage.insert_documents_batch.return_value = [11, 12]
    vec_db.embedding_storage = AsyncMock()
    vec_db.embedding_storage.dimension = 2

    await FaissVecDB.insert_batch(
        vec_db,
        contents=["chunk one", "chunk two"],
        metadatas=[{}, {}],
        ids=["doc-1", "doc-2"],
        embedding_contents=embedding_contents,
    )

    vec_db.embedding_provider.get_embeddings_batch.assert_awaited_once_with(
        expected_embedding_contents,
        batch_size=32,
        tasks_limit=3,
        max_retries=3,
        progress_callback=None,
    )
    vec_db.document_storage.insert_documents_batch.assert_awaited_once_with(
        ["doc-1", "doc-2"],
        ["chunk one", "chunk two"],
        [{}, {}],
    )


@pytest.mark.asyncio
async def test_insert_batch_rejects_embedding_content_count_mismatch() -> None:
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = AsyncMock()
    vec_db.document_storage = AsyncMock()
    vec_db.embedding_storage = AsyncMock()

    with pytest.raises(KnowledgeBaseUploadError) as exc_info:
        await FaissVecDB.insert_batch(
            vec_db,
            contents=["chunk one", "chunk two"],
            metadatas=[{}, {}],
            ids=["doc-1", "doc-2"],
            embedding_contents=["guide\n\nchunk one"],
        )

    assert exc_info.value.stage == "storage"
    assert exc_info.value.details == {
        "expected_contents": 2,
        "actual_embedding_contents": 1,
    }
    vec_db.embedding_provider.get_embeddings_batch.assert_not_awaited()
    vec_db.document_storage.insert_documents_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_retrieve_does_not_truncate_ranked_ids_at_storage_limit() -> None:
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = AsyncMock()
    vec_db.embedding_provider.get_embedding.return_value = [0.1]
    vec_db.embedding_storage = AsyncMock()

    # The closest document has the highest id, so an unordered limit applied
    # to the id lookup would drop it before the ranked order is restored.
    ranked_ids = [101] + list(range(1, 101))
    vec_db.embedding_storage.search.return_value = (
        np.zeros((1, len(ranked_ids))),
        np.array([ranked_ids]),
    )

    async def get_documents(
        metadata_filters: dict,
        ids: list[int] | None = None,
        offset: int | None = 0,
        limit: int | None = 100,
    ) -> list[dict]:
        docs = [
            {"id": doc_id, "text": f"doc-{doc_id}"}
            for doc_id in sorted(ids if ids is not None else [])
            if doc_id != -1
        ]
        return docs if limit is None else docs[:limit]

    vec_db.document_storage = AsyncMock()
    vec_db.document_storage.get_documents.side_effect = get_documents

    results = await FaissVecDB.retrieve(
        vec_db,
        "query",
        k=1,
        fetch_k=len(ranked_ids),
        metadata_filters={"manual": "sports"},
    )

    vec_db.embedding_storage.search.assert_awaited_once()
    assert vec_db.embedding_storage.search.await_args.kwargs["k"] == len(ranked_ids)
    assert results[0].data["id"] == 101
    call_kwargs = vec_db.document_storage.get_documents.await_args.kwargs
    assert call_kwargs["limit"] is None
    assert list(call_kwargs["ids"]) == ranked_ids


def test_embedding_storage_rejects_zero_dimension_for_a_fresh_index(tmp_path) -> None:
    with pytest.raises(ValueError, match="无效的嵌入向量维度"):
        EmbeddingStorage(0, str(tmp_path / "index.faiss"))


def test_embedding_storage_rejects_negative_dimension_for_a_fresh_index() -> None:
    with pytest.raises(ValueError, match="无效的嵌入向量维度"):
        EmbeddingStorage(-1)


def test_embedding_storage_accepts_a_valid_dimension_for_a_fresh_index() -> None:
    storage = EmbeddingStorage(4)

    assert storage.index.d == 4


@pytest.mark.asyncio
async def test_get_embeddings_batch_preserves_input_order_when_batches_finish_out_of_order():
    second_batch_finished = asyncio.Event()
    completion_order: list[str] = []

    class OutOfOrderEmbeddingProvider(DelayedEmbeddingProvider):
        async def get_embeddings(self, text: list[str]) -> list[list[float]]:
            if text[0] == "chunk-0":
                await asyncio.wait_for(second_batch_finished.wait(), timeout=5)
            embeddings = [await self.get_embedding(item) for item in text]
            completion_order.append(text[0])
            if text[0] == "chunk-2":
                second_batch_finished.set()
            return embeddings

    provider = OutOfOrderEmbeddingProvider()
    embeddings = await provider.get_embeddings_batch(
        ["chunk-0", "chunk-1", "chunk-2", "chunk-3"],
        batch_size=2,
        tasks_limit=2,
        max_retries=1,
    )

    assert completion_order == ["chunk-2", "chunk-0"]
    assert embeddings == [[0.0], [1.0], [2.0], [3.0]]


@pytest.mark.asyncio
async def test_insert_batch_streams_real_provider_batches_into_preallocated_float32():
    import numpy as np

    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = DelayedEmbeddingProvider()
    vec_db.document_storage = AsyncMock()
    vec_db.document_storage.insert_documents_batch.return_value = [1, 2, 3, 4]
    vec_db.embedding_storage = AsyncMock()
    vec_db.embedding_storage.dimension = 1

    result = await FaissVecDB.insert_batch(
        vec_db,
        contents=["chunk-0", "chunk-1", "chunk-2", "chunk-3"],
        metadatas=[{}, {}, {}, {}],
        ids=["d0", "d1", "d2", "d3"],
        batch_size=2,
        tasks_limit=2,
    )

    assert result == [1, 2, 3, 4]
    inserted_matrix, inserted_ids = vec_db.embedding_storage.insert_batch.await_args.args
    assert inserted_ids == [1, 2, 3, 4]
    assert inserted_matrix.dtype == np.float32
    assert inserted_matrix.flags["C_CONTIGUOUS"]
    assert inserted_matrix.tolist() == [[0.0], [1.0], [2.0], [3.0]]


@pytest.mark.asyncio
async def test_insert_batch_preallocated_path_validates_dimension_before_doc_write():
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = DelayedEmbeddingProvider()
    vec_db.document_storage = AsyncMock()
    vec_db.embedding_storage = AsyncMock()
    vec_db.embedding_storage.dimension = 3

    with pytest.raises(KnowledgeBaseUploadError) as exc_info:
        await FaissVecDB.insert_batch(
            vec_db,
            contents=["chunk-0", "chunk-1"],
            metadatas=[{}, {}],
            ids=["d0", "d1"],
            batch_size=1,
        )

    assert exc_info.value.stage == "embedding"
    assert exc_info.value.details == {"expected_dimension": 3, "actual_dimension": 1}
    vec_db.document_storage.insert_documents_batch.assert_not_awaited()
    vec_db.embedding_storage.insert_batch.assert_not_awaited()
