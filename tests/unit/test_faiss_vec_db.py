import asyncio
import os
from pathlib import Path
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


def test_embedding_storage_write_index_is_atomic_on_failure(
    tmp_path, monkeypatch
) -> None:
    """Failed FAISS index persistence leaves the prior index intact without temp leaks."""
    import faiss
    import numpy as np

    index_path = tmp_path / "index.faiss"
    storage = EmbeddingStorage(2, str(index_path))
    storage._insert_batch_sync(
        np.array([[1.0, 0.0]], dtype=np.float32),
        [1],
    )
    baseline_bytes = index_path.read_bytes()

    def failing_write(_index, path):
        with open(path, "wb") as f:
            f.write(b"corrupted-partial-bytes")
        raise OSError("disk full")

    monkeypatch.setattr(faiss, "write_index", failing_write)
    with pytest.raises(OSError, match="disk full"):
        EmbeddingStorage._write_index(storage.index, str(index_path))

    assert index_path.read_bytes() == baseline_bytes
    assert [p.name for p in tmp_path.iterdir()] == ["index.faiss"]


@pytest.mark.asyncio
async def test_embedding_storage_offloads_faiss_ops_from_event_loop(
    tmp_path, monkeypatch
) -> None:
    """Async FAISS operations run in a worker thread via asyncio.to_thread."""
    import threading

    import faiss
    import numpy as np

    main_thread_id = threading.get_ident()
    observed_threads: list[int] = []

    storage = EmbeddingStorage(2, str(tmp_path / "threaded.faiss"))
    original_add = storage.index.add_with_ids
    original_search = storage.index.search
    original_remove = storage.index.remove_ids
    original_write = faiss.write_index

    def wrap_write(index, path):
        observed_threads.append(threading.get_ident())
        return original_write(getattr(index, "_target", index), path)

    monkeypatch.setattr(faiss, "write_index", wrap_write)

    class _IndexProxy:
        def __init__(self, target):
            self._target = target

        def add_with_ids(self, vectors, ids):
            observed_threads.append(threading.get_ident())
            return original_add(vectors, ids)

        def search(self, vector, k):
            observed_threads.append(threading.get_ident())
            return original_search(vector, k)

        def remove_ids(self, ids):
            observed_threads.append(threading.get_ident())
            return original_remove(ids)

    storage.index = _IndexProxy(storage.index)
    await storage.insert_batch(np.array([[1.0, 2.0]], dtype=np.float32), [7])
    await storage.search(np.array([1.0, 2.0], dtype=np.float32), 1)
    await storage.delete([7])

    assert len(observed_threads) >= 5
    assert all(tid != main_thread_id for tid in observed_threads)


@pytest.mark.asyncio
async def test_faiss_retrieve_handles_more_than_100_candidates_and_empty_ids(
    tmp_path,
) -> None:
    """FaissVecDB.retrieve passes limit=None and DocumentStorage handles all -1 ids."""
    provider = DelayedEmbeddingProvider()
    vec_db = FaissVecDB(
        doc_store_path=str(tmp_path / "docs.db"),
        index_store_path=str(tmp_path / "vec.faiss"),
        embedding_provider=provider,
    )
    await vec_db.initialize()
    try:
        total = 120
        await vec_db.insert_batch(
            contents=[f"chunk-{i}" for i in range(total)],
            metadatas=[{"kb_id": "kb1", "idx": i} for i in range(total)],
            ids=[f"doc-{i}" for i in range(total)],
            batch_size=total,
        )

        # k=105 triggers fetch_k > 100 when filtered; previously truncated to 100.
        results = await vec_db.retrieve(
            "chunk-0",
            k=105,
            fetch_k=115,
            metadata_filters={"kb_id": "kb1"},
        )
        assert len(results) == 105

        no_match = await vec_db.document_storage.get_documents(
            metadata_filters={},
            ids=[-1, -1],
        )
        assert no_match == []
    finally:
        await vec_db.close()


@pytest.mark.asyncio
async def test_concurrent_embedding_storage_instances_preserve_all_writes(
    tmp_path,
) -> None:
    """Two EmbeddingStorage instances targeting the same file coordinate updates."""
    import numpy as np

    index_path = tmp_path / "shared.faiss"
    storage_a = EmbeddingStorage(2, str(index_path))
    storage_b = EmbeddingStorage(2, str(index_path))

    await asyncio.gather(
        storage_a.insert_batch(np.array([[1.0, 0.0]], dtype=np.float32), [1]),
        storage_b.insert_batch(np.array([[0.0, 1.0]], dtype=np.float32), [2]),
    )

    reloaded = EmbeddingStorage(2, str(index_path))
    assert reloaded.index.ntotal == 2


@pytest.mark.asyncio
async def test_single_insert_rolls_back_doc_and_vector_on_save_failure(
    tmp_path, monkeypatch
) -> None:
    """FaissVecDB.insert rolls back document row and vector when FAISS save fails."""
    import faiss

    provider = DelayedEmbeddingProvider()
    vec_db = FaissVecDB(
        doc_store_path=str(tmp_path / "docs_rollback.db"),
        index_store_path=str(tmp_path / "vec_rollback.faiss"),
        embedding_provider=provider,
    )
    await vec_db.initialize()
    try:

        def failing_write(_index, _path):
            raise OSError("save error")

        monkeypatch.setattr(faiss, "write_index", failing_write)
        with pytest.raises(OSError, match="save error"):
            await vec_db.insert("chunk-1", {"kb_id": "kb1"}, id="single-doc-1")

        assert await vec_db.count_documents() == 0
        assert vec_db.embedding_storage.index.ntotal == 0
    finally:
        await vec_db.close()


def test_embedding_storage_write_index_preserves_posix_acl_xattr(
    tmp_path: Path, monkeypatch
) -> None:
    faiss = pytest.importorskip("faiss")

    index_path = tmp_path / "acl.faiss"
    index = faiss.IndexFlatL2(1)
    EmbeddingStorage._write_index(index, index_path)

    acl_payload = b"posix-acl-payload"
    get_calls: list[tuple[Path, str | bytes]] = []
    set_calls: list[tuple[Path, str | bytes, bytes]] = []
    chmod_calls: list[Path] = []
    events: list[str] = []

    orig_chmod = os.chmod

    def fake_chmod(path, mode, *args, **kwargs):
        chmod_calls.append(Path(path))
        events.append("chmod")
        return orig_chmod(path, mode, *args, **kwargs)

    def fake_getxattr(path, attr):
        get_calls.append((Path(path), attr))
        events.append("getxattr")
        return acl_payload

    def fake_setxattr(path, attr, value):
        set_calls.append((Path(path), attr, value))
        events.append("setxattr")

    monkeypatch.setattr(os, "chmod", fake_chmod)
    monkeypatch.setattr(os, "getxattr", fake_getxattr, raising=False)
    monkeypatch.setattr(os, "setxattr", fake_setxattr, raising=False)

    EmbeddingStorage._write_index(index, index_path)

    resolved_target = index_path.absolute()
    assert get_calls == [(resolved_target, "system.posix_acl_access")]
    assert len(set_calls) == 1
    tmp_target, set_attr, set_value = set_calls[0]
    assert tmp_target.parent == resolved_target.parent
    assert tmp_target != resolved_target
    assert set_attr == "system.posix_acl_access"
    assert set_value == acl_payload
    assert chmod_calls == [tmp_target]
    assert events == ["chmod", "getxattr", "setxattr"]


@pytest.mark.asyncio
async def test_embedding_storage_normalizes_unnormalized_vectors_for_cosine_ranking(
    tmp_path: Path,
) -> None:
    """Unnormalized vectors with mismatched norms rank strictly by cosine similarity."""
    import numpy as np

    index_path = tmp_path / "index.faiss"
    storage = EmbeddingStorage(2, str(index_path))

    # id=10 is aligned with the query direction (cosine=1.0) with norm 10.0;
    # id=20 is orthogonal (cosine=0.0) with norm 0.2. Raw L2 would rank id=20 first.
    await storage.insert_batch(
        np.array([[10.0, 0.0], [0.0, 0.2]], dtype=np.float32),
        [10, 20],
    )

    distances, indices = await storage.search(
        np.array([5.0, 0.0], dtype=np.float32), k=2
    )
    sims = np.clip(1.0 - (distances[0] / 2.0), -1.0, 1.0)

    assert list(indices[0]) == [10, 20]
    assert sims[0] == pytest.approx(1.0, abs=1e-5)
    assert sims[1] == pytest.approx(0.0, abs=1e-5)
    assert list(tmp_path.glob(".faiss_tmp_*")) == []


@pytest.mark.asyncio
async def test_embedding_storage_handles_zero_vectors_without_nan(
    tmp_path: Path,
) -> None:
    """Zero-norm vectors remain finite on insert and search."""
    import numpy as np

    storage = EmbeddingStorage(3, str(tmp_path / "zero.faiss"))
    await storage.insert(np.array([0.0, 0.0, 0.0], dtype=np.float32), 7)

    distances, indices = await storage.search(
        np.array([0.0, 0.0, 0.0], dtype=np.float32), k=1
    )

    assert int(indices[0][0]) == 7
    assert np.isfinite(distances[0][0])


@pytest.mark.asyncio
async def test_embedding_storage_migrates_legacy_unnormalized_index_on_load(
    tmp_path: Path,
) -> None:
    """Legacy unnormalized IndexIDMap(IndexFlatL2) migrates in place on load."""
    import faiss
    import numpy as np

    index_path = tmp_path / "legacy.faiss"
    legacy_index = faiss.IndexIDMap(faiss.IndexFlatL2(2))
    legacy_index.add_with_ids(
        np.array([[10.0, 0.0], [0.0, 0.2]], dtype=np.float32),
        np.array([101, 202], dtype=np.int64),
    )
    faiss.write_index(legacy_index, str(index_path))

    migrated = EmbeddingStorage(2, str(index_path))
    distances, indices = await migrated.search(
        np.array([3.0, 0.0], dtype=np.float32), k=2
    )
    sims = np.clip(1.0 - (distances[0] / 2.0), -1.0, 1.0)

    assert list(indices[0]) == [101, 202]
    assert sims[0] == pytest.approx(1.0, abs=1e-5)
    assert sims[1] == pytest.approx(0.0, abs=1e-5)
    assert list(tmp_path.glob(".faiss_tmp_*")) == []

    reloaded = faiss.read_index(str(index_path))
    vectors = faiss.downcast_index(reloaded.index).reconstruct_n(0, reloaded.ntotal)
    norms = np.linalg.norm(vectors, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-5)
