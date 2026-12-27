"""
Unit tests for knowledge base upload atomicity / compensating rollback.

Covers:
1. insert_batch rolls back document rows when FAISS insert fails
2. upload_document cleans up chunks/vectors/media on storage failure
3. upload_document cleans up after metadata failure (post insert_batch)
4. upload_document does NOT roll back after metadata is committed
5. Real DocumentStorage + EmbeddingStorage leave no orphans on FAISS failure
6. Dimension validation failures never write to DocumentStorage

These tests use lazy imports and a ProviderManager stub to avoid circular
import issues in the astrbot core module chain (same pattern as
test_kb_manager_resilience.py).
"""

import asyncio
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.knowledge_base.models import KBDocument, KnowledgeBase


@pytest.fixture
def stub_provider_manager_module():
    """Stub provider manager module to avoid circular imports in unit tests."""
    original_module = sys.modules.get("astrbot.core.provider.manager")
    stub_module = types.ModuleType("astrbot.core.provider.manager")

    class ProviderManager: ...

    setattr(stub_module, "ProviderManager", ProviderManager)
    sys.modules["astrbot.core.provider.manager"] = stub_module

    # Drop already-imported modules that transitively need ProviderManager so
    # they re-import against the stub.
    to_drop = [
        name
        for name in list(sys.modules)
        if name.startswith("astrbot.core.knowledge_base.kb_helper")
        or name.startswith("astrbot.core.knowledge_base.kb_mgr")
    ]
    for name in to_drop:
        sys.modules.pop(name, None)

    try:
        yield
    finally:
        if original_module is not None:
            sys.modules["astrbot.core.provider.manager"] = original_module
        else:
            sys.modules.pop("astrbot.core.provider.manager", None)


def _make_vec_db() -> FaissVecDB:
    vec_db = FaissVecDB.__new__(FaissVecDB)
    vec_db.embedding_provider = AsyncMock()
    vec_db.document_storage = AsyncMock()
    vec_db.embedding_storage = AsyncMock()
    vec_db.embedding_storage.dimension = 2
    return vec_db


def _import_kb_helper():
    from astrbot.core.knowledge_base.kb_helper import KBHelper

    return KBHelper


def _failing_get_db():
    @asynccontextmanager
    async def _cm():
        raise RuntimeError("kb.db locked")
        yield  # pragma: no cover

    return _cm


def _successful_get_db(session):
    @asynccontextmanager
    async def _cm():
        yield session

    return _cm


def _successful_begin():
    @asynccontextmanager
    async def _cm():
        yield None

    return _cm


def _session_with_begin(execute_side_effect=None):
    """Session mock that supports ``async with session.begin()``."""
    session = MagicMock()
    session.begin = _successful_begin()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.execute = AsyncMock(side_effect=execute_side_effect)
    return session


async def _make_real_vec_db(tmp_path: Path, dim: int = 4) -> FaissVecDB:
    """Build a FaissVecDB backed by real DocumentStorage + EmbeddingStorage."""
    doc_path = str(tmp_path / "doc.db")
    index_path = str(tmp_path / "index.faiss")

    embedding_provider = MagicMock()
    # get_dim is sync in EmbeddingProvider; must return a plain int for FAISS.
    embedding_provider.get_dim = MagicMock(return_value=dim)
    embedding_provider.get_embeddings_batch = AsyncMock()
    embedding_provider.get_embedding = AsyncMock()

    vec_db = FaissVecDB(
        doc_store_path=doc_path,
        index_store_path=index_path,
        embedding_provider=embedding_provider,
    )
    await vec_db.initialize()
    return vec_db


@pytest.mark.asyncio
async def test_edit_chunk_preserves_identity_and_updates_both_indexes(
    tmp_path: Path, stub_provider_manager_module
) -> None:
    """Edits stay within the owning document, including after a restart."""
    KBHelper = _import_kb_helper()
    db = await _make_real_vec_db(tmp_path, dim=2)
    helper = KBHelper.__new__(KBHelper)
    helper.kb = KnowledgeBase(kb_id="kb", kb_name="test")
    helper.get_document = AsyncMock(
        return_value=KBDocument(kb_id="kb", doc_name="guide.md")
    )
    helper._ensure_vec_db = AsyncMock(return_value=db)
    helper.vec_db = db
    db.embedding_provider.get_embeddings_batch.return_value = [[1, 0], [0, 1]]
    db.embedding_provider.get_embedding.return_value = [-1, 0]
    try:
        await db.insert_batch(
            ["apricot", "banana"],
            [{"kb_id": "kb", "kb_doc_id": "doc", "chunk_index": i} for i in range(2)],
            ids=["first", "second"],
        )
        original = await db.document_storage.get_document_by_doc_id("first")
        with pytest.raises(ValueError, match="当前文档"):
            await helper.update_chunk("other", "first", "pineapple")
        await helper.update_chunk("doc", "first", "apricot")
        db.embedding_provider.get_embedding.assert_not_awaited()
        await helper.update_chunk("doc", "first", "pineapple")
        db.embedding_provider.get_embedding.assert_awaited_once_with(
            "guide\n\npineapple"
        )
    finally:
        await db.close()

    reopened = await _make_real_vec_db(tmp_path, dim=2)
    try:
        store = reopened.document_storage
        edited = await store.get_document_by_doc_id("first")
        for key in ("id", "doc_id", "metadata", "created_at"):
            assert edited[key] == original[key]
        assert edited["text"] == "pineapple"
        assert (await store.get_document_by_doc_id("second"))["text"] == "banana"
        assert reopened.embedding_storage.index.ntotal == 2
        reopened.embedding_provider.get_embedding.return_value = [-1, 0]
        (hit,) = await reopened.retrieve("pineapple", top_k=1)
        assert hit.data["doc_id"] == "first" and hit.similarity == 1
        if store.fts5_available:
            assert await store.search_sparse(["apricot"], 2) == []
            matches = await store.search_sparse(["pineapple"], 2)
            assert [row["doc_id"] for row in matches] == ["first"]
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_chunk_edit_during_fts_fallback_rebuilds_on_reopen(
    tmp_path: Path,
) -> None:
    """An edit can leave stale tokens even when the row counts still match."""
    db = await _make_real_vec_db(tmp_path, dim=2)
    try:
        db.embedding_provider.get_embedding.return_value = [1, 0]
        await db.insert("apricot", id="chunk")
        store = db.document_storage
        assert await store.search_sparse(["apricot"], 1)
        # Simulate the fallback after a transient FTS query failure.
        store.fts5_available = False
        original = await store.get_document_by_doc_id("chunk")
        await db.update_document(original, "pineapple", embedding=[0, 1])
    finally:
        await db.close()

    reopened = await _make_real_vec_db(tmp_path, dim=2)
    try:
        store = reopened.document_storage
        assert await store.search_sparse(["apricot"], 1) == []
        matches = await store.search_sparse(["pineapple"], 1)
        assert [row["doc_id"] for row in matches] == ["chunk"]
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_stale_chunk_edit_cannot_overwrite_a_newer_vector(tmp_path: Path) -> None:
    """A slower embedding request must not undo a newer edit on disk or in memory."""
    db = await _make_real_vec_db(tmp_path, dim=2)
    try:
        provider = db.embedding_provider
        provider.get_embedding.return_value = [1, 0]
        await db.insert("before", id="chunk")
        snapshot = await db.document_storage.get_document_by_doc_id("chunk")
        await db.update_document(snapshot, "current", embedding=[0, 1])
        committed = (tmp_path / "index.faiss").read_bytes()

        with pytest.raises(ValueError, match="刷新"):
            await db.update_document(snapshot, "stale", embedding=[-1, 0])

        assert (tmp_path / "index.faiss").read_bytes() == committed
        provider.get_embedding.return_value = [0, 1]
        (hit,) = await db.retrieve("current")
        assert hit.data["text"] == "current" and hit.similarity == 1
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["index_write", "sql_commit"])
async def test_chunk_edit_rolls_back_both_stores(tmp_path: Path, failure: str) -> None:
    """A failed save must leave the original text and vector searchable."""
    db = await _make_real_vec_db(tmp_path, dim=2)
    try:
        provider = db.embedding_provider
        provider.get_embedding.return_value = [1, 0]
        await db.insert("apricot", id="chunk")
        store = db.document_storage
        original = await store.get_document_by_doc_id("chunk")
        index_bytes = (tmp_path / "index.faiss").read_bytes()
        fault = (
            patch.object(db.embedding_storage, "_write_index", side_effect=OSError)
            if failure == "index_write"
            else patch(
                "sqlalchemy.ext.asyncio.AsyncSession.commit", side_effect=OSError
            )
        )
        with fault, pytest.raises(OSError):
            await db.update_document(original, "banana", embedding=[0, 1])

        assert await store.get_document_by_doc_id("chunk") == original
        assert (tmp_path / "index.faiss").read_bytes() == index_bytes
        provider.get_embedding.return_value = [1, 0]
        (hit,) = await db.retrieve("apricot")
        assert hit.similarity == 1
        if store.fts5_available:
            assert await store.search_sparse(["apricot"], 1)
            assert await store.search_sparse(["banana"], 1) == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_chunk_edit_recovers_after_failed_disk_rollback(tmp_path: Path) -> None:
    """Restart with the new index on disk but only the old SQL row committed."""
    db = await _make_real_vec_db(tmp_path, dim=2)
    try:
        db.embedding_provider.get_embedding.return_value = [1, 0]
        await db.insert("apricot", id="chunk")
        original = await db.document_storage.get_document_by_doc_id("chunk")
        index_path = tmp_path / "index.faiss"
        old_index = index_path.read_bytes()
        write = db.embedding_storage._write_index

        def fail_rollback(index, path):
            if index_path.read_bytes() != old_index:
                raise OSError("rollback write failed")
            write(index, path)

        with (
            patch.object(db.embedding_storage, "_write_index", fail_rollback),
            patch("sqlalchemy.ext.asyncio.AsyncSession.commit", side_effect=OSError),
            pytest.raises(OSError, match="rollback write failed"),
        ):
            await db.update_document(original, "banana", embedding=[0, 1])
        assert index_path.read_bytes() != old_index
        (hit,) = await db.retrieve("apricot")
        assert hit.data["text"] == "apricot" and hit.similarity == 1
    finally:
        await db.close()

    reopened = await _make_real_vec_db(tmp_path, dim=2)
    try:
        reopened.embedding_provider.get_embedding.return_value = [1, 0]
        (hit,) = await reopened.retrieve("apricot")
        assert hit.data["text"] == "apricot" and hit.similarity == 1
        assert index_path.read_bytes() == old_index
        store = reopened.document_storage
        if store.fts5_available:
            assert await store.search_sparse(["apricot"], 1)
            assert not await store.search_sparse(["banana"], 1)
    finally:
        await reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reload_target", ["provider", "knowledge_base"])
async def test_chunk_edit_rejects_embedding_from_replaced_instance(
    tmp_path: Path, stub_provider_manager_module, monkeypatch, reload_target: str
) -> None:
    """Reloading during embedding must not write through a closed database."""
    from astrbot.core.knowledge_base import kb_mgr

    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(tmp_path))
    monkeypatch.setattr(kb_mgr, "DB_PATH", tmp_path / "kb.db")
    provider = MagicMock()
    provider.get_dim.return_value = 2
    provider.get_embedding = AsyncMock(return_value=[1, 0])
    providers = AsyncMock()
    providers.get_provider_by_id.return_value = provider
    manager = kb_mgr.KnowledgeBaseManager(providers)
    await manager._init_kb_database()
    helper = await manager.create_kb("guide", embedding_provider_id="provider")
    kb_id = helper.kb.kb_id
    helper.get_document = AsyncMock(
        return_value=KBDocument(kb_id=kb_id, doc_name="guide.md")
    )
    started = asyncio.Event()
    resume = asyncio.Event()

    async def slow_embedding(text):
        started.set()
        await resume.wait()
        return [0, 1]

    try:
        await helper.vec_db.insert(
            "apricot", {"kb_id": kb_id, "kb_doc_id": "doc"}, id="chunk"
        )
        provider.get_embedding.side_effect = slow_embedding
        edit = asyncio.create_task(helper.update_chunk("doc", "chunk", "banana"))
        await asyncio.wait_for(started.wait(), timeout=5)
        if reload_target == "provider":
            replacement = MagicMock()
            replacement.get_dim.return_value = 2
            providers.get_provider_by_id.return_value = replacement
            await asyncio.wait_for(helper.initialize(), timeout=5)
        else:
            await asyncio.wait_for(manager.update_kb(kb_id, "renamed"), timeout=5)
        resume.set()
        with pytest.raises(ValueError, match="刷新"):
            await edit
        current = manager.kb_insts[kb_id].vec_db
        current.embedding_provider.get_embedding = AsyncMock(return_value=[1, 0])
        (hit,) = await current.retrieve("apricot")
        assert hit.data["text"] == "apricot" and hit.similarity == 1
    finally:
        resume.set()
        await manager.terminate()


@pytest.mark.asyncio
async def test_insert_batch_rolls_back_documents_when_faiss_fails() -> None:
    """FAISS write failure should delete rows already committed to DocumentStorage."""
    vec_db = _make_vec_db()
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2],
        [0.3, 0.4],
    ]
    vec_db.document_storage.insert_documents_batch.return_value = [11, 12]
    vec_db.embedding_storage.insert_batch.side_effect = RuntimeError(
        "faiss write failed",
    )

    with pytest.raises(RuntimeError, match="faiss write failed"):
        await FaissVecDB.insert_batch(
            vec_db,
            contents=["chunk-1", "chunk-2"],
            metadatas=[{"kb_doc_id": "doc-1"}, {"kb_doc_id": "doc-1"}],
            ids=["c1", "c2"],
        )

    vec_db.embedding_storage.delete.assert_awaited_once_with([11, 12])
    assert vec_db.document_storage.delete_document_by_doc_id.await_count == 2
    vec_db.document_storage.delete_document_by_doc_id.assert_any_await("c1")
    vec_db.document_storage.delete_document_by_doc_id.assert_any_await("c2")


@pytest.mark.asyncio
async def test_insert_batch_rolls_back_on_int_id_count_mismatch() -> None:
    """Mismatched int_id count after document insert should roll back those docs."""
    vec_db = _make_vec_db()
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2],
        [0.3, 0.4],
    ]
    vec_db.document_storage.insert_documents_batch.return_value = [11]  # mismatch

    with pytest.raises(KnowledgeBaseUploadError) as exc_info:
        await FaissVecDB.insert_batch(
            vec_db,
            contents=["chunk-1", "chunk-2"],
            metadatas=[{}, {}],
            ids=["c1", "c2"],
        )

    assert "内部 ID 数量" in str(exc_info.value)
    vec_db.embedding_storage.insert_batch.assert_not_awaited()
    vec_db.embedding_storage.delete.assert_awaited_once_with([11])
    assert vec_db.document_storage.delete_document_by_doc_id.await_count == 2


@pytest.mark.asyncio
async def test_insert_batch_dimension_mismatch_does_not_write_documents() -> None:
    """Dimension validation must fail before DocumentStorage is written."""
    vec_db = _make_vec_db()
    vec_db.embedding_storage.dimension = 4
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2],  # wrong dim
        [0.3, 0.4],
    ]

    with pytest.raises(KnowledgeBaseUploadError) as exc_info:
        await FaissVecDB.insert_batch(
            vec_db,
            contents=["chunk-1", "chunk-2"],
            metadatas=[{}, {}],
            ids=["c1", "c2"],
        )

    assert "维度" in str(exc_info.value)
    vec_db.document_storage.insert_documents_batch.assert_not_awaited()
    vec_db.embedding_storage.insert_batch.assert_not_awaited()


@pytest.mark.asyncio
async def test_insert_batch_real_storage_rolls_back_on_faiss_failure(
    tmp_path: Path,
) -> None:
    """Real DocumentStorage must not keep orphan chunks when FAISS write fails."""
    vec_db = await _make_real_vec_db(tmp_path, dim=4)
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2, 0.3, 0.4],
        [0.5, 0.6, 0.7, 0.8],
    ]

    original_insert = vec_db.embedding_storage.insert_batch

    async def boom(vectors, ids):
        # Simulate failure after in-memory add would happen: force raise before
        # success so DocumentStorage rows must be cleaned up.
        raise RuntimeError("simulated faiss disk write failure")

    vec_db.embedding_storage.insert_batch = boom  # type: ignore[method-assign]

    kb_doc_id = "kb-doc-real-1"
    with pytest.raises(RuntimeError, match="simulated faiss"):
        await vec_db.insert_batch(
            contents=["alpha chunk", "beta chunk"],
            metadatas=[
                {"kb_id": "kb-1", "kb_doc_id": kb_doc_id, "chunk_index": 0},
                {"kb_id": "kb-1", "kb_doc_id": kb_doc_id, "chunk_index": 1},
            ],
            ids=["chunk-a", "chunk-b"],
        )

    remaining = await vec_db.document_storage.get_documents(
        metadata_filters={"kb_doc_id": kb_doc_id},
        offset=None,
        limit=None,
    )
    assert remaining == []
    assert await vec_db.count_documents(metadata_filter={"kb_doc_id": kb_doc_id}) == 0

    # Restore for clean close; index should still be empty / consistent.
    vec_db.embedding_storage.insert_batch = original_insert  # type: ignore[method-assign]
    await vec_db.close()


@pytest.mark.asyncio
async def test_insert_batch_real_storage_dimension_mismatch_leaves_no_docs(
    tmp_path: Path,
) -> None:
    """Real storage: wrong embedding dim must not leave any document rows."""
    vec_db = await _make_real_vec_db(tmp_path, dim=4)
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2],  # dim 2 != 4
        [0.3, 0.4],
    ]

    with pytest.raises(KnowledgeBaseUploadError):
        await vec_db.insert_batch(
            contents=["alpha", "beta"],
            metadatas=[
                {"kb_id": "kb-1", "kb_doc_id": "doc-dim", "chunk_index": 0},
                {"kb_id": "kb-1", "kb_doc_id": "doc-dim", "chunk_index": 1},
            ],
            ids=["c1", "c2"],
        )

    remaining = await vec_db.document_storage.get_documents(
        metadata_filters={"kb_doc_id": "doc-dim"},
        offset=None,
        limit=None,
    )
    assert remaining == []
    await vec_db.close()


@pytest.mark.asyncio
async def test_upload_document_cleans_up_on_storage_failure(
    tmp_path: Path,
    stub_provider_manager_module,
) -> None:
    """Storage failure should clean media and request chunk/vector rollback."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.kb = KnowledgeBase(
        kb_name="Test KB",
        description="",
        embedding_provider_id="emb",
    )
    helper.kb_db = MagicMock()
    helper.vec_db = AsyncMock()
    helper.kb_medias_dir = tmp_path / "medias"
    helper.kb_medias_dir.mkdir()
    helper.chunker = AsyncMock()
    helper.chunker.chunk = AsyncMock(return_value=["hello world"])

    media_file = helper.kb_medias_dir / "will-be-set" / "img.png"

    async def fake_save_media(**kwargs):
        nonlocal media_file
        doc_id = kwargs["doc_id"]
        media_dir = helper.kb_medias_dir / doc_id
        media_dir.mkdir(parents=True, exist_ok=True)
        media_file = media_dir / "img.png"
        media_file.write_bytes(b"fake-image")
        media = MagicMock()
        media.file_path = str(media_file)
        return media

    helper._save_media = AsyncMock(side_effect=fake_save_media)
    helper.vec_db.insert_batch.side_effect = RuntimeError("embedding provider down")
    helper.vec_db.delete_documents = AsyncMock()
    helper.kb_db.get_db = _successful_get_db(_session_with_begin())

    parse_result = MagicMock()
    parse_result.text = "hello world"
    parse_result.media = [
        MagicMock(
            media_type="image",
            file_name="img.png",
            content=b"fake-image",
            mime_type="image/png",
        ),
    ]

    with (
        patch(
            "astrbot.core.knowledge_base.kb_helper.select_parser",
            new=AsyncMock(
                return_value=MagicMock(parse=AsyncMock(return_value=parse_result)),
            ),
        ),
        patch.object(helper, "_ensure_vec_db", new=AsyncMock()),
        pytest.raises(KnowledgeBaseUploadError) as exc_info,
    ):
        await helper.upload_document(
            file_name="demo.txt",
            file_content=b"hello world",
            file_type="txt",
        )

    assert exc_info.value.stage == "storage"
    assert "cause" in exc_info.value.details
    helper.vec_db.delete_documents.assert_awaited()
    assert not media_file.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("file_name", "file_type"),
    [
        ("guide.docx", "docx"),
        ("guide.xlsx", "xlsx"),
        ("guide.xls", "xls"),
        ("guide.rst", "rst"),
        ("guide.adoc", "adoc"),
        ("guide.epub", "epub"),
    ],
)
async def test_upload_document_preserves_markdown_heading_paths(
    file_name: str,
    file_type: str,
    tmp_path: Path,
    stub_provider_manager_module,
) -> None:
    """Structured parser output should retain parent headings in embeddings."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.kb = KnowledgeBase(
        kb_name="Test KB",
        description="",
        embedding_provider_id="emb",
    )
    helper.kb_db = MagicMock()
    helper.kb_db.get_db = _failing_get_db()
    helper.vec_db = AsyncMock()
    helper.vec_db.insert_batch.side_effect = RuntimeError("stop after chunking")
    helper.vec_db.delete_documents = AsyncMock()
    helper.kb_medias_dir = tmp_path / "medias"
    helper.chunker = AsyncMock()

    parse_result = MagicMock(
        text=(
            "# Handbook\n\nOverview.\n\n"
            "## Installation\n\nInstall the package.\n\n"
            "### Linux\n\nRun the command."
        ),
        media=[],
    )

    with (
        patch(
            "astrbot.core.knowledge_base.kb_helper.select_parser",
            new=AsyncMock(
                return_value=MagicMock(parse=AsyncMock(return_value=parse_result)),
            ),
        ),
        patch.object(helper, "_ensure_vec_db", new=AsyncMock()),
        pytest.raises(KnowledgeBaseUploadError) as exc_info,
    ):
        await helper.upload_document(
            file_name=file_name,
            file_content=b"structured document",
            file_type=file_type,
        )

    assert exc_info.value.stage == "storage"
    helper.chunker.chunk.assert_not_awaited()
    contents = helper.vec_db.insert_batch.await_args.kwargs["contents"]
    embedding_contents = helper.vec_db.insert_batch.await_args.kwargs[
        "embedding_contents"
    ]
    assert "Handbook > Installation\n\n### Linux" in contents[2]
    assert embedding_contents[2] == f"guide\n\n{contents[2]}"


@pytest.mark.asyncio
async def test_upload_document_cleans_up_on_metadata_failure(
    stub_provider_manager_module,
) -> None:
    """Metadata commit failure after insert_batch should delete written chunks."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.kb = KnowledgeBase(
        kb_name="Test KB",
        description="",
        embedding_provider_id="emb",
    )
    helper.kb_db = MagicMock()
    helper.vec_db = AsyncMock()
    helper.kb_medias_dir = Path("/tmp/kb-medias-unused")
    helper.chunker = AsyncMock()

    helper.vec_db.insert_batch = AsyncMock()
    helper.vec_db.delete_documents = AsyncMock()
    helper.kb_db.get_db = _failing_get_db()

    with (
        patch.object(helper, "_ensure_vec_db", new=AsyncMock()),
        pytest.raises(KnowledgeBaseUploadError) as exc_info,
    ):
        await helper.upload_document(
            file_name="demo.txt",
            file_content=None,
            file_type="txt",
            pre_chunked_text=["chunk a", "chunk b"],
        )

    assert exc_info.value.stage == "metadata"
    helper.vec_db.insert_batch.assert_awaited_once()
    assert helper.vec_db.insert_batch.await_args.kwargs["contents"] == [
        "chunk a",
        "chunk b",
    ]
    assert helper.vec_db.insert_batch.await_args.kwargs["embedding_contents"] == [
        "demo\n\nchunk a",
        "demo\n\nchunk b",
    ]
    helper.vec_db.delete_documents.assert_awaited()


@pytest.mark.asyncio
async def test_upload_document_skips_rollback_after_metadata_commit(
    stub_provider_manager_module,
) -> None:
    """Stats refresh failure after metadata commit must not roll back the doc."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.kb = KnowledgeBase(
        kb_name="Test KB",
        description="",
        embedding_provider_id="emb",
    )
    helper.kb_db = MagicMock()
    helper.vec_db = AsyncMock()
    helper.kb_medias_dir = Path("/tmp/kb-medias-unused")
    helper.chunker = AsyncMock()
    helper.vec_db.insert_batch = AsyncMock()
    helper.vec_db.delete_documents = AsyncMock()
    helper.kb_db.update_kb_stats = AsyncMock(side_effect=RuntimeError("stats fail"))
    helper.refresh_kb = AsyncMock()
    helper.refresh_document = AsyncMock()

    session = _session_with_begin()
    helper.kb_db.get_db = _successful_get_db(session)

    with (
        patch.object(helper, "_ensure_vec_db", new=AsyncMock()),
        pytest.raises(KnowledgeBaseUploadError) as exc_info,
    ):
        await helper.upload_document(
            file_name="demo.txt",
            file_content=None,
            file_type="txt",
            pre_chunked_text=["chunk a"],
        )

    assert exc_info.value.stage == "metadata"
    assert "统计信息刷新失败" in str(exc_info.value)
    helper.vec_db.delete_documents.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_document_skips_rollback_when_refresh_fails_after_commit(
    stub_provider_manager_module,
) -> None:
    """If commit succeeds but session.refresh fails, do not roll back."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.kb = KnowledgeBase(
        kb_name="Test KB",
        description="",
        embedding_provider_id="emb",
    )
    helper.kb_db = MagicMock()
    helper.vec_db = AsyncMock()
    helper.kb_medias_dir = Path("/tmp/kb-medias-unused")
    helper.chunker = AsyncMock()
    helper.vec_db.insert_batch = AsyncMock()
    helper.vec_db.delete_documents = AsyncMock()

    session = _session_with_begin()
    session.refresh = AsyncMock(side_effect=RuntimeError("refresh failed"))
    helper.kb_db.get_db = _successful_get_db(session)

    with (
        patch.object(helper, "_ensure_vec_db", new=AsyncMock()),
        pytest.raises(KnowledgeBaseUploadError) as exc_info,
    ):
        await helper.upload_document(
            file_name="demo.txt",
            file_content=None,
            file_type="txt",
            pre_chunked_text=["chunk a"],
        )

    assert exc_info.value.stage == "metadata"
    assert "文档记录刷新失败" in str(exc_info.value)
    helper.vec_db.delete_documents.assert_not_awaited()


@pytest.mark.asyncio
async def test_cleanup_failed_upload_deletes_vectors_before_metadata(
    tmp_path: Path,
    stub_provider_manager_module,
) -> None:
    """Rollback should delete vectors first, then metadata rows, then media."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.vec_db = AsyncMock()
    helper.kb_db = MagicMock()
    helper.kb_medias_dir = tmp_path / "medias"
    helper.kb_medias_dir.mkdir()

    call_order: list[str] = []

    async def track_delete_documents(**kwargs):
        call_order.append("vectors")

    helper.vec_db.delete_documents = AsyncMock(side_effect=track_delete_documents)

    async def track_execute(*args, **kwargs):
        if "vectors" in call_order and "metadata" not in call_order:
            call_order.append("metadata")
        return None

    helper.kb_db.get_db = _successful_get_db(
        _session_with_begin(execute_side_effect=track_execute),
    )

    media = helper.kb_medias_dir / "doc-x" / "a.png"
    media.parent.mkdir()
    media.write_bytes(b"x")

    await helper._cleanup_failed_upload(doc_id="doc-x", media_paths=[media])

    assert call_order[0] == "vectors"
    assert "metadata" in call_order
    assert not media.exists()
    helper.vec_db.delete_documents.assert_awaited_once_with(
        metadata_filters={"kb_doc_id": "doc-x"},
    )


@pytest.mark.asyncio
async def test_cleanup_failed_upload_is_best_effort(
    tmp_path: Path,
    stub_provider_manager_module,
) -> None:
    """Rollback path failures must not raise; media cleanup still runs."""
    KBHelper = _import_kb_helper()

    helper = KBHelper.__new__(KBHelper)
    helper.kb_db = MagicMock()
    helper.vec_db = AsyncMock()
    helper.vec_db.delete_documents.side_effect = RuntimeError("vec delete failed")
    helper.kb_db.get_db = _failing_get_db()
    helper.kb_medias_dir = tmp_path / "medias"
    helper.kb_medias_dir.mkdir()

    media = helper.kb_medias_dir / "doc-x" / "a.png"
    media.parent.mkdir()
    media.write_bytes(b"x")

    # Should not raise
    await helper._cleanup_failed_upload(doc_id="doc-x", media_paths=[media])
    assert not media.exists()


@pytest.mark.asyncio
async def test_cleanup_failed_upload_real_vec_db_by_kb_doc_id(
    tmp_path: Path,
    stub_provider_manager_module,
) -> None:
    """Cleanup with a real vec_db removes chunks keyed by kb_doc_id."""
    KBHelper = _import_kb_helper()
    vec_db = await _make_real_vec_db(tmp_path, dim=4)
    vec_db.embedding_provider.get_embeddings_batch.return_value = [
        [0.1, 0.2, 0.3, 0.4],
        [0.5, 0.6, 0.7, 0.8],
    ]

    kb_doc_id = "upload-doc-cleanup"
    await vec_db.insert_batch(
        contents=["one", "two"],
        metadatas=[
            {"kb_id": "kb-1", "kb_doc_id": kb_doc_id, "chunk_index": 0},
            {"kb_id": "kb-1", "kb_doc_id": kb_doc_id, "chunk_index": 1},
        ],
        ids=["u1", "u2"],
    )
    assert await vec_db.count_documents(metadata_filter={"kb_doc_id": kb_doc_id}) == 2

    helper = KBHelper.__new__(KBHelper)
    helper.vec_db = vec_db
    helper.kb_db = MagicMock()
    helper.kb_medias_dir = tmp_path / "medias"
    helper.kb_medias_dir.mkdir()
    helper.kb_db.get_db = _successful_get_db(_session_with_begin())

    await helper._cleanup_failed_upload(doc_id=kb_doc_id, media_paths=[])
    assert await vec_db.count_documents(metadata_filter={"kb_doc_id": kb_doc_id}) == 0
    await vec_db.close()
