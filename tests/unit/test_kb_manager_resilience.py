"""
Unit tests for knowledge base manager resilience behavior.

Tests update helper swap behavior and vector database resource cleanup under
concurrent initialization and termination.
"""

import asyncio
import sys
import types
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture
def stub_provider_manager_module():
    """Stub provider manager module to avoid circular imports in unit tests."""
    original_module = sys.modules.get("astrbot.core.provider.manager")
    stub_module = types.ModuleType("astrbot.core.provider.manager")

    class ProviderManager: ...

    setattr(stub_module, "ProviderManager", ProviderManager)
    sys.modules["astrbot.core.provider.manager"] = stub_module

    try:
        yield
    finally:
        if original_module is not None:
            sys.modules["astrbot.core.provider.manager"] = original_module
        else:
            sys.modules.pop("astrbot.core.provider.manager", None)


@pytest.fixture
def mock_provider_manager():
    """Create a mock ProviderManager."""
    manager = MagicMock()
    manager.get_provider_by_id = AsyncMock()
    manager.acm = MagicMock()
    manager.acm.default_conf = {}
    return manager


@pytest.fixture
def mock_kb_db():
    """Create a mock KBSQLiteDatabase."""
    db = MagicMock()
    db.get_db = MagicMock()
    db.list_kbs = AsyncMock(return_value=[])
    db.get_kb_by_id = AsyncMock()
    return db


@pytest.fixture
def mock_knowledge_base():
    """Create a mock KnowledgeBase instance."""
    # Use lazy import to avoid circular import
    from astrbot.core.knowledge_base.models import KnowledgeBase

    kb = KnowledgeBase(
        kb_name="test_kb",
        description="Test knowledge base",
        emoji="📚",
        embedding_provider_id="test-embedding-provider",
        rerank_provider_id=None,
        chunk_size=512,
        chunk_overlap=50,
        top_k_dense=50,
        top_k_sparse=50,
        top_m_final=5,
    )
    return kb


@pytest.fixture
def mock_embedding_provider():
    """Create a mock EmbeddingProvider."""
    provider = MagicMock()
    provider.get_embeddings_batch = AsyncMock(return_value=[[0.1, 0.2, 0.3]])
    return provider


@pytest.mark.asyncio
async def test_update_kb_preserves_old_instance_when_reinit_fails(
    stub_provider_manager_module,
    mock_provider_manager,
    mock_kb_db,
    mock_knowledge_base,
    mock_embedding_provider,
):
    """
    Test that update_kb preserves the old KBHelper instance when
    re-initialization fails, ensuring the knowledge base remains available.
    """
    # Lazy import to avoid circular import
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager

    # Setup: create an existing KBHelper with working vec_db
    mock_provider_manager.get_provider_by_id.return_value = mock_embedding_provider

    # Create KBHelper using __new__ to avoid __init__ side effects
    old_helper = KBHelper.__new__(KBHelper)
    old_helper.kb = mock_knowledge_base
    mock_kb_db.get_kb_by_id.return_value = type(mock_knowledge_base)(
        **mock_knowledge_base.model_dump()
    )
    old_helper.prov_mgr = mock_provider_manager
    old_helper.kb_db = mock_kb_db
    old_helper.kb_root_dir = "/tmp/test_kb"
    old_helper.chunker = MagicMock()
    old_helper.init_error = None
    old_helper.vec_db = MagicMock()  # Simulate existing working vec_db
    old_helper.terminate = AsyncMock()

    # Create KBManager and inject the existing helper
    kb_mgr = KnowledgeBaseManager.__new__(KnowledgeBaseManager)
    kb_mgr.provider_manager = mock_provider_manager
    kb_mgr.kb_db = mock_kb_db
    kb_mgr.kb_insts = {mock_knowledge_base.kb_id: old_helper}
    kb_mgr.retrieval_manager = MagicMock()

    # Mock KBHelper creation to simulate initialization failure
    with patch.object(KBHelper, "initialize", new_callable=AsyncMock) as mock_init:
        observed = []

        async def fail_init():
            observed.append(old_helper.kb.chunk_separator)
            raise RuntimeError("Embedding provider unavailable")

        mock_init.side_effect = fail_init

        # Execute update_kb with a different embedding provider
        result = await kb_mgr.update_kb(
            kb_id=mock_knowledge_base.kb_id,
            kb_name="updated_kb",
            embedding_provider_id="new-embedding-provider",
            chunk_separator="---",
        )
        mock_init.assert_awaited_once()
        assert observed == [None]
        assert old_helper.kb.chunk_separator is None

        # Verify: the old helper should be returned, not a new one
        assert result is not None
        assert result is old_helper
        assert kb_mgr.kb_insts[mock_knowledge_base.kb_id] is old_helper

        # Verify: old helper's vec_db should still be available
        assert hasattr(result, "vec_db")
        assert result.vec_db is not None

        # Verify: failure does not replace the existing helper state
        assert result.init_error is None
        assert result.kb.kb_name == "test_kb"
        assert result.kb.embedding_provider_id == "test-embedding-provider"


@pytest.mark.asyncio
async def test_update_kb_switches_instance_only_after_new_reinit_success(
    stub_provider_manager_module,
    mock_provider_manager,
    mock_kb_db,
    mock_knowledge_base,
    mock_embedding_provider,
):
    """
    Test that update_kb only switches to the new KBHelper instance
    after the new instance successfully initializes.
    """
    # Lazy import to avoid circular import
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager

    # Setup: create an existing KBHelper
    mock_provider_manager.get_provider_by_id.return_value = mock_embedding_provider

    old_helper = KBHelper.__new__(KBHelper)
    old_helper.kb = mock_knowledge_base
    mock_kb_db.get_kb_by_id.return_value = type(mock_knowledge_base)(
        **mock_knowledge_base.model_dump()
    )
    old_helper.prov_mgr = mock_provider_manager
    old_helper.kb_db = mock_kb_db
    old_helper.kb_root_dir = "/tmp/test_kb"
    old_helper.chunker = MagicMock()
    old_helper.init_error = None
    old_helper.vec_db = MagicMock()
    old_helper.terminate = AsyncMock()

    kb_mgr = KnowledgeBaseManager.__new__(KnowledgeBaseManager)
    kb_mgr.provider_manager = mock_provider_manager
    kb_mgr.kb_db = mock_kb_db
    kb_mgr.kb_insts = {mock_knowledge_base.kb_id: old_helper}
    kb_mgr.retrieval_manager = MagicMock()

    # Mock session context for database operations
    mock_session = MagicMock()
    mock_session.add = MagicMock()
    mock_session.commit = AsyncMock()
    mock_session.refresh = AsyncMock()

    mock_db_context = MagicMock()
    mock_db_context.__aenter__ = AsyncMock(return_value=mock_session)
    mock_db_context.__aexit__ = AsyncMock()
    mock_kb_db.get_db.return_value = mock_db_context

    # Mock KBHelper.initialize to succeed
    with patch.object(KBHelper, "initialize", new_callable=AsyncMock) as mock_init:
        mock_init.return_value = None

        # Execute update_kb
        result = await kb_mgr.update_kb(
            kb_id=mock_knowledge_base.kb_id,
            kb_name="updated_kb",
            embedding_provider_id="new-embedding-provider",
        )

        # Verify: a new helper should be returned
        assert result is not None
        assert result is not old_helper
        assert result.init_error is None
        assert kb_mgr.kb_insts[mock_knowledge_base.kb_id] is result

        # Verify: old helper should be terminated
        old_helper.terminate.assert_called_once()


@pytest.fixture
def helper(
    stub_provider_manager_module,
    mock_kb_db,
    mock_knowledge_base,
    mock_provider_manager,
    mock_embedding_provider,
    tmp_path,
):
    from astrbot.core.knowledge_base.kb_helper import KBHelper

    mock_provider_manager.get_provider_by_id.return_value = mock_embedding_provider
    return KBHelper(
        mock_kb_db,
        mock_knowledge_base,
        mock_provider_manager,
        str(tmp_path),
        MagicMock(),
    )


@pytest.fixture
def vec_db_factory():
    def create(*, embedding_provider, rerank_provider, **paths):
        return MagicMock(
            embedding_provider=embedding_provider,
            rerank_provider=rerank_provider,
            initialize=AsyncMock(),
            close=AsyncMock(),
        )

    with patch(
        "astrbot.core.db.vec_db.faiss_impl.vec_db.FaissVecDB", side_effect=create
    ) as factory:
        yield factory


@pytest.mark.asyncio
async def test_failed_initialization_closes_candidate_without_installing_it(
    helper, vec_db_factory
):
    candidate = MagicMock(
        initialize=AsyncMock(side_effect=RuntimeError("initialization failed")),
        close=AsyncMock(),
    )
    vec_db_factory.side_effect = [candidate]
    with pytest.raises(RuntimeError, match="initialization failed"):
        await helper.initialize()
    candidate.close.assert_awaited_once()
    assert not hasattr(helper, "vec_db")
    await helper.terminate()


@pytest.mark.asyncio
async def test_ensure_vec_db_reuses_initialized_database(helper, vec_db_factory):
    helper.init_error = "Previous initialization failed"
    await helper.initialize()
    db = helper.vec_db
    assert helper.init_error is None
    assert await helper._ensure_vec_db() is db
    vec_db_factory.assert_called_once()
    db.initialize.assert_awaited_once()
    db.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_ensure_vec_db_preserves_init_error_when_provider_missing(helper):
    helper.init_error = "Previous initialization failed"
    helper.prov_mgr.get_provider_by_id.return_value = None
    with pytest.raises(ValueError, match="无法找到"):
        await helper.initialize()
    assert helper.init_error == "Previous initialization failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["initialize", "terminate"])
async def test_lifecycle_waits_for_in_progress_initialization(
    helper, vec_db_factory, operation
):
    started = asyncio.Event()
    release = asyncio.Event()

    async def initialize():
        started.set()
        await release.wait()

    create = vec_db_factory.side_effect

    def create_slow_db(**kwargs):
        db = create(**kwargs)
        db.initialize.side_effect = initialize
        return db

    vec_db_factory.side_effect = create_slow_db
    first = asyncio.create_task(helper._ensure_vec_db())
    await asyncio.wait_for(started.wait(), timeout=5)
    asyncio.get_running_loop().call_soon(release.set)
    if operation == "terminate":
        await helper.terminate()
        db = await first
        db.close.assert_awaited_once()
    else:
        db = await helper._ensure_vec_db()
        assert await first is db
    vec_db_factory.assert_called_once()
    db.initialize.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["embedding", "rerank"])
async def test_replacement_is_installed_before_old_database_closes(
    helper, vec_db_factory, mock_embedding_provider, provider
):
    await helper.initialize()
    old = helper.vec_db
    replacement_provider = MagicMock()
    if provider == "embedding":
        helper.prov_mgr.get_provider_by_id.return_value = replacement_provider
    else:
        helper.kb.rerank_provider_id = "rerank"
        helper.prov_mgr.get_provider_by_id.side_effect = {
            helper.kb.embedding_provider_id: mock_embedding_provider,
            "rerank": replacement_provider,
        }.get

    async def close_old():
        assert helper.vec_db is not old
        helper.vec_db.initialize.assert_awaited_once()

    old.close.side_effect = close_old
    await helper.initialize()
    new = helper.vec_db
    assert getattr(new, f"{provider}_provider") is replacement_provider
    assert await helper._ensure_vec_db() is new
    old.close.assert_awaited_once()
    new.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_failed_replacement_closes_candidate_and_preserves_old_database(
    helper, vec_db_factory, mock_embedding_provider, error
):
    await helper.initialize()
    old = helper.vec_db
    helper.prov_mgr.get_provider_by_id.return_value = MagicMock()
    candidate = MagicMock(initialize=AsyncMock(side_effect=error), close=AsyncMock())
    vec_db_factory.side_effect = [candidate]
    with pytest.raises(error):
        await helper.initialize()
    candidate.close.assert_awaited_once()
    assert helper.vec_db is old
    helper.prov_mgr.get_provider_by_id.return_value = mock_embedding_provider
    assert await helper._ensure_vec_db() is old
    old.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_terminate_is_safe_before_and_after_initialization(
    helper, vec_db_factory
):
    await helper.terminate()
    await helper.initialize()
    old = helper.vec_db
    await asyncio.gather(helper.terminate(), helper.terminate())
    old.close.assert_awaited_once()
    await helper.initialize()
    new = helper.vec_db
    assert new is not old
    await helper.terminate()
    new.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["lookup", "rerank"])
async def test_rerank_failures_do_not_log_credentials(helper, failure, caplog):
    from astrbot.core.knowledge_base.retrieval.manager import RetrievalManager
    from astrbot.core.knowledge_base.retrieval.rank_fusion import RankFusion
    from astrbot.core.knowledge_base.retrieval.sparse_retriever import SparseRetriever
    from astrbot.core.provider.sources.xinference_rerank_source import (
        XinferenceRerankProvider,
    )

    kb, db = helper.kb, helper.kb_db
    kb.rerank_provider_id = "reranker"
    helper.vec_db = AsyncMock()
    helper.vec_db.retrieve.return_value = []
    helper.vec_db.document_storage.search_sparse.return_value = [
        {
            "doc_id": "chunk",
            "text": "apple",
            "metadata": '{"kb_doc_id":"doc","chunk_index":0}',
            "score": -1.0,
        }
    ]
    db.get_documents_with_metadata_batch = AsyncMock(
        return_value={
            "doc": {"document": MagicMock(doc_name="fruit"), "knowledge_base": kb}
        }
    )
    error = RuntimeError(
        'HTTP 500: {"token": "private-token"} rejected Bearer test=private-suffix'
    )
    lookup = helper.prov_mgr.get_provider_by_id
    if failure == "lookup":
        lookup.side_effect = error
    else:
        provider = XinferenceRerankProvider.__new__(XinferenceRerankProvider)
        provider.model = AsyncMock()
        provider.model.rerank.side_effect = error
        lookup.return_value = provider

    manager = RetrievalManager(SparseRetriever(db), RankFusion(db), db)
    results = await manager.retrieve("apple", [kb.kb_id], {kb.kb_id: helper})
    assert results[0].content == "apple"
    assert "RuntimeError" in caplog.text
    if failure == "rerank":
        assert "HTTP 500" in caplog.text
    assert "private-token" not in caplog.text
    assert "private-suffix" not in caplog.text
    assert "Traceback" not in caplog.text


@pytest.mark.asyncio
async def test_separator_updates_keep_active_store_and_publish_only_after_commit(
    tmp_path, stub_provider_manager_module, mock_knowledge_base, mock_provider_manager
):
    from sqlalchemy.exc import IntegrityError

    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager
    from astrbot.core.knowledge_base.models import KnowledgeBase

    db = KBSQLiteDatabase(str(tmp_path / "kb.db"))
    try:
        await db.initialize()
        async with db.get_db() as session:
            session.add(mock_knowledge_base)
            session.add(KnowledgeBase(kb_name="taken"))
            await session.commit()

        helper = KBHelper(
            db, mock_knowledge_base, mock_provider_manager, str(tmp_path), MagicMock()
        )
        store = helper.vec_db = AsyncMock()
        manager = KnowledgeBaseManager(mock_provider_manager)
        manager.kb_db = db
        key = mock_knowledge_base.kb_id
        manager.kb_insts[key] = helper

        with pytest.raises(IntegrityError):
            await manager.update_kb(key, "taken", chunk_separator="rejected")
        assert helper.kb.chunk_separator is None
        assert await manager.update_kb(key, "test_kb", chunk_separator="---") is helper
        assert (await db.get_kb_by_id(key)).chunk_separator == "---"
        assert helper.kb.chunk_separator == "---"
        assert mock_knowledge_base.chunk_separator is None
        await manager.update_kb(key, "test_kb", chunk_separator="")
        assert (await db.get_kb_by_id(key)).chunk_separator is None
        assert helper.vec_db is store
        store.close.assert_not_awaited()
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "first_name",
        "first_payload",
        "second_name",
        "second_payload",
        "expected_reads",
    ),
    [
        (
            "rename",
            {"kb_name": "second"},
            "separator",
            {"chunk_separator": "---"},
            [("rename", "first", None), ("separator", "second", None)],
        ),
        (
            "separator",
            {"chunk_separator": "---"},
            "rename",
            {"kb_name": "second"},
            [("separator", "first", None), ("rename", "first", "---")],
        ),
    ],
)
async def test_concurrent_rename_and_separator_update_publish_consistent_state(
    tmp_path,
    stub_provider_manager_module,
    mock_provider_manager,
    first_name,
    first_payload,
    second_name,
    second_payload,
    expected_reads,
):
    from astrbot.core.exceptions import KnowledgeBaseUploadError
    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import CHUNKER, KnowledgeBaseManager
    from astrbot.core.knowledge_base.models import KnowledgeBase
    from astrbot.dashboard.services.knowledge_base_service import (
        KnowledgeBaseService,
    )

    db = KBSQLiteDatabase(str(tmp_path / "kb.db"))
    try:
        await db.initialize()
        kb = KnowledgeBase(kb_name="first", embedding_provider_id="emb")
        async with db.get_db() as session:
            session.add(kb)
            await session.commit()

        manager = KnowledgeBaseManager(mock_provider_manager)
        manager.kb_db = db
        key = kb.kb_id
        helper = KBHelper(db, kb, mock_provider_manager, str(tmp_path), CHUNKER)
        manager.kb_insts[key] = helper
        service = KnowledgeBaseService(types.SimpleNamespace(kb_manager=manager))

        original_read = db.get_kb_by_id
        original_get_lock = manager._get_update_lock
        loaded = asyncio.Event()
        release = asyncio.Event()
        second_at_lock = asyncio.Event()
        reads = []

        async def delayed_read(kb_id: str):
            row = await original_read(kb_id)
            task_name = asyncio.current_task().get_name()
            reads.append((task_name, row.kb_name, row.chunk_separator))
            if task_name == first_name:
                loaded.set()
                await release.wait()
            return row

        def tracked_get_lock(kb_id: str):
            lock = original_get_lock(kb_id)
            if asyncio.current_task().get_name() == second_name:
                second_at_lock.set()
            return lock

        with (
            patch.object(db, "get_kb_by_id", new=delayed_read),
            patch.object(manager, "_get_update_lock", side_effect=tracked_get_lock),
        ):
            first_task = asyncio.create_task(
                service.update_kb({"kb_id": key, **first_payload}),
                name=first_name,
            )
            second_task = None
            try:
                await asyncio.wait_for(loaded.wait(), timeout=5)
                second_task = asyncio.create_task(
                    service.update_kb({"kb_id": key, **second_payload}),
                    name=second_name,
                )
                await asyncio.wait_for(second_at_lock.wait(), timeout=5)
                await asyncio.sleep(0)
                assert not second_task.done()
                assert reads == [expected_reads[0]]
            finally:
                release.set()
                await first_task
                if second_task is not None:
                    await second_task

        stored = await original_read(key)
        live = await service.get_kb(key)
        assert (stored.kb_name, stored.chunk_separator) == ("second", "---")
        assert reads == expected_reads
        assert (live["kb_name"], live["chunk_separator"]) == ("second", "---")
        assert (helper.kb.kb_name, helper.kb.chunk_separator) == ("second", "---")

        helper.vec_db = AsyncMock()
        helper.vec_db.insert_batch.side_effect = RuntimeError("stop before storage")
        with (
            patch.object(helper, "_ensure_vec_db", new=AsyncMock()),
            patch.object(helper, "_cleanup_failed_upload", new=AsyncMock()),
            pytest.raises(KnowledgeBaseUploadError) as exc_info,
        ):
            await helper.upload_document("notes.txt", b"alpha---beta", "txt")
        assert exc_info.value.stage == "storage"
        assert helper.vec_db.insert_batch.await_args.kwargs["contents"] == [
            "alpha",
            "beta",
        ]
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_refresh_kb_does_not_overwrite_concurrent_separator_update(
    tmp_path, stub_provider_manager_module, mock_provider_manager
):
    from sqlalchemy import text

    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import CHUNKER, KnowledgeBaseManager
    from astrbot.core.knowledge_base.models import KnowledgeBase
    from astrbot.dashboard.services.knowledge_base_service import (
        KnowledgeBaseService,
    )

    db = KBSQLiteDatabase(str(tmp_path / "kb.db"))
    try:
        await db.initialize()
        kb = KnowledgeBase(kb_name="Docs", embedding_provider_id="emb")
        async with db.get_db() as session:
            session.add(kb)
            await session.commit()

        manager = KnowledgeBaseManager(mock_provider_manager)
        manager.kb_db = db
        helper = KBHelper(db, kb, mock_provider_manager, str(tmp_path), CHUNKER)
        manager.kb_insts[kb.kb_id] = helper
        service = KnowledgeBaseService(types.SimpleNamespace(kb_manager=manager))

        original_read = db.get_kb_by_id
        loaded = asyncio.Event()
        release = asyncio.Event()

        async def delayed_read(kb_id: str):
            row = await original_read(kb_id)
            if asyncio.current_task().get_name() == "refresh":
                loaded.set()
                await release.wait()
            return row

        with patch.object(db, "get_kb_by_id", new=delayed_read):
            refresh_task = asyncio.create_task(helper.refresh_kb(), name="refresh")
            try:
                await asyncio.wait_for(loaded.wait(), timeout=5)
                await service.update_kb({"kb_id": kb.kb_id, "chunk_separator": "---"})
            finally:
                release.set()
                await refresh_task

        stored = await original_read(kb.kb_id)
        live = await service.get_kb(kb.kb_id)
        assert stored.chunk_separator == "---"
        assert live["chunk_separator"] == "---"
        assert helper.kb.chunk_separator == "---"

        async with db.engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE knowledge_bases SET doc_count=2, chunk_count=5 "
                    "WHERE kb_id=:kb_id"
                ),
                {"kb_id": kb.kb_id},
            )
        await helper.refresh_kb()
        assert (helper.kb.doc_count, helper.kb.chunk_count) == (2, 5)
        assert helper.kb.chunk_separator == "---"
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_delete_kb_waits_for_inflight_update(
    tmp_path, stub_provider_manager_module, mock_provider_manager
):
    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import CHUNKER, KnowledgeBaseManager
    from astrbot.core.knowledge_base.models import KnowledgeBase

    db = KBSQLiteDatabase(str(tmp_path / "kb.db"))
    try:
        await db.initialize()
        kb = KnowledgeBase(kb_name="first", embedding_provider_id="emb")
        async with db.get_db() as session:
            session.add(kb)
            await session.commit()

        manager = KnowledgeBaseManager(mock_provider_manager)
        manager.kb_db = db
        key = kb.kb_id
        helper = KBHelper(db, kb, mock_provider_manager, str(tmp_path), CHUNKER)
        store = helper.vec_db = AsyncMock()
        manager.kb_insts[key] = helper

        original_read = db.get_kb_by_id
        original_get_lock = manager._get_update_lock
        loaded = asyncio.Event()
        release = asyncio.Event()
        delete_at_lock = asyncio.Event()

        async def delayed_read(kb_id: str):
            row = await original_read(kb_id)
            if asyncio.current_task().get_name() == "update":
                loaded.set()
                await release.wait()
            return row

        def tracked_get_lock(kb_id: str):
            lock = original_get_lock(kb_id)
            if asyncio.current_task().get_name() == "delete":
                delete_at_lock.set()
            return lock

        with (
            patch.object(db, "get_kb_by_id", new=delayed_read),
            patch.object(manager, "_get_update_lock", side_effect=tracked_get_lock),
        ):
            update_task = asyncio.create_task(
                manager.update_kb(key, "second"), name="update"
            )
            delete_task = None
            try:
                await asyncio.wait_for(loaded.wait(), timeout=5)
                delete_task = asyncio.create_task(manager.delete_kb(key), name="delete")
                await asyncio.wait_for(delete_at_lock.wait(), timeout=5)
                await asyncio.sleep(0)
                assert not delete_task.done()
            finally:
                release.set()
                await update_task
                if delete_task is not None:
                    await delete_task

        assert await original_read(key) is None
        assert key not in manager.kb_insts
        store.close.assert_awaited_once()
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_update_kb_preserves_omitted_rerank_and_clears_explicit_none(
    tmp_path, stub_provider_manager_module, mock_provider_manager
):
    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager
    from astrbot.core.knowledge_base.models import KnowledgeBase

    db = KBSQLiteDatabase(str(tmp_path / "kb.db"))
    try:
        await db.initialize()
        kb = KnowledgeBase(
            kb_name="Docs",
            embedding_provider_id="emb",
            rerank_provider_id="rerank-1",
        )
        async with db.get_db() as session:
            session.add(kb)
            await session.commit()

        helper = KBHelper(db, kb, mock_provider_manager, str(tmp_path), MagicMock())
        store = helper.vec_db = AsyncMock()
        manager = KnowledgeBaseManager(mock_provider_manager)
        manager.kb_db = db
        manager.kb_insts[kb.kb_id] = helper

        await manager.update_kb(kb.kb_id, kb_name="Renamed")
        assert (helper.kb.kb_name, helper.kb.rerank_provider_id) == (
            "Renamed",
            "rerank-1",
        )
        stored = await db.get_kb_by_id(kb.kb_id)
        assert stored.rerank_provider_id == "rerank-1"

        with (
            patch("astrbot.core.knowledge_base.kb_mgr.FILES_PATH", str(tmp_path)),
            patch.object(KBHelper, "initialize", new=AsyncMock()),
        ):
            new_helper = await manager.update_kb(kb.kb_id, rerank_provider_id=None)
        assert new_helper is not None and new_helper is not helper
        assert new_helper.kb.rerank_provider_id is None
        assert (await db.get_kb_by_id(kb.kb_id)).rerank_provider_id is None
        store.close.assert_awaited_once()
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_service_partial_update_preserves_all_other_settings(
    tmp_path, stub_provider_manager_module, mock_provider_manager
):
    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.kb_helper import KBHelper
    from astrbot.core.knowledge_base.kb_mgr import CHUNKER, KnowledgeBaseManager
    from astrbot.core.knowledge_base.models import KnowledgeBase
    from astrbot.dashboard.services.knowledge_base_service import (
        KnowledgeBaseService,
    )

    db = KBSQLiteDatabase(str(tmp_path / "kb.db"))
    try:
        await db.initialize()
        kb = KnowledgeBase(
            kb_name="Docs",
            description="desc",
            emoji="book",
            embedding_provider_id="emb",
            rerank_provider_id=None,
            chunk_size=900,
            chunk_overlap=80,
            chunk_separator="---",
            top_k_dense=20,
            top_k_sparse=30,
            top_m_final=7,
        )
        async with db.get_db() as session:
            session.add(kb)
            await session.commit()

        manager = KnowledgeBaseManager(mock_provider_manager)
        manager.kb_db = db
        helper = KBHelper(db, kb, mock_provider_manager, str(tmp_path), CHUNKER)
        store = helper.vec_db = AsyncMock()
        manager.kb_insts[kb.kb_id] = helper
        service = KnowledgeBaseService(types.SimpleNamespace(kb_manager=manager))

        await service.update_kb({"kb_id": kb.kb_id, "chunk_size": 1024})

        stored = await db.get_kb_by_id(kb.kb_id)
        expected = {
            "kb_name": "Docs",
            "description": "desc",
            "emoji": "book",
            "embedding_provider_id": "emb",
            "rerank_provider_id": None,
            "chunk_overlap": 80,
            "chunk_separator": "---",
            "top_k_dense": 20,
            "top_k_sparse": 30,
            "top_m_final": 7,
        }
        assert stored.chunk_size == 1024
        assert helper.kb is manager.kb_insts[kb.kb_id].kb
        assert helper.kb.chunk_size == 1024
        for field, value in expected.items():
            assert getattr(stored, field) == value
            assert getattr(helper.kb, field) == value
        assert helper.vec_db is store
        store.close.assert_not_awaited()
    finally:
        await db.engine.dispose()
