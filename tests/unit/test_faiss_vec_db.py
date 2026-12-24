import asyncio
import errno
import os
import tempfile
from unittest.mock import AsyncMock

import numpy as np
import pytest

from astrbot.core.db.vec_db.faiss_impl import embedding_storage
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


def test_safe_temp_dir_uses_system_temp_when_gettempdir_raises(
    tmp_path, monkeypatch
) -> None:
    system_root = str(tmp_path / "Windows")
    system_temp = os.path.join(system_root, "Temp")
    os.makedirs(system_temp)

    monkeypatch.setattr(embedding_storage.os, "name", "nt")
    monkeypatch.setenv("SystemRoot", system_root)

    def raise_gettempdir():
        raise FileNotFoundError("no temporary directory")

    monkeypatch.setattr(embedding_storage.tempfile, "gettempdir", raise_gettempdir)

    assert embedding_storage._safe_temp_dir() == system_temp


def test_safe_temp_dir_raises_when_every_candidate_rejects_creation(
    tmp_path, monkeypatch
) -> None:
    system_root = str(tmp_path / "Windows")
    system_temp = os.path.join(system_root, "Temp")
    fallback_dir = str(tmp_path / "fallback")
    os.makedirs(fallback_dir)

    monkeypatch.setattr(embedding_storage.os, "name", "nt")
    monkeypatch.setenv("SystemRoot", system_root)
    monkeypatch.setattr(embedding_storage.os.path, "isdir", lambda _path: True)
    monkeypatch.setattr(embedding_storage.os, "access", lambda *_args: True)
    monkeypatch.setattr(embedding_storage.tempfile, "gettempdir", lambda: fallback_dir)

    def deny_creation(*_args, **_kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(embedding_storage.tempfile, "mkstemp", deny_creation)

    with pytest.raises(OSError) as exc_info:
        embedding_storage._safe_temp_dir()

    message = str(exc_info.value)
    assert system_temp in message
    assert fallback_dir in message
    assert "Permission denied" in message


def test_safe_temp_dir_falls_back_to_a_writable_candidate(
    tmp_path, monkeypatch
) -> None:
    system_root = str(tmp_path / "Windows")
    system_temp = os.path.join(system_root, "Temp")
    fallback_dir = str(tmp_path / "fallback")
    os.makedirs(fallback_dir)

    monkeypatch.setattr(embedding_storage.os, "name", "nt")
    monkeypatch.setenv("SystemRoot", system_root)
    monkeypatch.setattr(embedding_storage.tempfile, "gettempdir", lambda: fallback_dir)

    real_mkstemp = tempfile.mkstemp

    def reject_system_temp(*args, **kwargs):
        if kwargs.get("dir") == system_temp:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(embedding_storage.tempfile, "mkstemp", reject_system_temp)

    assert embedding_storage._safe_temp_dir() == fallback_dir


def test_make_temp_file_returns_a_writable_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(embedding_storage, "_safe_temp_dir", lambda: str(tmp_path))

    path = embedding_storage._make_temp_file("_test")
    try:
        assert os.path.isfile(path)
        with open(path, "w", encoding="utf-8") as file:
            file.write("ok")
    finally:
        os.remove(path)


def test_write_index_bridges_through_a_temp_file(tmp_path, monkeypatch) -> None:
    faiss = pytest.importorskip("faiss")
    monkeypatch.setattr(embedding_storage, "_needs_bridge", lambda _path: True)

    index = faiss.IndexFlatL2(2)
    path = str(tmp_path / "中文索引.faiss")
    write_paths = []
    real_write_index = faiss.write_index

    def reject_direct_write(target_index, target_path):
        write_paths.append(target_path)
        if target_path == path:
            raise AssertionError("direct write to a non-ASCII path")
        real_write_index(target_index, target_path)

    monkeypatch.setattr(faiss, "write_index", reject_direct_write)

    EmbeddingStorage._write_index(index, path)

    assert write_paths
    assert path not in write_paths
    assert os.path.isfile(path)
    assert EmbeddingStorage._read_index(path).d == 2


def test_read_index_bridges_through_a_temp_file(tmp_path, monkeypatch) -> None:
    faiss = pytest.importorskip("faiss")
    monkeypatch.setattr(embedding_storage, "_needs_bridge", lambda _path: True)

    path = str(tmp_path / "中文索引.faiss")
    EmbeddingStorage._write_index(faiss.IndexFlatL2(2), path)

    read_paths = []
    real_read_index = faiss.read_index

    def reject_direct_read(target_path):
        read_paths.append(target_path)
        if target_path == path:
            raise RuntimeError("direct read from a non-ASCII path")
        return real_read_index(target_path)

    monkeypatch.setattr(faiss, "read_index", reject_direct_read)

    index = EmbeddingStorage._read_index(path)

    assert index.d == 2
    assert read_paths[0] == path
    assert len(read_paths) == 2
    assert read_paths[1] != path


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
