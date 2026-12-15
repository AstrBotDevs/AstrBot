import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from fastapi import Request
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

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
async def test_update_kb_preserves_omitted_fields():
    kb = make_kb("kb-1", "Docs")
    kb_manager = MagicMock()
    kb_manager.get_kb = AsyncMock(return_value=SimpleNamespace(kb=kb))
    kb_manager.update_kb = AsyncMock(return_value=SimpleNamespace(kb=kb))
    service = make_service(kb_manager)

    await service.update_kb({"kb_id": "kb-1", "chunk_size": 1024})

    kb_manager.update_kb.assert_awaited_once_with(
        kb_id="kb-1",
        kb_name="Docs",
        description="description",
        emoji="book",
        embedding_provider_id="embedding-1",
        rerank_provider_id="rerank-1",
        chunk_size=1024,
        chunk_overlap=50,
        top_k_dense=50,
        top_k_sparse=50,
        top_m_final=5,
        dense_weight=0.8,
    )


@pytest.mark.asyncio
async def test_overlapping_partial_updates_keep_both_changes():
    kb = make_kb("kb-1", "Docs")

    async def save(kb_id, **settings):
        # Let another request start before the new settings become visible.
        await asyncio.sleep(0)
        vars(kb).update(settings)
        return SimpleNamespace(kb=kb)

    manager = SimpleNamespace(
        get_kb=AsyncMock(return_value=SimpleNamespace(kb=kb)), update_kb=save
    )
    service = make_service(manager)
    await asyncio.gather(
        service.update_kb({"kb_id": kb.kb_id, "dense_weight": 0.0}),
        service.update_kb({"kb_id": kb.kb_id, "chunk_size": 1024}),
    )
    assert (kb.dense_weight, kb.chunk_size) == (0.0, 1024)


@pytest.mark.asyncio
async def test_update_kb_allows_explicit_rerank_provider_clear():
    kb = make_kb("kb-1", "Docs")
    kb_manager = MagicMock()
    kb_manager.get_kb = AsyncMock(return_value=SimpleNamespace(kb=kb))
    kb_manager.update_kb = AsyncMock(return_value=SimpleNamespace(kb=kb))
    service = make_service(kb_manager)

    await service.update_kb({"kb_id": "kb-1", "rerank_provider_id": None})

    kb_manager.update_kb.assert_awaited_once()
    assert kb_manager.update_kb.await_args.kwargs["rerank_provider_id"] is None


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
        await kb_service.update_kb(update)
    assert (await kb_service.get_kb(kb_id))["dense_weight"] == 0.8
    stored = await manager.kb_db.get_kb_by_id(kb_id)
    assert stored.dense_weight == 0.8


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
