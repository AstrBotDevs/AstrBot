import asyncio
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.knowledge_base.kb_helper import KBHelper
from astrbot.core.knowledge_base.models import KBDocument
from astrbot.core.log import LogBroker
from astrbot.core.utils.auth_password import (
    hash_dashboard_password,
    hash_md5_dashboard_password,
)
from astrbot.dashboard.asgi_runtime import FastAPIAppAdapter
from astrbot.dashboard.server import AstrBotDashboard
from astrbot.dashboard.services.knowledge_base_service import KnowledgeBaseService

_TEST_DASHBOARD_PASSWORD = "AstrbotTest123"


@pytest_asyncio.fixture(scope="module")
async def core_lifecycle_td(tmp_path_factory, dashboard_test_config):
    """Creates and initializes a core lifecycle instance with a temporary database."""
    tmp_db_path = tmp_path_factory.mktemp("data") / "test_data_kb.db"
    db = SQLiteDatabase(str(tmp_db_path))
    log_broker = LogBroker()
    core_lifecycle = AstrBotCoreLifecycle(log_broker, db, dashboard_test_config)
    await core_lifecycle.initialize()

    kb_helper = AsyncMock(spec=KBHelper)

    # Mock upload_document return value
    mock_doc = KBDocument(
        doc_id="test_doc_id",
        kb_id="test_kb_id",
        doc_name="test_file.txt",
        file_type="txt",
        file_size=100,
        file_path="",
        chunk_count=2,
        media_count=0,
    )
    kb_helper.upload_document.return_value = mock_doc

    generated_password = getattr(
        core_lifecycle.astrbot_config,
        "_generated_dashboard_password",
        None,
    )
    dashboard_password = generated_password or _TEST_DASHBOARD_PASSWORD
    if not generated_password:
        core_lifecycle.astrbot_config["dashboard"]["pbkdf2_password"] = (
            hash_dashboard_password(dashboard_password)
        )
        core_lifecycle.astrbot_config["dashboard"]["password"] = (
            hash_md5_dashboard_password(dashboard_password)
        )
    object.__setattr__(
        core_lifecycle,
        "_dashboard_plain_password",
        dashboard_password,
    )

    try:
        with patch.object(core_lifecycle.kb_manager, "get_kb", return_value=kb_helper):
            yield core_lifecycle
    finally:
        await core_lifecycle.stop()


@pytest.fixture(scope="module")
def app(core_lifecycle_td: AstrBotCoreLifecycle):
    """Creates a FastAPIAppAdapter app instance for testing."""
    shutdown_event = asyncio.Event()
    server = AstrBotDashboard(core_lifecycle_td, core_lifecycle_td.db, shutdown_event)
    return server.app


def _resolve_dashboard_password(core_lifecycle_td: AstrBotCoreLifecycle) -> str:
    generated_password = getattr(core_lifecycle_td, "_dashboard_plain_password", None)
    if generated_password:
        return generated_password
    password = core_lifecycle_td.astrbot_config["dashboard"]["pbkdf2_password"]
    if isinstance(password, str) and password.startswith("pbkdf2_sha256$"):
        return "astrbot"
    return password


@pytest_asyncio.fixture(scope="module")
async def authenticated_header(
    app: FastAPIAppAdapter, core_lifecycle_td: AstrBotCoreLifecycle
):
    """Handles login and returns an authenticated header."""
    test_client = app.test_client()
    response = await test_client.post(
        "/api/auth/login",
        json={
            "username": core_lifecycle_td.astrbot_config["dashboard"]["username"],
            "password": _resolve_dashboard_password(core_lifecycle_td),
        },
    )
    data = await response.get_json()
    assert data["status"] == "ok"
    token = data["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_import_documents(
    app: FastAPIAppAdapter,
    authenticated_header: dict,
    core_lifecycle_td: AstrBotCoreLifecycle,
):
    """Tests the import documents functionality."""
    test_client = app.test_client()
    kb_helper = await core_lifecycle_td.kb_manager.get_kb("test_kb_id")
    kb_helper.upload_document.reset_mock()
    kb_helper.upload_document.side_effect = None

    # Test data
    import_data = {
        "kb_id": "test_kb_id",
        "documents": [
            {"file_name": "test_file_1.txt", "chunks": ["chunk1", "chunk2"]},
            {"file_name": "test_file_2.md", "chunks": ["chunk3", "chunk4", "chunk5"]},
        ],
    }

    # Send request
    response = await test_client.post(
        "/api/kb/document/import", json=import_data, headers=authenticated_header
    )

    # Verify response
    assert response.status_code == 200
    data = await response.get_json()
    assert data["status"] == "ok"
    assert "task_id" in data["data"]
    assert data["data"]["doc_count"] == 2

    task_id = data["data"]["task_id"]

    # Wait for background task to complete (mocked)
    # Since we mocked upload_document, it should be fast, but we might need to poll progress
    for _ in range(10):
        progress_response = await test_client.get(
            f"/api/kb/document/upload/progress?task_id={task_id}",
            headers=authenticated_header,
        )
        progress_data = await progress_response.get_json()
        if progress_data["data"]["status"] == "completed":
            break
        await asyncio.sleep(0.1)

    assert progress_data["data"]["status"] == "completed"
    result = progress_data["data"]["result"]
    assert result["success_count"] == 2
    assert result["failed_count"] == 0

    # Verify kb_helper.upload_document was called correctly
    assert kb_helper.upload_document.call_count == 2

    # Check first call arguments
    call_args_list = kb_helper.upload_document.call_args_list

    # First document
    args1, kwargs1 = call_args_list[0]
    assert kwargs1["file_name"] == "test_file_1.txt"
    assert kwargs1["pre_chunked_text"] == ["chunk1", "chunk2"]

    # Second document
    args2, kwargs2 = call_args_list[1]
    assert kwargs2["file_name"] == "test_file_2.md"
    assert kwargs2["pre_chunked_text"] == ["chunk3", "chunk4", "chunk5"]


@pytest.mark.asyncio
async def test_import_documents_returns_friendly_failure_message(
    core_lifecycle_td: AstrBotCoreLifecycle,
):
    kb_helper = await core_lifecycle_td.kb_manager.get_kb("test_kb_id")
    kb_helper.upload_document.reset_mock()
    kb_helper.upload_document.side_effect = KnowledgeBaseUploadError(
        stage="embedding",
        user_message=(
            "向量化失败：嵌入模型返回的向量数量与文本分块数量不一致（期望 2，实际 1）。"
        ),
        details={"expected_contents": 2, "actual_vectors": 1},
    )

    service = KnowledgeBaseService.__new__(KnowledgeBaseService)
    service.upload_progress = {}
    service.upload_tasks = {}

    await KnowledgeBaseService.background_import_task(
        service,
        task_id="task-1",
        kb_helper=kb_helper,
        documents=[{"file_name": "broken.txt", "chunks": ["chunk1", "chunk2"]}],
        batch_size=32,
        tasks_limit=3,
        max_retries=3,
    )

    assert service.upload_tasks["task-1"]["status"] == "completed"
    result = service.upload_tasks["task-1"]["result"]
    assert result["success_count"] == 0
    assert result["failed_count"] == 1
    assert result["failed"][0]["file_name"] == "broken.txt"
    assert result["failed"][0]["error"].startswith("broken.txt:")
    assert "向量化失败" in result["failed"][0]["error"]
    assert "期望 2，实际 1" in result["failed"][0]["error"]
    assert "not same nb of vectors as ids" not in result["failed"][0]["error"]
    assert kb_helper.upload_document.await_count == 1

    kb_helper.upload_document.side_effect = None


@pytest.mark.asyncio
async def test_import_documents_invalid_input(
    app: FastAPIAppAdapter, authenticated_header: dict
):
    """Tests import documents with invalid input."""
    test_client = app.test_client()

    # Missing kb_id
    response = await test_client.post(
        "/api/kb/document/import", json={"documents": []}, headers=authenticated_header
    )
    data = await response.get_json()
    assert data["status"] == "error"
    assert "缺少参数 kb_id" in data["message"]

    # Missing documents
    response = await test_client.post(
        "/api/kb/document/import",
        json={"kb_id": "test_kb"},
        headers=authenticated_header,
    )
    data = await response.get_json()
    assert data["status"] == "error"
    assert "缺少参数 documents" in data["message"]

    # Invalid document format
    response = await test_client.post(
        "/api/kb/document/import",
        json={
            "kb_id": "test_kb",
            "documents": [{"file_name": "test"}],  # Missing chunks
        },
        headers=authenticated_header,
    )
    data = await response.get_json()
    assert data["status"] == "error"
    assert "文档格式错误" in data["message"]

    # Invalid chunks type
    response = await test_client.post(
        "/api/kb/document/import",
        json={
            "kb_id": "test_kb",
            "documents": [{"file_name": "test", "chunks": "not-a-list"}],
        },
        headers=authenticated_header,
    )
    data = await response.get_json()
    assert data["status"] == "error"
    assert "chunks 必须是列表" in data["message"]

    # Invalid chunks content
    response = await test_client.post(
        "/api/kb/document/import",
        json={
            "kb_id": "test_kb",
            "documents": [{"file_name": "test", "chunks": ["valid", ""]}],
        },
        headers=authenticated_header,
    )
    data = await response.get_json()
    assert data["status"] == "error"
    assert "chunks 必须是非空字符串列表" in data["message"]


def _make_service_with_mock_kb_helper():
    """Create a KnowledgeBaseService whose kb_manager returns a mock kb_helper.

    Returns:
        Tuple of (service, kb_helper).
    """
    from unittest.mock import AsyncMock, MagicMock

    kb_helper = AsyncMock()
    kb_helper.list_documents = AsyncMock()
    kb_helper.count_documents = AsyncMock()

    kb_manager = MagicMock()
    kb_manager.get_kb = AsyncMock(return_value=kb_helper)

    service = KnowledgeBaseService.__new__(KnowledgeBaseService)
    service.core_lifecycle = MagicMock()
    service.core_lifecycle.kb_manager = kb_manager
    service.upload_progress = {}
    service.upload_tasks = {}
    return service, kb_helper


@pytest.mark.asyncio
async def test_list_documents_clamps_page_and_page_size_below_one():
    """page and page_size below 1 are clamped to 1 before calling kb_helper."""
    service, kb_helper = _make_service_with_mock_kb_helper()
    kb_helper.list_documents.return_value = []
    kb_helper.count_documents.return_value = 0

    await service.list_documents(kb_id="kb1", page=0, page_size=-5)

    kb_helper.list_documents.assert_awaited_once_with(offset=0, limit=1, search=None)


@pytest.mark.asyncio
async def test_list_documents_trims_search_and_turns_empty_to_none():
    """search is stripped; whitespace-only search becomes None."""
    service, kb_helper = _make_service_with_mock_kb_helper()
    kb_helper.list_documents.return_value = []
    kb_helper.count_documents.return_value = 0

    await service.list_documents(kb_id="kb1", page=1, page_size=10, search="   ")

    kb_helper.list_documents.assert_awaited_once_with(
        offset=0,
        limit=10,
        search=None,
    )


@pytest.mark.asyncio
async def test_list_documents_total_comes_from_count_documents():
    """total uses count_documents(search=normalized_search), not stale kb.doc_count."""
    service, kb_helper = _make_service_with_mock_kb_helper()
    kb_helper.list_documents.return_value = []
    kb_helper.count_documents.return_value = 42

    result = await service.list_documents(
        kb_id="kb1",
        page=1,
        page_size=10,
        search="  foo  ",
    )

    assert result["total"] == 42
    kb_helper.count_documents.assert_awaited_once_with(search="foo")


def test_list_upload_tasks_filters_by_kb_preserves_metadata_and_prunes_finished():
    """Active tasks stay discoverable per KB with files/progress; finished tasks expire by TTL."""
    service, _ = _make_service_with_mock_kb_helper()

    with patch(
        "astrbot.dashboard.services.knowledge_base_service.time.monotonic",
        return_value=100.0,
    ):
        service.init_task(
            "t-kb1-active",
            status="pending",
            kb_id="kb1",
            files=["a.md", "b.pdf"],
        )
        # Background workers re-enter init_task with status="processing" and no kb_id/files.
        service.init_task("t-kb1-active", status="processing")
        service.upload_progress["t-kb1-active"] = {
            "status": "processing",
            "file_index": 0,
            "file_name": "a.md",
            "stage": "embedding",
            "current": 3,
            "total": 6,
        }
        service.init_task(
            "t-kb2-active",
            status="pending",
            kb_id="kb2",
            files=["other.txt"],
        )
        service.init_task(
            "t-kb1-done",
            status="pending",
            kb_id="kb1",
            files=["done.txt"],
        )
        service.set_task_result(
            "t-kb1-done",
            "completed",
            result={"success_count": 1, "failed_count": 0},
        )

        listed = service.list_upload_tasks("kb1")
        assert len(listed["items"]) == 1
        item = listed["items"][0]
        assert item["task_id"] == "t-kb1-active"
        assert item["kb_id"] == "kb1"
        assert item["files"] == ["a.md", "b.pdf"]
        assert item["progress"]["stage"] == "embedding"
        assert service.get_upload_progress("t-kb1-done")["status"] == "completed"

    with patch(
        "astrbot.dashboard.services.knowledge_base_service.time.monotonic",
        return_value=100.0 + service._FINISHED_TASK_TTL_SECONDS + 1.0,
    ):
        # Active task remains; expired finished task is pruned.
        assert len(service.list_upload_tasks("kb1")["items"]) == 1
        with pytest.raises(Exception, match="找不到该任务"):
            service.get_upload_progress("t-kb1-done")


@pytest.mark.asyncio
async def test_list_knowledge_base_tasks_route(
    app: FastAPIAppAdapter,
    core_lifecycle_td: AstrBotCoreLifecycle,
    authenticated_header,
):
    """GET /api/v1/knowledge-bases/{kb_id}/tasks returns active tasks for that KB."""
    test_client = app.test_client()
    kb_service = app._app.state.services.knowledge_bases
    kb_service.init_task(
        "route-task-1",
        status="pending",
        kb_id="route-kb",
        files=["spec.pdf"],
    )
    try:
        response = await test_client.get(
            "/api/v1/knowledge-bases/route-kb/tasks",
            headers=authenticated_header,
        )
        assert response.status_code == 200
        payload = await response.get_json()
        assert payload["status"] == "ok"
        assert [item["task_id"] for item in payload["data"]["items"]] == [
            "route-task-1"
        ]
        assert payload["data"]["items"][0]["files"] == ["spec.pdf"]
    finally:
        kb_service.upload_tasks.pop("route-task-1", None)
        kb_service.upload_progress.pop("route-task-1", None)
