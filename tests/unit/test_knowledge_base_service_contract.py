import asyncio
import hashlib
import json
import sqlite3
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import Request
from pydantic import ValidationError
from sqlalchemy import event, text
from sqlalchemy.exc import DatabaseError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from astrbot.core.backup import (
    BACKUP_MANIFEST_VERSION,
    AstrBotExporter,
    AstrBotImporter,
)
from astrbot.core.config.default import VERSION
from astrbot.core.knowledge_base.models import KnowledgeBase
from astrbot.core.provider.provider import EmbeddingProvider
from astrbot.dashboard.api.knowledge_bases import (
    list_knowledge_bases,
)
from astrbot.dashboard.api.multipart import MultiDict
from astrbot.dashboard.schemas import (
    KnowledgeBaseRequest,
)
from astrbot.dashboard.services.knowledge_base_service import (
    KnowledgeBaseService,
    KnowledgeBaseServiceError,
)


class FakeEmbeddingProvider(EmbeddingProvider):
    def __init__(self):
        super().__init__({}, {})

    async def get_embedding(self, text: str) -> list[float]:
        return [0.1, 0.2]

    async def get_embeddings(self, text: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in text]

    def get_dim(self) -> int:
        return 2


def make_service(kb_manager) -> KnowledgeBaseService:
    return KnowledgeBaseService(SimpleNamespace(kb_manager=kb_manager))


def make_kb(kb_id: str, kb_name: str):
    return SimpleNamespace(
        kb_id=kb_id,
        kb_name=kb_name,
        description="description",
        emoji="book",
        embedding_provider_id="embedding-1",
        rerank_provider_id="rerank-1",
        chunk_size=512,
        chunk_overlap=50,
        top_k_dense=50,
        top_k_sparse=50,
        top_m_final=5,
        dense_weight=0.8,
        model_dump=lambda: {"kb_id": kb_id, "kb_name": kb_name},
    )


def make_request(query_string: bytes) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/knowledge-bases",
            "query_string": query_string,
            "headers": [],
        }
    )


@pytest.mark.asyncio
async def test_list_kbs_applies_pagination():
    kb_manager = MagicMock()
    kb_manager.list_kbs = AsyncMock(
        return_value=[
            make_kb("kb-1", "one"),
            make_kb("kb-2", "two"),
            make_kb("kb-3", "three"),
        ]
    )
    kb_manager.get_kb = AsyncMock(
        side_effect=lambda kb_id: SimpleNamespace(init_error=None)
    )
    service = make_service(kb_manager)

    result = await service.list_kbs(page=2, page_size=2)

    assert result == {
        "items": [{"kb_id": "kb-3", "kb_name": "three"}],
        "page": 2,
        "page_size": 2,
        "total": 3,
    }


@pytest.mark.asyncio
async def test_list_route_uses_default_page_size_without_query_params():
    service = MagicMock()
    service.list_kbs = AsyncMock(return_value={"items": [], "total": 0})

    response = await list_knowledge_bases(
        make_request(b""),
        _auth=object(),
        service=service,
    )

    assert response["status"] == "ok"
    service.list_kbs.assert_awaited_once_with(page=1, page_size=20)


@pytest.mark.asyncio
async def test_list_route_uses_default_page_size_when_page_is_explicit():
    service = MagicMock()
    service.list_kbs = AsyncMock(return_value={"items": [], "total": 0})

    response = await list_knowledge_bases(
        make_request(b"page=2"),
        _auth=object(),
        service=service,
    )

    assert response["status"] == "ok"
    service.list_kbs.assert_awaited_once_with(page=2, page_size=20)


@pytest.mark.asyncio
async def test_create_kb_accepts_legacy_name_field():
    kb = make_kb("kb-1", "From Name")
    kb_manager = MagicMock()
    kb_manager.provider_manager.get_provider_by_id = AsyncMock(
        return_value=FakeEmbeddingProvider()
    )
    kb_manager.create_kb = AsyncMock(return_value=SimpleNamespace(kb=kb))
    service = make_service(kb_manager)

    result, message = await service.create_kb(
        {
            "name": "From Name",
            "embedding_provider_id": "embedding-1",
            "top_k_dense": 12,
            "top_k_sparse": 8,
            "top_m_final": 3,
            "dense_weight": 0.0,
        }
    )

    assert message == "创建知识库成功"
    assert result == {"kb_id": "kb-1", "kb_name": "From Name"}
    kb_manager.create_kb.assert_awaited_once_with(
        kb_name="From Name",
        description=None,
        emoji=None,
        embedding_provider_id="embedding-1",
        rerank_provider_id=None,
        chunk_size=None,
        chunk_overlap=None,
        top_k_dense=12,
        top_k_sparse=8,
        top_m_final=3,
        dense_weight=0.0,
    )


@pytest.mark.asyncio
async def test_update_kb_preserves_omitted_fields(kb_service):
    manager = kb_service.get_kb_manager()
    helper = await manager.create_kb(
        kb_name="Docs",
        description="description",
        emoji="book",
        embedding_provider_id="embedding-1",
        rerank_provider_id="rerank-1",
        chunk_overlap=0,
        top_k_dense=42,
        top_k_sparse=43,
        top_m_final=7,
        dense_weight=0.8,
    )
    kb_id = helper.kb.kb_id
    before = await manager.kb_db.get_kb_by_id(kb_id)
    expected = before.model_dump(exclude={"updated_at"})
    expected["chunk_size"] = 1024
    result, _ = await kb_service.update_kb({"kb_id": kb_id, "chunk_size": 1024})
    stored = await manager.kb_db.get_kb_by_id(kb_id)
    assert {key: result[key] for key in expected} == expected
    assert stored.model_dump(exclude={"updated_at"}) == expected


@pytest.mark.asyncio
async def test_overlapping_partial_updates_keep_both_changes(docs_kb, kb_service):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    await asyncio.gather(
        kb_service.update_kb({"kb_id": kb_id, "dense_weight": 0.0}),
        manager.update_kb(kb_id, "Docs", chunk_size=1024),
    )
    stored = await manager.kb_db.get_kb_by_id(kb_id)
    for kb in (helper.kb, stored):
        assert (kb.dense_weight, kb.chunk_size) == (0.0, 1024)


@pytest.mark.asyncio
async def test_update_kb_allows_explicit_rerank_provider_clear(kb_service):
    manager = kb_service.get_kb_manager()
    helper = await manager.create_kb(
        "Docs", embedding_provider_id="embedding-1", rerank_provider_id="rerank-1"
    )
    kb_id = helper.kb.kb_id
    result, _ = await kb_service.update_kb({"kb_id": kb_id, "rerank_provider_id": None})
    assert result["rerank_provider_id"] is None
    assert (await manager.kb_db.get_kb_by_id(kb_id)).rerank_provider_id is None
    assert (await manager.get_kb(kb_id)).vec_db.rerank_provider is None


def test_knowledge_base_schemas_match_service_contract():
    create_payload = KnowledgeBaseRequest(
        kb_name="Docs",
        name="Legacy",
        emoji="book",
        top_k_dense=12,
        top_k_sparse=8,
        top_m_final=3,
        kb_id="body-kb-id",
    ).canonical_payload()
    assert create_payload == {
        "kb_name": "Docs",
        "emoji": "book",
        "top_k_dense": 12,
        "top_k_sparse": 8,
        "top_m_final": 3,
    }
    assert "kb_id" not in create_payload


def test_knowledge_base_request_preserves_explicit_null_updates():
    payload = KnowledgeBaseRequest(
        rerank_provider_id=None, dense_weight=None
    ).canonical_payload()

    assert payload == {"rerank_provider_id": None, "dense_weight": None}


def test_knowledge_base_request_omits_unset_none_fields():
    payload = KnowledgeBaseRequest(kb_name="Docs").canonical_payload()

    assert payload == {"kb_name": "Docs"}


def test_knowledge_base_request_uses_legacy_name_as_input_alias():
    payload = KnowledgeBaseRequest(name="Legacy Name").canonical_payload()

    assert payload == {"kb_name": "Legacy Name"}


@pytest_asyncio.fixture
async def kb_service(tmp_path, monkeypatch):
    from astrbot.core.knowledge_base import kb_mgr

    monkeypatch.setattr(kb_mgr, "DB_PATH", tmp_path / "kb.db")
    monkeypatch.setattr(kb_mgr, "FILES_PATH", str(tmp_path))
    providers = SimpleNamespace(
        get_provider_by_id=AsyncMock(return_value=FakeEmbeddingProvider())
    )
    manager = kb_mgr.KnowledgeBaseManager(providers)
    try:
        await manager.initialize()
        yield make_service(manager)
    finally:
        await manager.terminate()


@pytest_asyncio.fixture
async def docs_kb(kb_service):
    manager = kb_service.get_kb_manager()
    return manager, await manager.create_kb("Docs", embedding_provider_id="embedding-1")


@pytest.mark.asyncio
async def test_dense_weight_preserves_zero_and_can_revert_to_inheritance(kb_service):
    kb, _ = await kb_service.create_kb(
        {"name": "Docs", "embedding_provider_id": "embedding-1", "dense_weight": 1}
    )
    kb_id = kb["kb_id"]
    assert kb["dense_weight"] == 1.0
    await kb_service.update_kb({"kb_id": kb_id, "dense_weight": 0})
    await kb_service.update_kb({"kb_id": kb_id, "chunk_size": 1024})
    assert (await kb_service.get_kb(kb_id))["dense_weight"] == 0.0
    stored = await kb_service.get_kb_manager().kb_db.get_kb_by_id(kb_id)
    assert stored.dense_weight == 0.0

    await kb_service.update_kb({"kb_id": kb_id, "dense_weight": None})
    page = await kb_service.list_kbs(page=1, page_size=10)
    assert page["items"][0]["dense_weight"] is None
    stored = await kb_service.get_kb_manager().kb_db.get_kb_by_id(kb_id)
    assert stored.dense_weight is None


@pytest.mark.asyncio
async def test_save_during_import_keeps_the_index_after_another_write_and_restart(
    docs_kb, kb_service
):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id

    async def save_during_upload(stage, current, total):
        if stage == "chunking" and current == total:
            await kb_service.update_kb({"kb_id": kb_id, "dense_weight": 0.25})
            with pytest.raises(ValueError, match="write in progress"):
                await manager.update_kb(kb_id, "Docs", embedding_provider_id="another")
            with pytest.raises(ValueError, match="write in progress"):
                await manager.delete_kb(kb_id)

    await helper.upload_document(
        "a.txt",
        None,
        "txt",
        pre_chunked_text=["first"],
        progress_callback=save_during_upload,
    )
    active = await manager.get_kb(kb_id)
    assert (active.kb.dense_weight, active.kb.doc_count) == (0.25, 1)
    await active.upload_document("b.txt", None, "txt", pre_chunked_text=["second"])
    await manager.terminate()
    await manager.initialize()
    reloaded = await manager.get_kb(kb_id)
    assert (reloaded.kb.dense_weight, reloaded.kb.chunk_count) == (0.25, 2)
    results = await reloaded.vec_db.retrieve("first")
    assert {hit.data["text"] for hit in results} == {"first", "second"}


@pytest.mark.asyncio
async def test_same_provider_id_recovers_after_reload_and_unavailable_startup(
    docs_kb, kb_service
):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    await helper.upload_document("a.txt", None, "txt", pre_chunked_text=["orchid"])
    provider = manager.provider_manager.get_provider_by_id
    store = helper.vec_db
    await manager.update_kb(kb_id, dense_weight=0.6)
    assert helper.vec_db is store

    provider.return_value = FakeEmbeddingProvider()
    provider.reset_mock()
    await kb_service.update_kb({"kb_id": kb_id, "dense_weight": 0})
    provider.assert_not_awaited()
    await manager.retrieve("orchid", ["Docs"])
    assert helper.vec_db is store
    await kb_service.update_kb({"kb_id": kb_id, "chunk_size": 640})
    assert (
        await manager.get_kb(kb_id)
    ).vec_db.embedding_provider is provider.return_value

    provider.return_value = None
    # The store still holds the old provider. Its failure must leave FTS available.
    with patch.object(
        helper.vec_db.embedding_provider,
        "get_embedding",
        side_effect=RuntimeError("provider offline"),
    ):
        result = await manager.retrieve("orchid", ["Docs"])
        assert [r["content"] for r in result["results"]] == ["orchid"]
        assert await manager.retrieve("unrelated", ["Docs"]) is None

    await manager.terminate()
    await manager.initialize()
    assert (await manager.get_kb(kb_id)).init_error
    provider.return_value = FakeEmbeddingProvider()
    provider.reset_mock()
    await kb_service.update_kb({"kb_id": kb_id, "dense_weight": None})
    provider.assert_not_awaited()
    assert (await manager.get_kb(kb_id)).init_error
    with pytest.raises(ValueError, match="所有请求的知识库均不可用"):
        await manager.retrieve("unrelated", ["Docs"])
    await kb_service.update_kb({"kb_id": kb_id, "embedding_provider_id": "embedding-1"})
    result = await manager.retrieve("unrelated", ["Docs"])
    assert [r["content"] for r in result["results"]] == ["orchid"]
    assert (await manager.get_kb(kb_id)).init_error is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_invalidation", [False, True])
async def test_retry_after_rejected_commit_persists_the_requested_value(
    docs_kb, kb_service, failed_invalidation, monkeypatch
):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    rejected = False

    def reject_once(action, statement, *_):
        nonlocal rejected
        if (
            not rejected
            and action == sqlite3.SQLITE_TRANSACTION
            and statement == "COMMIT"
        ):
            rejected = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @event.listens_for(manager.kb_db.engine.sync_engine, "checkout")
    def authorize(connection, *_):
        if not rejected:
            connection.run_async(lambda db: db.set_authorizer(reject_once))

    if failed_invalidation:
        monkeypatch.setattr(
            AsyncSession, "invalidate", AsyncMock(side_effect=OSError("cleanup failed"))
        )
    with pytest.raises(DatabaseError, match="not authorized"):
        await kb_service.update_kb({"kb_id": kb_id, "top_m_final": 16})

    with closing(sqlite3.connect(manager.kb_db.db_path, timeout=0)) as db:
        db.execute("BEGIN IMMEDIATE")
        db.rollback()

    # Saving the original value must not turn a retry into a false no-op.
    await kb_service.update_kb({"kb_id": kb_id, "top_m_final": 5})
    result, _ = await kb_service.update_kb({"kb_id": kb_id, "top_m_final": 16})
    with closing(sqlite3.connect(manager.kb_db.db_path)) as db:
        stored = db.execute(
            "SELECT top_m_final FROM knowledge_bases WHERE kb_id = ?", (kb_id,)
        ).fetchone()
    assert result["top_m_final"] == helper.kb.top_m_final == stored[0] == 16


@pytest.mark.asyncio
async def test_repeated_uncertain_renames_resolve_by_persisted_name(docs_kb):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    commit = AsyncSession.commit
    read = manager.kb_db.get_kb_by_id

    async def lose_acknowledgement(session):
        nonlocal verifying
        if name == "Blue":
            await commit(session)
        verifying = True
        raise OSError("confirmation lost")

    async def read_before_save(key):
        if verifying:
            raise OSError("metadata unavailable")
        return await read(key)

    with (
        patch.object(AsyncSession, "commit", lose_acknowledgement),
        patch.object(manager.kb_db, "get_kb_by_id", read_before_save),
    ):
        for name, weight in (("Blue", 0.41), ("Copper", 0.72)):
            verifying = False
            with pytest.raises(ValueError, match="status unknown"):
                await manager.update_kb(kb_id, kb_name=name, dense_weight=weight)

    assert await manager.get_kb_by_name("Blue") is helper
    assert helper.kb.dense_weight == (await read(kb_id)).dense_weight == 0.41
    assert await manager.get_kb_by_name("Docs") is None
    assert await manager.get_kb_by_name("Copper") is None


@pytest.mark.asyncio
async def test_unconfirmed_provider_switch_blocks_writes_until_resave(docs_kb):
    manager, old = docs_kb
    kb_id = old.kb.kb_id
    commit = AsyncSession.commit
    read = manager.kb_db.get_kb_by_id
    committed = False

    async def lose_acknowledgement(session):
        nonlocal committed
        await commit(session)
        committed = True
        raise OSError("confirmation lost")

    async def unavailable_after_commit(key):
        if committed:
            raise OSError("metadata unavailable")
        return await read(key)

    provider = FakeEmbeddingProvider()
    manager.provider_manager.get_provider_by_id.return_value = provider
    with (
        patch.object(AsyncSession, "commit", lose_acknowledgement),
        patch.object(manager.kb_db, "get_kb_by_id", unavailable_after_commit),
        pytest.raises(ValueError, match="status unknown"),
    ):
        await manager.update_kb(
            kb_id, kb_name="Moved", embedding_provider_id="embedding-2"
        )

    assert (await read(kb_id)).embedding_provider_id == "embedding-2"
    assert await manager.get_kb_by_name("Moved") is old
    assert await manager.get_kb_by_name("Docs") is None
    with pytest.raises(ValueError, match="retry"):
        await old.upload_document("late.txt", None, "txt", pre_chunked_text=["late"])
    restored = await manager.update_kb(kb_id, embedding_provider_id=None)
    assert restored.kb.embedding_provider_id == "embedding-2"
    assert restored.vec_db.embedding_provider is provider
    assert not old.storage_open


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True])
async def test_cancelled_save_publishes_committed_settings(
    docs_kb, monkeypatch, switch
):
    manager, original = docs_kb
    kb_id = original.kb.kb_id
    updates = {"dense_weight": 0.25}
    if switch:
        updates["embedding_provider_id"] = "embedding-2"

    # Hold the acknowledgement after SQLite has already committed the update.
    committed, resume = asyncio.Event(), asyncio.Event()
    commit = AsyncSession.commit

    async def delayed_commit(session):
        await commit(session)
        committed.set()
        await resume.wait()

    monkeypatch.setattr(AsyncSession, "commit", delayed_commit)
    async with asyncio.timeout(10):
        saving = asyncio.create_task(manager.update_kb(kb_id, **updates))
        try:
            await committed.wait()
            for _ in range(2):
                saving.cancel()
                await asyncio.sleep(0)
                assert not saving.done()
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await saving

    active = await manager.get_kb(kb_id)
    stored = await manager.kb_db.get_kb_by_id(kb_id)
    assert (active is not original) == switch
    assert active.kb.dense_weight == stored.dense_weight == 0.25
    expected_provider = "embedding-2" if switch else "embedding-1"
    assert (
        active.kb.embedding_provider_id
        == stored.embedding_provider_id
        == expected_provider
    )
    assert active.storage_open and not active.storage_blocked


@pytest.mark.asyncio
async def test_failed_main_restore_keeps_the_original_kb_usable(
    docs_kb, kb_service, temp_db, tmp_path
):
    manager, helper = docs_kb
    await helper.upload_document("a.txt", None, "txt", pre_chunked_text=["orchid"])
    archive = tmp_path / "invalid-main.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"astrbot_version": VERSION}))
        zf.writestr("databases/main_db.json", "{}")
        zf.writestr("databases/kb_metadata.json", '{"knowledge_bases":[]}')

    # A failed main import must not depend on another read of untouched KB rows.
    rejected = False

    def deny_read(action, table, *_):
        nonlocal rejected
        if (
            not rejected
            and action == sqlite3.SQLITE_READ
            and table == "knowledge_bases"
        ):
            rejected = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def authorize(connection, *_):
        connection.run_async(lambda db: db.set_authorizer(deny_read))

    engine = manager.kb_db.engine.sync_engine
    event.listen(engine, "checkout", authorize)
    try:
        result = await AstrBotImporter(temp_db, manager).import_all(str(archive))
    finally:
        event.remove(engine, "checkout", authorize)

    assert not result.success and "no recognized tables" in result.errors[0]
    await kb_service.update_kb(
        {"kb_id": helper.kb.kb_id, "embedding_provider_id": None}
    )
    hits = await manager.retrieve("orchid", ["Docs"])
    assert [hit["content"] for hit in hits["results"]] == ["orchid"]


@pytest.mark.asyncio
async def test_delete_can_retry_after_storage_removal_fails(docs_kb):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    await helper.upload_document("a.txt", None, "txt", pre_chunked_text=["orchid"])

    with patch("shutil.rmtree", side_effect=PermissionError("file in use")):
        with pytest.raises(PermissionError, match="file in use"):
            await manager.delete_kb(kb_id)

    assert (await manager.kb_db.get_kb_by_id(kb_id)).kb_name == "Docs"
    hits = await manager.retrieve("orchid", ["Docs"])
    assert hits["results"][0]["content"] == "orchid"
    assert await manager.delete_kb(kb_id)
    assert await manager.kb_db.get_kb_by_id(kb_id) is None
    assert not helper.kb_dir.exists()


@pytest.mark.asyncio
async def test_unregistered_kb_requests_cannot_target_a_later_load(kb_service):
    manager = kb_service.get_kb_manager()
    kb = KnowledgeBase(kb_name="Archived", embedding_provider_id="embedding-1")
    async with manager.kb_db.get_db() as session, session.begin():
        session.add(kb)

    async with manager.kb_db.metadata_locks.acquire_lock(kb.kb_id):
        requests = asyncio.gather(
            manager.update_kb(kb.kb_id, kb_name="Stale"),
            manager.delete_kb(kb.kb_id),
        )
        await asyncio.sleep(0)
        await manager.load_kbs()

    updated, deleted = await requests
    assert updated is None and deleted is False
    assert (await manager.get_kb(kb.kb_id)).kb.kb_name == "Archived"
    assert (await manager.kb_db.get_kb_by_id(kb.kb_id)).kb_name == "Archived"


@pytest.mark.asyncio
async def test_queued_delete_cannot_remove_restored_kb(docs_kb, temp_db, tmp_path):
    manager, original = docs_kb
    kb_id = original.kb.kb_id
    await original.upload_document("a.txt", None, "txt", pre_chunked_text=["orchid"])
    archive = await AstrBotExporter(temp_db, manager).export_all(str(tmp_path))
    deletion = None

    async def queue_delete(stage, current, total, message):
        nonlocal deletion
        if stage == "kb" and current == 0:
            deletion = asyncio.create_task(manager.delete_kb(kb_id))
            await asyncio.sleep(0)
            assert not deletion.done()

    result = await AstrBotImporter(temp_db, manager).import_all(
        archive, progress_callback=queue_delete
    )
    assert result.success and deletion is not None
    with pytest.raises(ValueError, match="retry"):
        await deletion
    hits = await manager.retrieve("orchid", [kb_id])
    assert hits["results"][0]["content"] == "orchid"
    assert await manager.delete_kb(kb_id)


@pytest.mark.asyncio
async def test_delete_serializes_with_provider_switch_and_retires_helper(
    docs_kb, monkeypatch
):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    healthy = await manager.create_kb("Other", embedding_provider_id="embedding-1")
    await healthy.upload_document("a.txt", None, "txt", pre_chunked_text=["orchid"])
    closing, resume = asyncio.Event(), asyncio.Event()
    close = helper.vec_db.close

    async def pause_close():
        closing.set()
        await resume.wait()
        await close()

    monkeypatch.setattr(helper.vec_db, "close", pause_close)
    async with asyncio.timeout(10):
        deletion = asyncio.create_task(manager.delete_kb(kb_id))
        await closing.wait()
        with pytest.raises(ValueError, match="Docs.*重试"):
            await manager.retrieve("orchid", ["Docs"])
        result = await manager.retrieve("orchid", ["Docs", "Other"])
        assert [r["kb_name"] for r in result["results"]] == ["Other"]
        switch = asyncio.create_task(
            manager.update_kb(kb_id, embedding_provider_id="new")
        )
        await asyncio.sleep(0)
        resume.set()
        assert await deletion
        assert await switch is None
    assert await manager.get_kb(kb_id) is None
    assert await manager.kb_db.get_kb_by_id(kb_id) is None
    with pytest.raises(ValueError, match="retry"):
        await helper.upload_document("late.txt", None, "txt", pre_chunked_text=["late"])
    assert not helper.kb_dir.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("same_id", [False, True], ids=["switch", "reload"])
async def test_replace_retries_pending_close_before_changing_either_database(
    docs_kb, temp_db, tmp_path, same_id
):
    manager, old = docs_kb
    await old.upload_document("a.txt", None, "txt", pre_chunked_text=["orchid"])
    await temp_db.upsert_umo_sender("qq:GroupMessage:1", "123", "Alice")
    archive = tmp_path / "replace.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"astrbot_version": VERSION}))
        zf.writestr("databases/main_db.json", '{"umo_senders":[]}')
        zf.writestr("databases/kb_metadata.json", '{"knowledge_bases":[]}')

    importer = AstrBotImporter(temp_db, manager)
    with patch.object(old.vec_db, "close", side_effect=OSError("store busy")):
        if same_id:
            provider = manager.provider_manager.get_provider_by_id
            provider.return_value = FakeEmbeddingProvider()
            await manager.update_kb(old.kb.kb_id, embedding_provider_id="embedding-1")
            hits = await manager.retrieve("unrelated", ["Docs"])
            assert hits["results"][0]["content"] == "orchid"
        else:
            await manager.update_kb(old.kb.kb_id, embedding_provider_id="embedding-2")
        result = await importer.import_all(str(archive))
        assert not result.success and "store busy" in result.errors[0]
        assert (await temp_db.get_umo_senders())[0][0].sender_name == "Alice"
        assert await manager.kb_db.get_kb_by_id(old.kb.kb_id) is not None
        hits = await manager.retrieve("orchid", ["Docs"])
        assert hits["results"][0]["content"] == "orchid"

    assert (await importer.import_all(str(archive))).success
    assert await temp_db.get_umo_senders() == []
    assert await manager.kb_db.get_kb_by_id(old.kb.kb_id) is None
    assert await manager.get_kb(old.kb.kb_id) is None


@pytest.mark.asyncio
async def test_provider_switch_survives_old_storage_close_failure(
    docs_kb, kb_service, monkeypatch
):
    manager, old = docs_kb
    kb_id = old.kb.kb_id
    close = old.vec_db.close
    attempts = 0

    async def fail_once():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("close failed")
        await close()

    monkeypatch.setattr(old.vec_db, "close", fail_once)
    result, _ = await kb_service.update_kb(
        {"kb_id": kb_id, "embedding_provider_id": "embedding-2", "dense_weight": 0.25}
    )
    stored = await manager.kb_db.get_kb_by_id(kb_id)
    assert result["dense_weight"] == stored.dense_weight == 0.25
    assert (await manager.get_kb(kb_id)).kb.embedding_provider_id == "embedding-2"
    with pytest.raises(ValueError, match="providers changed"):
        await old.upload_document("stale.txt", None, "txt", pre_chunked_text=["stale"])
    assert attempts == 1
    await manager.terminate()
    assert attempts == 2


@pytest.mark.asyncio
async def test_retrieval_keeps_kb_overrides_and_request_defaults_isolated(kb_service):
    manager = kb_service.get_kb_manager()
    for name, weight in (("a", 0.8), ("b", None), ("c", 0.0)):
        helper = await manager.create_kb(
            name, embedding_provider_id="embedding-1", dense_weight=weight
        )
        await helper.upload_document(
            f"{name}.txt",
            None,
            "txt",
            pre_chunked_text=[f"match {name}", f"chunk {name}", f"extra {name}"],
        )

    # The "chunk" hits have identical embeddings and no lexical match.
    async def scores(default):
        result = await manager.retrieve(
            "match", ["a", "b", "c"], top_m_final=9, dense_weight=default
        )
        return {
            r["kb_name"]: r["score"]
            for r in result["results"]
            if r["content"].startswith("chunk ")
        }

    first, second = await asyncio.gather(scores(0.6), scores(0.0))
    assert first == pytest.approx({"a": 0.8, "b": 0.6, "c": 0.0})
    assert second == pytest.approx({"a": 0.8, "b": 0.0, "c": 0.0})
    assert await scores(None) == pytest.approx({"a": 0.8, "b": 0.9, "c": 0.0})

    # An out-of-range override from an older database must not break other KBs.
    async with manager.kb_db.get_db() as session, session.begin():
        await session.execute(
            text("UPDATE knowledge_bases SET dense_weight=1.25 WHERE kb_name='a'")
        )
    damaged = await manager.get_kb_by_name("a")
    await damaged.refresh_kb()
    assert await scores(0.4) == pytest.approx({"a": 0.4, "b": 0.4, "c": 0.0})
    assert damaged.kb.dense_weight == 1.25


@pytest.mark.asyncio
async def test_invalid_stored_weight_requires_explicit_repair(
    docs_kb, kb_service, temp_db, tmp_path
):
    manager, helper = docs_kb
    kb_id = helper.kb.kb_id
    async with manager.kb_db.get_db() as session, session.begin():
        await session.execute(
            text("UPDATE knowledge_bases SET dense_weight = :weight WHERE kb_id = :id"),
            {"weight": float("inf"), "id": kb_id},
        )
    await helper.refresh_kb()

    page = await kb_service.list_kbs(page=1, page_size=1)
    detail = await kb_service.get_kb(kb_id)
    updated, _ = await kb_service.update_kb({"kb_id": kb_id, "chunk_size": 768})
    for item in (page["items"][0], detail, updated):
        assert item["dense_weight"] is None and item["dense_weight_invalid"] is True
    assert helper.kb.dense_weight == float("inf")
    assert (await manager.kb_db.get_kb_by_id(kb_id)).dense_weight == float("inf")

    with pytest.raises(ValueError, match=kb_id):
        await AstrBotExporter(temp_db, manager).export_all(str(tmp_path / "backups"))

    repaired, _ = await kb_service.update_kb({"kb_id": kb_id, "dense_weight": None})
    assert repaired["dense_weight"] is None and "dense_weight_invalid" not in repaired
    assert (await manager.kb_db.get_kb_by_id(kb_id)).dense_weight is None


@pytest.mark.asyncio
async def test_weight_repair_for_an_unloaded_kb_unblocks_backup(
    kb_service, temp_db, tmp_path
):
    manager = kb_service.get_kb_manager()
    kb = KnowledgeBase(kb_name="Archived", dense_weight=float("inf"))
    async with manager.kb_db.get_db() as session, session.begin():
        session.add(kb)

    exporter = AstrBotExporter(temp_db, manager)
    destination = str(tmp_path / "backups")
    with pytest.raises(ValueError, match=kb.kb_id):
        await exporter.export_all(destination)
    repair = {"kb_id": kb.kb_id, "dense_weight": None}
    with pytest.raises(KnowledgeBaseServiceError):
        await kb_service.update_kb({**repair, "chunk_size": 768})
    stored = await manager.kb_db.get_kb_by_id(kb.kb_id)
    assert stored.dense_weight == float("inf")

    updated, _ = await kb_service.update_kb(repair)
    assert updated == {**stored.model_dump(), "dense_weight": None}
    assert await manager.get_kb(kb.kb_id) is None
    manager.provider_manager.get_provider_by_id.assert_not_awaited()
    with zipfile.ZipFile(await exporter.export_all(destination)) as archive:
        metadata = json.loads(archive.read("databases/kb_metadata.json"))
        assert metadata["knowledge_bases"][0]["dense_weight"] is None


@pytest.mark.asyncio
async def test_manager_rejects_invalid_overrides_before_writing(kb_service):
    manager = kb_service.get_kb_manager()
    with pytest.raises(ValueError, match="dense_weight"):
        await manager.create_kb(
            "Docs", embedding_provider_id="embedding-1", dense_weight=1.25
        )
    helper = await manager.create_kb(
        "Docs", embedding_provider_id="embedding-1", dense_weight=0
    )
    with pytest.raises(ValueError, match="dense_weight"):
        await manager.update_kb(helper.kb.kb_id, kb_name="Renamed", dense_weight=True)
    stored = await manager.kb_db.get_kb_by_id(helper.kb.kb_id)
    assert stored.kb_name == helper.kb.kb_name == "Docs"
    assert stored.dense_weight == helper.kb.dense_weight == 0


@pytest.mark.asyncio
async def test_invalid_kb_weight_rejected_before_replace(kb_service, temp_db, tmp_path):
    """A checksummed backup with a bad override must leave both databases intact."""
    manager = kb_service.get_kb_manager()
    kb, _ = await kb_service.create_kb(
        {"name": "Keep", "embedding_provider_id": "embedding-1", "dense_weight": 0}
    )
    await temp_db.upsert_umo_sender("qq:GroupMessage:1", "123", "Alice")
    importer = AstrBotImporter(temp_db, manager)
    metadata = json.dumps(
        {"knowledge_bases": [{"kb_id": kb["kb_id"], "dense_weight": 1.25}]}
    ).encode()
    path = "databases/kb_metadata.json"
    manifest = {
        "version": BACKUP_MANIFEST_VERSION,
        "astrbot_version": VERSION,
        "checksums": {path: "sha256:" + hashlib.sha256(metadata).hexdigest()},
    }
    archive = tmp_path / "invalid-weight.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("databases/main_db.json", json.dumps({"umo_senders": []}))
        zf.writestr(path, metadata)

    preview = importer.pre_check(str(archive))
    assert not preview.valid and "dense_weight" in preview.error
    result = await importer.import_all(str(archive), mode="replace")
    assert not result.success and "dense_weight" in result.errors[0]
    assert (await temp_db.get_umo_senders())[0][0].sender_name == "Alice"
    assert (await manager.kb_db.get_kb_by_id(kb["kb_id"])).dense_weight == 0
    assert (await kb_service.get_kb(kb["kb_id"]))["kb_name"] == "Keep"


@pytest.mark.asyncio
async def test_failed_weight_updates_leave_the_active_and_stored_settings_intact(
    kb_service,
):
    kb, _ = await kb_service.create_kb(
        {"name": "Docs", "embedding_provider_id": "embedding-1", "dense_weight": 0.8}
    )
    other, _ = await kb_service.create_kb(
        {"name": "Other", "embedding_provider_id": "embedding-1"}
    )
    assert other["dense_weight"] is None
    manager = kb_service.get_kb_manager()
    kb_id = kb["kb_id"]
    update = {"kb_id": kb_id, "dense_weight": 0.0}
    with pytest.raises(IntegrityError):
        await kb_service.update_kb({**update, "kb_name": other["kb_name"]})
    assert (await kb_service.get_kb(kb_id))["dense_weight"] == 0.8

    manager.provider_manager.get_provider_by_id.return_value = None
    with pytest.raises(KnowledgeBaseServiceError, match="重新初始化失败"):
        await kb_service.update_kb({**update, "embedding_provider_id": "missing"})
    assert (await kb_service.get_kb(kb_id))["dense_weight"] == 0.8
    stored = await manager.kb_db.get_kb_by_id(kb_id)
    assert stored.dense_weight == 0.8
    assert stored.embedding_provider_id == "embedding-1"
    # A metadata-only update does not need a live embedding provider.
    result, _ = await kb_service.update_kb(update)
    assert result["dense_weight"] == 0.0


def test_knowledge_base_request_rejects_invalid_dense_weights():
    for weight in (-0.1, 1.1, float("nan"), True, "0.5"):
        with pytest.raises(ValidationError, match="dense_weight"):
            KnowledgeBaseRequest(dense_weight=weight)


@pytest.mark.asyncio
async def test_create_kb_raises_when_kb_name_is_missing():
    kb_manager = MagicMock()
    service = make_service(kb_manager)

    with pytest.raises(KnowledgeBaseServiceError, match="知识库名称不能为空"):
        await service.create_kb({"embedding_provider_id": "embedding-1"})


@pytest.mark.asyncio
async def test_create_kb_raises_when_embedding_provider_is_missing():
    kb_manager = MagicMock()
    service = make_service(kb_manager)

    with pytest.raises(
        KnowledgeBaseServiceError, match="缺少参数 embedding_provider_id"
    ):
        await service.create_kb({"kb_name": "Test KB"})


@pytest.mark.asyncio
async def test_create_kb_raises_when_embedding_provider_is_invalid():
    kb_manager = MagicMock()
    kb_manager.provider_manager.get_provider_by_id = AsyncMock(return_value=None)
    service = make_service(kb_manager)

    with pytest.raises(KnowledgeBaseServiceError, match="嵌入模型不存在或类型错误"):
        await service.create_kb(
            {"kb_name": "Test KB", "embedding_provider_id": "missing-provider"}
        )


@pytest.mark.asyncio
async def test_upload_document_accepts_more_than_ten_files_and_cleans_temporary_files(
    tmp_path, monkeypatch
):
    """Upload files without a count limit and remove their temporary copies.

    Args:
        tmp_path: Temporary directory provided by pytest.
        monkeypatch: Pytest fixture used to isolate staging and task scheduling.
    """
    kb_helper = SimpleNamespace(
        upload_document=AsyncMock(
            return_value=SimpleNamespace(model_dump=lambda: {"doc_id": "doc-1"})
        )
    )
    kb_manager = SimpleNamespace(get_kb=AsyncMock(return_value=kb_helper))
    service = make_service(kb_manager)
    uploads = []
    for index in range(11):
        content = f"content-{index}".encode()
        uploads.append(
            (
                f"file{index}",
                SimpleNamespace(
                    filename=f"document-{index}.txt",
                    save=AsyncMock(
                        side_effect=lambda destination, content=content: Path(
                            destination
                        ).write_bytes(content)
                    ),
                ),
            )
        )

    created_tasks = []
    create_task = asyncio.create_task

    def capture_task(coroutine):
        """Capture a scheduled background task for deterministic waiting.

        Args:
            coroutine: Upload coroutine passed to ``asyncio.create_task``.

        Returns:
            The scheduled asyncio task.
        """
        task = create_task(coroutine)
        created_tasks.append(task)
        return task

    monkeypatch.setattr(
        "astrbot.dashboard.services.knowledge_base_service.get_astrbot_system_tmp_path",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "astrbot.dashboard.services.knowledge_base_service.asyncio.create_task",
        capture_task,
    )

    result = await service.upload_document(
        content_type="multipart/form-data",
        form_data=MultiDict([("kb_id", "kb-1")]),
        files=MultiDict(uploads),
    )
    await created_tasks[0]

    assert result["file_count"] == 11
    assert kb_helper.upload_document.await_count == 11
    assert [
        call.kwargs["file_content"]
        for call in kb_helper.upload_document.await_args_list
    ] == [f"content-{index}".encode() for index in range(11)]
    assert not list(tmp_path.glob("kb_upload_*"))
