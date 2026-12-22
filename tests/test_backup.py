"""备份功能单元测试"""

import asyncio
import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import warnings
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlmodel import SQLModel, select

from astrbot.core.backup import (
    BACKUP_MANIFEST_VERSION,
    KB_METADATA_MODELS,
    MAIN_DB_MODELS,
    ImportPreCheckResult,
)
from astrbot.core.backup import exporter as exporter_module
from astrbot.core.backup.constants import EXCLUDED_MAIN_DB_MODELS
from astrbot.core.backup.exporter import AstrBotExporter
from astrbot.core.backup.importer import (
    PLATFORM_STATS_INVALID_COUNT_WARN_LIMIT,
    AstrBotImporter,
    DatabaseClearError,
    ImportResult,
    _get_major_version,
)
from astrbot.core.config.default import VERSION
from astrbot.core.db import po
from astrbot.core.db.po import (
    AgentConfigRecord,
    ApiKey,
    ConversationV2,
    DashboardTrustedDevice,
    ProviderStat,
    UmoAlias,
    UmoSender,
)
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.message.interactive_ui import (
    ViewActionRequest,
    ViewResult,
    ViewSpec,
    ViewStore,
)
from astrbot.core.utils.upload import UploadTooLargeError
from astrbot.core.utils.version_comparator import VersionComparator
from astrbot.dashboard.api.backups import list_backups, list_dashboard_backups
from astrbot.dashboard.services.backup_service import (
    CHUNK_SIZE,
    MAX_BACKUP_TOTAL_BYTES,
    BackupService,
    BackupServiceError,
    generate_unique_filename,
    secure_filename,
)


@pytest.fixture
def temp_backup_dir(tmp_path):
    """创建临时备份目录"""
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    return backup_dir


@pytest.fixture
def temp_data_dir(tmp_path):
    """创建临时数据目录"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # 创建配置文件
    config_path = data_dir / "cmd_config.json"
    config_path.write_text(json.dumps({"test": "config"}))

    # 创建附件目录
    attachments_dir = data_dir / "attachments"
    attachments_dir.mkdir()

    return data_dir


@pytest.fixture
def mock_main_db():
    """创建模拟的主数据库"""
    db = MagicMock()

    # 模拟异步上下文管理器
    session = AsyncMock()
    db.get_db = MagicMock(
        return_value=AsyncMock(__aenter__=AsyncMock(return_value=session))
    )

    return db


@pytest.fixture
def mock_kb_manager():
    """创建模拟的知识库管理器"""
    kb_manager = MagicMock()
    kb_manager.kb_insts = {}

    # 模拟 kb_db
    kb_db = MagicMock()
    session = AsyncMock()
    kb_db.get_db = MagicMock(
        return_value=AsyncMock(__aenter__=AsyncMock(return_value=session))
    )
    kb_manager.kb_db = kb_db

    return kb_manager


def _write_listed_backup(backup_dir: Path, name: str) -> None:
    with zipfile.ZipFile(backup_dir / name, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"origin": "exported", "astrbot_version": "4.0.0"}),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("legacy", "filenames"),
    [(False, ("alpha.zip", "beta.zip")), (True, ("gamma.zip",))],
    ids=["current-route", "legacy-route"],
)
async def test_backup_list_reads_zip_manifests_off_the_event_loop(
    temp_backup_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
    filenames: tuple[str, ...],
) -> None:
    for filename in filenames:
        _write_listed_backup(temp_backup_dir, filename)

    original_read = zipfile.ZipFile.read
    manifest_reads: list[tuple[str, int]] = []

    def record_manifest_thread(
        archive: zipfile.ZipFile, name: str | zipfile.ZipInfo, pwd: bytes | None = None
    ) -> bytes:
        if name == "manifest.json":
            manifest_reads.append(
                (Path(str(archive.filename)).name, threading.get_ident())
            )
        return original_read(archive, name, pwd)

    monkeypatch.setattr(zipfile.ZipFile, "read", record_manifest_thread)
    service = BackupService.__new__(BackupService)
    service.backup_dir = str(temp_backup_dir)
    service.ensure_cleanup_task_started = lambda: None

    loop_thread = threading.get_ident()
    if legacy:
        response = await list_dashboard_backups(
            page=1, page_size=10, _username="admin", service=service
        )
    else:
        response = await list_backups(
            page=1, page_size=10, _auth=object(), service=service
        )

    assert response["status"] == "ok"
    assert response["data"]["total"] == len(filenames)
    assert sorted(name for name, _ in manifest_reads) == sorted(filenames)
    assert all(thread != loop_thread for _, thread in manifest_reads)


@pytest.mark.asyncio
async def test_backup_list_starts_upload_cleanup_on_the_event_loop(
    temp_backup_dir: Path,
) -> None:
    _write_listed_backup(temp_backup_dir, "delta.zip")
    started_threads: list[int] = []

    async def noop_cleanup() -> None:
        return None

    def record_cleanup_thread() -> None:
        started_threads.append(threading.get_ident())
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Like the production scheduler, this cannot start a task on a worker.
            return
        loop.create_task(noop_cleanup())

    service = BackupService.__new__(BackupService)
    service.backup_dir = str(temp_backup_dir)
    service.ensure_cleanup_task_started = record_cleanup_thread

    loop_thread = threading.get_ident()
    response = await list_backups(page=1, page_size=10, _auth=object(), service=service)

    assert response["status"] == "ok"
    assert started_threads and started_threads[0] == loop_thread


class TestImportResult:
    """ImportResult 类测试"""

    def test_init(self):
        """测试初始化"""
        result = ImportResult()
        assert result.success is True
        assert result.imported_tables == {}
        assert result.imported_files == {}
        assert result.warnings == []
        assert result.errors == []

    def test_add_warning(self):
        """测试添加警告"""
        result = ImportResult()
        result.add_warning("test warning")
        assert "test warning" in result.warnings
        assert result.success is True  # 警告不影响成功状态

    def test_add_error(self):
        """测试添加错误"""
        result = ImportResult()
        result.add_error("test error")
        assert "test error" in result.errors
        assert result.success is False  # 错误会导致失败

    def test_to_dict(self):
        """测试转换为字典"""
        result = ImportResult()
        result.imported_tables = {"test_table": 10}
        result.add_warning("warning")

        d = result.to_dict()
        assert d["success"] is True
        assert d["imported_tables"] == {"test_table": 10}
        assert "warning" in d["warnings"]


class TestAstrBotExporter:
    """AstrBotExporter 类测试"""

    def test_init(self, mock_main_db, mock_kb_manager, temp_data_dir):
        """测试初始化"""
        exporter = AstrBotExporter(
            main_db=mock_main_db,
            kb_manager=mock_kb_manager,
            config_path=str(temp_data_dir / "cmd_config.json"),
        )
        assert exporter.main_db is mock_main_db
        assert exporter.kb_manager is mock_kb_manager

    def test_model_to_dict_with_model_dump(self):
        """测试 _model_to_dict 使用 model_dump 方法"""
        exporter = AstrBotExporter(main_db=MagicMock())

        # 创建一个有 model_dump 方法的模拟对象
        mock_record = MagicMock()
        mock_record.model_dump.return_value = {"id": 1, "name": "test"}

        result = exporter._model_to_dict(mock_record)
        assert result == {"id": 1, "name": "test"}

    def test_model_to_dict_with_datetime(self):
        """测试 _model_to_dict 处理 datetime 字段"""
        exporter = AstrBotExporter(main_db=MagicMock())

        now = datetime.now()
        mock_record = MagicMock()
        mock_record.model_dump.return_value = {"id": 1, "created_at": now}

        result = exporter._model_to_dict(mock_record)
        assert result["created_at"] == now.isoformat()

    def test_platform_message_history_list_content_serialization(self):
        content = [{"type": "Plain", "text": "hello"}]
        record = po.PlatformMessageHistory(
            platform_id="test", user_id="user", content=content
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            dumped = record.model_dump(mode="python")
        assert dumped["content"] == content
        assert not any(
            issubclass(warning.category, UserWarning)
            and "PydanticSerializationUnexpectedValue" in str(warning.message)
            for warning in caught
        )

    def test_export_lock_files(self, tmp_path, monkeypatch, caplog):
        for name in ("uv.lock", "runtime.lock", "runtime.pid", "module.pyc"):
            (tmp_path / name).write_text(name)
        monkeypatch.setattr(
            "astrbot.core.backup.exporter.get_backup_directories",
            lambda: {"test": tmp_path},
        )

        def write(path, _):
            if str(path).endswith("runtime.lock"):
                raise PermissionError("locked")

        zf = MagicMock(write=MagicMock(side_effect=write))
        caplog.set_level("WARNING")
        AstrBotExporter(MagicMock())._export_directories(zf)
        written = {Path(call.args[0]).name for call in zf.write.call_args_list}
        assert written == {"uv.lock", "runtime.lock"}
        assert not caplog.records

    def test_add_checksum(self):
        """测试添加校验和"""
        exporter = AstrBotExporter(main_db=MagicMock())

        exporter._add_checksum("test.json", '{"test": "data"}')

        assert "test.json" in exporter._checksums
        assert exporter._checksums["test.json"].startswith("sha256:")

    def test_generate_manifest(self, mock_main_db, mock_kb_manager):
        """测试生成清单"""
        exporter = AstrBotExporter(
            main_db=mock_main_db,
            kb_manager=mock_kb_manager,
        )

        main_data = {
            "platform_stats": [{"id": 1}],
            "conversations": [],
            "attachments": [],
        }
        kb_meta_data = {
            "knowledge_bases": [],
            "kb_documents": [],
        }
        dir_stats = {
            "plugins": {"files": 10, "size": 1024},
            "plugin_data": {"files": 5, "size": 512},
        }

        manifest = exporter._generate_manifest(main_data, kb_meta_data, dir_stats)

        assert manifest["version"] == BACKUP_MANIFEST_VERSION
        assert manifest["astrbot_version"] == VERSION
        assert manifest["origin"] == "exported"  # 验证备份来源标记
        assert "exported_at" in manifest
        assert "tables" in manifest
        assert "statistics" in manifest
        assert "directories" in manifest
        assert manifest["statistics"]["main_db"]["platform_stats"] == 1
        assert manifest["statistics"]["directories"] == dir_stats

    @pytest.mark.asyncio
    async def test_export_all_creates_zip(
        self, mock_main_db, temp_backup_dir, temp_data_dir
    ):
        """测试导出创建 ZIP 文件"""
        # 设置模拟数据库返回空数据
        session = AsyncMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=result)

        mock_main_db.get_db.return_value = AsyncMock(
            __aenter__=AsyncMock(return_value=session),
            __aexit__=AsyncMock(return_value=None),
        )

        exporter = AstrBotExporter(
            main_db=mock_main_db,
            kb_manager=None,
            config_path=str(temp_data_dir / "cmd_config.json"),
        )

        zip_path = await exporter.export_all(output_dir=str(temp_backup_dir))

        assert os.path.exists(zip_path)
        assert zip_path.endswith(".zip")
        assert "astrbot_backup_" in zip_path

        # 验证 ZIP 文件内容
        with zipfile.ZipFile(zip_path, "r") as zf:
            namelist = zf.namelist()
            assert "manifest.json" in namelist
            assert "databases/main_db.json" in namelist
            assert "config/cmd_config.json" in namelist

    @pytest.mark.asyncio
    async def test_main_db_export_failure_aborts_and_preserves_concurrent_archive(
        self, temp_backup_dir, tmp_path, monkeypatch
    ):
        """A table export error aborts and removes only its own partial ZIP."""
        empty = MagicMock()
        empty.scalars.return_value.all.return_value = []
        ok_db, bad_db = MagicMock(), MagicMock()
        ok_db.get_db.return_value.__aenter__ = AsyncMock(
            return_value=AsyncMock(execute=AsyncMock(return_value=empty))
        )
        bad_db.get_db.return_value.__aenter__ = AsyncMock(
            return_value=AsyncMock(
                execute=AsyncMock(side_effect=[None, RuntimeError("boom")])
            )
        )
        monkeypatch.setattr("astrbot.core.backup.exporter.get_backup_directories", lambda: {})
        fixed = MagicMock(now=MagicMock(return_value=datetime(2026, 1, 2, 3, 4, 5)))
        monkeypatch.setattr("astrbot.core.backup.exporter.datetime", fixed)

        cfg = str(tmp_path / "missing.json")
        ok_res, bad_res = await asyncio.gather(
            AstrBotExporter(ok_db, config_path=cfg).export_all(str(temp_backup_dir)),
            AstrBotExporter(bad_db, config_path=cfg).export_all(str(temp_backup_dir)),
            return_exceptions=True,
        )
        assert isinstance(bad_res, RuntimeError)
        assert isinstance(ok_res, str) and list(temp_backup_dir.glob("*.zip")) == [Path(ok_res)]

    @pytest.mark.asyncio
    async def test_export_all_streams_sqlite_off_event_loop(
        self, temp_backup_dir, tmp_path, monkeypatch
    ):
        """SQLite streaming runs off the event loop with consistent WAL snapshot."""
        import threading
        from datetime import UTC

        source, target = (
            SQLiteDatabase(str(tmp_path / "source.db")),
            SQLiteDatabase(str(tmp_path / "target.db")),
        )
        monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
        monkeypatch.setattr("astrbot.core.backup.exporter.MAIN_DB_STREAM_BATCH_SIZE", 5)
        monkeypatch.setattr("astrbot.core.backup.exporter.get_backup_directories", lambda: {})
        monkeypatch.setattr("astrbot.core.backup.importer.get_backup_directories", lambda: {})
        try:
            now = datetime.now(UTC)
            async with source.get_db() as s, s.begin():
                for i in range(12):
                    s.add(po.PlatformStat(timestamp=now, platform_id=f"p{i}", platform_type="qq", count=i))
                s.add(po.Preference(scope="global", scope_id="global", key="before", value={"label": "中文"}))

            exporter = AstrBotExporter(source, config_path=str(tmp_path / "missing.json"))
            loop, loop_tid = asyncio.get_running_loop(), threading.get_ident()
            worker_tids, reached, allow, orig = set(), asyncio.Event(), threading.Event(), exporter._model_to_dict

            def gated(record):
                worker_tids.add(threading.get_ident())
                if not reached.is_set():
                    loop.call_soon_threadsafe(reached.set)
                    assert allow.wait(timeout=5.0), "Event loop was blocked"
                return orig(record)

            monkeypatch.setattr(exporter, "_model_to_dict", gated)
            stages: list[str] = []

            async def on_progress(stage, *_):
                stages.append(stage)

            task = asyncio.create_task(exporter.export_all(str(temp_backup_dir), on_progress))
            try:
                await asyncio.wait_for(reached.wait(), timeout=5.0)
                async with source.get_db() as s, s.begin():
                    s.add(po.Preference(scope="global", scope_id="global", key="after", value={"v": 2}))
                allow.set()
                zip_path = await task
            finally:
                allow.set()
                if not task.done():
                    await asyncio.gather(task, return_exceptions=True)

            assert worker_tids and loop_tid not in worker_tids
            assert "main_db" in stages and "manifest" in stages
            with zipfile.ZipFile(zip_path, "r") as zf:
                manifest = json.loads(zf.read("manifest.json"))
                raw = zf.read("databases/main_db.json")
                assert manifest["statistics"]["main_db"]["platform_stats"] == 12
                assert manifest["statistics"]["main_db"]["preferences"] == 1
                assert manifest["checksums"]["databases/main_db.json"] == "sha256:" + hashlib.sha256(raw).hexdigest()

            res = await AstrBotImporter(target, config_path=str(tmp_path / "missing.json")).import_all(zip_path)
            assert res.success, res.errors
            async with target.get_db() as s:
                assert len((await s.execute(select(po.PlatformStat))).scalars().all()) == 12
                prefs = (await s.execute(select(po.Preference))).scalars().all()
                assert {r.key: r.value for r in prefs} == {"before": {"label": "中文"}}
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    async def test_export_all_cancellation_cleans_up_partial_zip(
        self, temp_backup_dir, tmp_path, monkeypatch
    ):
        """Cancelling an in-flight export waits for worker exit and removes partial ZIP."""
        import threading

        source = SQLiteDatabase(str(tmp_path / "source.db"))
        monkeypatch.setattr("astrbot.core.backup.exporter.MAIN_DB_STREAM_BATCH_SIZE", 2)
        monkeypatch.setattr("astrbot.core.backup.exporter.get_backup_directories", lambda: {})
        try:
            async with source.get_db() as s, s.begin():
                for i in range(6):
                    s.add(po.Preference(scope="global", scope_id="global", key=f"c{i}", value={"i": i}))

            exporter = AstrBotExporter(source, config_path=str(tmp_path / "missing.json"))
            loop = asyncio.get_running_loop()
            reached, allow, exited = asyncio.Event(), threading.Event(), threading.Event()
            orig_dump, orig_sync = exporter._model_to_dict, exporter._export_all_sync

            def tracked_sync(*args, **kwargs):
                try:
                    return orig_sync(*args, **kwargs)
                finally:
                    exited.set()

            def gated(record):
                if not reached.is_set():
                    loop.call_soon_threadsafe(reached.set)
                    allow.wait(timeout=5.0)
                return orig_dump(record)

            monkeypatch.setattr(exporter, "_export_all_sync", tracked_sync)
            monkeypatch.setattr(exporter, "_model_to_dict", gated)

            task = asyncio.create_task(exporter.export_all(str(temp_backup_dir)))
            try:
                await asyncio.wait_for(reached.wait(), timeout=5.0)
                task.cancel()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                assert not task.done() and not exited.is_set()
                allow.set()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert exited.is_set()
                assert list(temp_backup_dir.glob("*.zip")) == []
            finally:
                allow.set()
                if not task.done():
                    await asyncio.gather(task, return_exceptions=True)
        finally:
            await source.engine.dispose()


class TestAstrBotImporter:
    """AstrBotImporter 类测试"""

    def test_init(self, mock_main_db, mock_kb_manager, temp_data_dir):
        """测试初始化"""
        importer = AstrBotImporter(
            main_db=mock_main_db,
            kb_manager=mock_kb_manager,
            config_path=str(temp_data_dir / "cmd_config.json"),
        )
        assert importer.main_db is mock_main_db
        assert importer.kb_manager is mock_kb_manager

    def test_validate_version_match(self):
        """测试版本匹配验证"""
        importer = AstrBotImporter(main_db=MagicMock())

        manifest = {"astrbot_version": VERSION}
        # 不应该抛出异常
        importer._validate_version(manifest)

    def test_validate_version_major_diff_rejected(self):
        """测试主版本不同被拒绝"""
        importer = AstrBotImporter(main_db=MagicMock())

        # 使用一个明显不同的主版本
        manifest = {"astrbot_version": "0.0.1"}
        with pytest.raises(ValueError, match="主版本不兼容"):
            importer._validate_version(manifest)

    def test_validate_version_minor_diff_allowed(self):
        """测试小版本不同被允许（仅警告）"""
        importer = AstrBotImporter(main_db=MagicMock())

        # 获取当前主版本
        major_version = _get_major_version(VERSION)
        # 构造一个同主版本但小版本不同的版本
        minor_diff_version = f"{major_version}.999"
        manifest = {"astrbot_version": minor_diff_version}
        # 不应该抛出异常
        importer._validate_version(manifest)

    def test_validate_version_missing(self):
        """测试缺少版本信息"""
        importer = AstrBotImporter(main_db=MagicMock())

        manifest = {}
        with pytest.raises(ValueError, match="缺少版本信息"):
            importer._validate_version(manifest)

    def test_convert_datetime_fields(self):
        """测试 datetime 字段转换"""
        importer = AstrBotImporter(main_db=MagicMock())

        # 使用 ConversationV2 作为测试模型（它有 created_at 和 updated_at 字段）
        row = {
            "conversation_id": "test-123",
            "platform_id": "test",
            "user_id": "user1",
            "created_at": "2024-01-01T12:00:00",
            "updated_at": "2024-01-01T12:00:00",
        }

        result = importer._convert_datetime_fields(row, ConversationV2)

        # created_at 应该被转换为 datetime 对象
        assert isinstance(result["created_at"], datetime)
        assert isinstance(result["updated_at"], datetime)

    def test_merge_platform_stats_rows(self):
        """测试 platform_stats 重复键会在导入前聚合"""
        importer = AstrBotImporter(main_db=MagicMock())
        rows = [
            {
                "id": 1,
                "timestamp": "2025-12-13T20:00:00Z",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 14,
            },
            {
                "id": 80,
                "timestamp": "2025-12-13T20:00:00+00:00",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 3,
            },
            {
                "id": 81,
                "timestamp": "2025-12-13T20:00:00",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 2,
            },
            {
                "id": 2,
                "timestamp": "2025-12-13T21:00:00",
                "platform_id": "aiocqhttp",
                "platform_type": "unknown",
                "count": 1,
            },
        ]

        merged_rows = importer._merge_platform_stats_rows(rows)
        duplicate_count = len(rows) - len(merged_rows)

        assert duplicate_count == 2
        assert len(merged_rows) == 2
        webchat_row = next(
            (
                r
                for r in merged_rows
                if r.get("timestamp") == "2025-12-13T20:00:00+00:00"
                and r.get("platform_id") == "webchat"
                and r.get("platform_type") == "unknown"
            ),
            None,
        )
        assert webchat_row is not None
        assert webchat_row["timestamp"] == "2025-12-13T20:00:00+00:00"
        assert webchat_row["platform_id"] == "webchat"
        assert webchat_row["platform_type"] == "unknown"
        assert webchat_row["count"] == 19

        aiocq_row = next(
            (
                r
                for r in merged_rows
                if r.get("platform_id") == "aiocqhttp"
                and r.get("platform_type") == "unknown"
            ),
            None,
        )
        assert aiocq_row is not None
        assert aiocq_row["timestamp"] == "2025-12-13T21:00:00+00:00"

    def test_merge_platform_stats_rows_normalizes_naive_timestamp_to_utc(self):
        """测试 platform_stats 合并前会将 naive timestamp 标准化为 UTC 偏移"""
        importer = AstrBotImporter(main_db=MagicMock())

        rows = [
            {
                "timestamp": "2025-12-13T21:00:00",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 1,
            },
            {
                "timestamp": datetime(2025, 12, 13, 22, 0, 0),
                "platform_id": "telegram",
                "platform_type": "unknown",
                "count": 1,
            },
        ]

        merged_rows = importer._merge_platform_stats_rows(rows)
        assert len(merged_rows) == 2
        by_platform = {row["platform_id"]: row for row in merged_rows}
        assert by_platform["webchat"]["timestamp"] == "2025-12-13T21:00:00+00:00"
        assert by_platform["telegram"]["timestamp"] == "2025-12-13T22:00:00+00:00"

    def test_merge_platform_stats_rows_warns_on_invalid_count(self):
        """测试 platform_stats count 非法时会告警并按 0 处理（含上限）"""
        importer = AstrBotImporter(main_db=MagicMock())
        with patch("astrbot.core.backup.importer.logger.warning") as warning_mock:
            rows = [
                {
                    "timestamp": "2025-12-13T20:00:00+00:00",
                    "platform_id": "webchat",
                    "platform_type": "unknown",
                    "count": 5,
                },
                {
                    "timestamp": "2025-12-13T20:00:00Z",
                    "platform_id": "webchat",
                    "platform_type": "unknown",
                    "count": "bad-count",
                },
            ]
            merged_rows = importer._merge_platform_stats_rows(rows)
            duplicate_count = len(rows) - len(merged_rows)
            assert duplicate_count == 1
            assert len(merged_rows) == 1
            assert merged_rows[0]["count"] == 5
            assert warning_mock.call_count == 1

            warning_mock.reset_mock()

            rows_existing_invalid = [
                {
                    "timestamp": "2025-12-13T21:00:00+00:00",
                    "platform_id": "webchat",
                    "platform_type": "unknown",
                    "count": "bad-count",
                },
                {
                    "timestamp": "2025-12-13T21:00:00Z",
                    "platform_id": "webchat",
                    "platform_type": "unknown",
                    "count": 7,
                },
            ]
            merged_rows = importer._merge_platform_stats_rows(rows_existing_invalid)
            duplicate_count = len(rows_existing_invalid) - len(merged_rows)
            assert duplicate_count == 1
            assert len(merged_rows) == 1
            assert merged_rows[0]["count"] == 7
            assert warning_mock.call_count == 1

            warning_mock.reset_mock()

            many_invalid_rows = [
                {
                    "timestamp": "2025-12-13T22:00:00+00:00",
                    "platform_id": "webchat",
                    "platform_type": "unknown",
                    "count": 1,
                },
                *[
                    {
                        "timestamp": "2025-12-13T22:00:00Z",
                        "platform_id": "webchat",
                        "platform_type": "unknown",
                        "count": "bad-count",
                    }
                    for _ in range(PLATFORM_STATS_INVALID_COUNT_WARN_LIMIT + 5)
                ],
            ]
            importer._merge_platform_stats_rows(many_invalid_rows)
            assert (
                warning_mock.call_count == PLATFORM_STATS_INVALID_COUNT_WARN_LIMIT + 1
            )
            assert any(
                "告警已达到上限" in str(call.args[0])
                for call in warning_mock.call_args_list
            )

            warning_mock.reset_mock()

            single_invalid_row = [
                {
                    "timestamp": "2025-12-13T23:00:00+00:00",
                    "platform_id": "telegram",
                    "platform_type": "unknown",
                    "count": "still-bad",
                },
            ]
            merged_rows = importer._merge_platform_stats_rows(single_invalid_row)
            duplicate_count = len(single_invalid_row) - len(merged_rows)
            assert duplicate_count == 0
            assert len(merged_rows) == 1
            assert merged_rows[0]["count"] == 0
            assert warning_mock.call_count == 1

    def test_merge_platform_stats_rows_keeps_invalid_timestamps_distinct(self):
        """测试空/非法 timestamp 不参与聚合，避免误合并"""
        importer = AstrBotImporter(main_db=MagicMock())
        rows = [
            {
                "timestamp": "",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 2,
            },
            {
                "timestamp": "not-a-datetime",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 3,
            },
            {
                "timestamp": "not-a-datetime",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 4,
            },
        ]

        merged_rows = importer._merge_platform_stats_rows(rows)
        duplicate_count = len(rows) - len(merged_rows)

        assert duplicate_count == 0
        assert len(merged_rows) == 3
        assert [row["count"] for row in merged_rows] == [2, 3, 4]

    def test_merge_platform_stats_rows_keeps_non_string_platform_keys_distinct(self):
        """测试非字符串 platform_id/platform_type 不参与聚合"""
        importer = AstrBotImporter(main_db=MagicMock())
        rows = [
            {
                "timestamp": "2025-12-13T20:00:00+00:00",
                "platform_id": None,
                "platform_type": "unknown",
                "count": 2,
            },
            {
                "timestamp": "2025-12-13T20:00:00Z",
                "platform_id": None,
                "platform_type": "unknown",
                "count": 3,
            },
            {
                "timestamp": "2025-12-13T20:00:00+00:00",
                "platform_id": "webchat",
                "platform_type": 1,
                "count": 4,
            },
            {
                "timestamp": "2025-12-13T20:00:00Z",
                "platform_id": "webchat",
                "platform_type": 1,
                "count": 5,
            },
        ]

        merged_rows = importer._merge_platform_stats_rows(rows)
        duplicate_count = len(rows) - len(merged_rows)

        assert duplicate_count == 0
        assert len(merged_rows) == 4

    def test_merge_platform_stats_rows_preserves_input_order(self):
        """测试 platform_stats 聚合后仍保持输入顺序（按首次出现位置）"""
        importer = AstrBotImporter(main_db=MagicMock())
        rows = [
            {
                "id": 1,
                "timestamp": "2025-12-13T20:00:00Z",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 2,
            },
            {
                "id": 2,
                "timestamp": "",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 3,
            },
            {
                "id": 3,
                "timestamp": "2025-12-13T20:00:00+00:00",
                "platform_id": "webchat",
                "platform_type": "unknown",
                "count": 5,
            },
            {
                "id": 4,
                "timestamp": "2025-12-13T21:00:00+00:00",
                "platform_id": "telegram",
                "platform_type": "unknown",
                "count": 7,
            },
        ]

        merged_rows = importer._merge_platform_stats_rows(rows)

        assert len(merged_rows) == 3
        assert [row["id"] for row in merged_rows] == [1, 2, 4]
        assert merged_rows[0]["count"] == 7

    @pytest.mark.asyncio
    async def test_import_file_not_exists(self, mock_main_db, tmp_path):
        """测试导入不存在的文件"""
        importer = AstrBotImporter(main_db=mock_main_db)

        result = await importer.import_all(str(tmp_path / "nonexistent.zip"))

        assert result.success is False
        assert any("不存在" in err for err in result.errors)

    @pytest.mark.asyncio
    async def test_attachment_relocation_rejects_symlink_escape(
        self, mock_main_db, tmp_path, require_symlink
    ):
        """Reject relocated attachment writes escaping the target directory."""
        attachment_dir = tmp_path / "attachments"
        attachment_dir.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_bytes(b"keep")
        (attachment_dir / "test-id.txt").symlink_to(outside)
        archive = tmp_path / "backup.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("files/attachments/test-id.txt", "replacement")

        importer = AstrBotImporter(mock_main_db, config_path=str(tmp_path / "cmd_config.json"))
        result = ImportResult()
        with zipfile.ZipFile(archive) as zf:
            count = await importer._import_attachments(
                zf, [{"attachment_id": "test-id", "path": "/old/attachments/uploaded.txt"}], result
            )

        assert count == 0
        assert not result.success and any("outside" in e for e in result.errors)
        assert outside.read_bytes() == b"keep"
        mock_main_db.get_db.assert_not_called()

    @pytest.mark.asyncio
    async def test_import_invalid_zip(self, mock_main_db, tmp_path):
        """测试导入无效的 ZIP 文件"""
        # 创建一个无效的文件
        invalid_zip = tmp_path / "invalid.zip"
        invalid_zip.write_text("not a zip file")

        importer = AstrBotImporter(main_db=mock_main_db)
        result = await importer.import_all(str(invalid_zip))

        assert result.success is False
        assert any("无效" in err or "ZIP" in err for err in result.errors)

    @pytest.mark.asyncio
    async def test_import_missing_manifest(self, mock_main_db, tmp_path):
        """测试导入缺少 manifest 的 ZIP 文件"""
        # 创建一个没有 manifest 的 ZIP 文件
        zip_path = tmp_path / "no_manifest.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("test.txt", "test content")

        importer = AstrBotImporter(main_db=mock_main_db)
        result = await importer.import_all(str(zip_path))

        assert result.success is False
        assert any("manifest" in err.lower() for err in result.errors)

    @pytest.mark.asyncio
    async def test_import_major_version_mismatch(self, mock_main_db, tmp_path):
        """测试导入主版本不匹配的备份"""
        # 创建一个主版本不匹配的备份
        zip_path = tmp_path / "old_version.zip"
        manifest = {
            "version": "1.0",
            "astrbot_version": "0.0.1",  # 主版本不同
            "tables": {"main_db": []},
        }

        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))

        importer = AstrBotImporter(main_db=mock_main_db)
        result = await importer.import_all(str(zip_path))

        assert result.success is False
        assert any("主版本不兼容" in err for err in result.errors)

    @pytest.mark.asyncio
    async def test_import_replace_fails_when_clear_main_db_fails(self, tmp_path):
        """Replace mode aborts cleanly and preserves existing rows if clear fails."""
        db = SQLiteDatabase(str(tmp_path / "main.db"))
        await db.initialize()
        try:
            async with db.get_db() as s, s.begin():
                s.add(UmoAlias(umo="keep", creator_sender_id="u1", user_alias="a"))
            zp = tmp_path / "b.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"version": "1.1", "astrbot_version": VERSION}))
                zf.writestr("databases/main_db.json", json.dumps({"platform_stats": []}))
            imp = AstrBotImporter(main_db=db)
            imp._clear_main_db = AsyncMock(side_effect=DatabaseClearError("locked"))
            res = await imp.import_all(str(zp), mode="replace")
            assert not res.success and any("清空主数据库失败" in e for e in res.errors)
            async with db.get_db() as s:
                assert [r.umo for r in (await s.execute(select(UmoAlias))).scalars()] == ["keep"]
        finally:
            await db.engine.dispose()


class TestBackupListing:
    """Backup listing must use metadata from the archive it actually read."""

    @pytest.mark.parametrize("valid_zip", [False, True])
    def test_list_backups_skips_archive_without_readable_manifest(
        self, temp_backup_dir, monkeypatch, valid_zip
    ):
        """Unreadable archives and archives without manifests are omitted."""
        invalid = temp_backup_dir / "invalid.zip"
        if valid_zip:
            with zipfile.ZipFile(invalid, "w") as archive:
                archive.writestr("not-manifest.txt", "payload")
        else:
            invalid.write_bytes(b"not a zip archive")

        survivor = temp_backup_dir / "survivor.zip"
        with zipfile.ZipFile(survivor, "w") as archive:
            archive.writestr(
                "manifest.json",
                json.dumps({"origin": "exported", "astrbot_version": "4.0.0"}),
            )

        service = BackupService.__new__(BackupService)
        service.backup_dir = str(temp_backup_dir)
        monkeypatch.setattr(
            BackupService, "ensure_cleanup_task_started", lambda self: None
        )

        result = service.list_backups(page=1, page_size=10)

        assert [item["filename"] for item in result["items"]] == ["survivor.zip"]
        assert result["total"] == 1

    @pytest.mark.parametrize("replace_archive", [False, True])
    def test_list_backups_skips_archive_changed_after_manifest_read(
        self, temp_backup_dir, monkeypatch, replace_archive
    ):
        """A vanished or replaced archive must not produce a stale listing row."""
        victim = temp_backup_dir / "victim.zip"
        survivor = temp_backup_dir / "survivor.zip"
        for path in (victim, survivor):
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "origin": "exported",
                            "astrbot_version": "4.0.0",
                        }
                    ),
                )

        service = BackupService.__new__(BackupService)
        service.backup_dir = str(temp_backup_dir)
        monkeypatch.setattr(
            BackupService, "ensure_cleanup_task_started", lambda self: None
        )

        manifest_read = False
        real_read = zipfile.ZipFile.read

        def read_then_race(archive, name, *args, **kwargs):
            nonlocal manifest_read
            data = real_read(archive, name, *args, **kwargs)
            if name == "manifest.json" and Path(archive.filename).name == victim.name:
                manifest_read = True
            return data

        real_stat = os.stat

        def racing_stat(path, *args, **kwargs):
            if manifest_read and os.fspath(path) == str(victim):
                if not replace_archive:
                    raise FileNotFoundError(2, "No such file or directory", str(path))
                values = list(real_stat(path, *args, **kwargs))
                values[1] += 1
                return os.stat_result(values)
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(zipfile.ZipFile, "read", read_then_race)
        monkeypatch.setattr(os, "stat", racing_stat)

        result = service.list_backups(page=1, page_size=10)

        assert [item["filename"] for item in result["items"]] == ["survivor.zip"]
        assert result["total"] == 1


class TestSecureFilename:
    """安全文件名函数测试"""

    def test_secure_filename_normal(self):
        """测试正常文件名"""
        assert secure_filename("backup.zip") == "backup.zip"
        assert secure_filename("my_backup_2024.zip") == "my_backup_2024.zip"

    def test_secure_filename_path_traversal(self):
        """测试路径遍历攻击"""
        assert ".." not in secure_filename("../../../etc/passwd")
        assert "/" not in secure_filename("/etc/passwd")
        assert "\\" not in secure_filename("..\\..\\windows\\system32")

    def test_secure_filename_with_path(self):
        """测试带路径的文件名"""
        result = secure_filename("/path/to/backup.zip")
        assert result == "backup.zip"

        result = secure_filename("C:\\Users\\test\\backup.zip")
        assert result == "backup.zip"

    def test_secure_filename_special_chars(self):
        """测试特殊字符"""
        result = secure_filename('backup<>:"|?*.zip')
        # 特殊字符应被替换为下划线
        assert "<" not in result
        assert ">" not in result
        assert ":" not in result
        assert '"' not in result
        assert "|" not in result
        assert "?" not in result
        assert "*" not in result

    def test_secure_filename_hidden_file(self):
        """测试隐藏文件（前导点）"""
        result = secure_filename(".hidden_backup.zip")
        assert not result.startswith(".")

    def test_secure_filename_empty(self):
        """测试空文件名"""
        assert secure_filename("") == "backup"
        assert secure_filename("...") == "backup"

    def test_generate_unique_filename(self):
        """测试生成唯一文件名"""
        result = generate_unique_filename("backup.zip")
        # 应包含原文件名和时间戳后缀
        assert result.startswith("backup_")
        assert result.endswith(".zip")
        # 应包含时间戳格式 YYYYMMDD_HHMMSS
        assert re.search(r"backup_\d{8}_\d{6}\.zip", result)

    def test_generate_unique_filename_with_complex_name(self):
        """测试复杂文件名生成唯一文件名"""
        result = generate_unique_filename("my_backup_file.zip")
        # 应在原文件名后添加时间戳
        assert result.startswith("my_backup_file_")
        assert result.endswith(".zip")
        assert re.search(r"my_backup_file_\d{8}_\d{6}\.zip", result)


class TestVersionComparison:
    """版本比较函数测试 - 使用 VersionComparator"""

    def test_get_major_version_simple(self):
        """测试提取简单主版本号"""
        assert _get_major_version("1.0") == "1.0"
        assert _get_major_version("2.1") == "2.1"
        assert _get_major_version("4.9.1") == "4.9"

    def test_get_major_version_with_prefix(self):
        """测试带 v 前缀的版本号"""
        assert _get_major_version("v1.0") == "1.0"
        assert _get_major_version("V4.9.1") == "4.9"

    def test_get_major_version_with_prerelease(self):
        """测试带预发布标签的版本号"""
        assert _get_major_version("4.9.1-beta") == "4.9"
        assert _get_major_version("4.9.1-alpha.1") == "4.9"
        assert _get_major_version("4.9.1+build123") == "4.9"

    def test_get_major_version_single_part(self):
        """测试单部分版本号"""
        assert _get_major_version("1") == "1.0"

    def test_get_major_version_empty(self):
        """测试空版本号"""
        assert _get_major_version("") == "0.0"

    def test_compare_versions_equal(self):
        """测试版本相等"""
        assert VersionComparator.compare_version("1.0", "1.0") == 0
        assert VersionComparator.compare_version("1.0.0", "1.0") == 0
        assert VersionComparator.compare_version("2.10", "2.10") == 0

    def test_compare_versions_less_than(self):
        """测试版本小于"""
        assert VersionComparator.compare_version("1.0", "1.1") == -1
        assert (
            VersionComparator.compare_version("1.9", "1.10") == -1
        )  # 关键测试：多位数版本比较
        assert VersionComparator.compare_version("1.2", "1.10") == -1
        assert VersionComparator.compare_version("1.0", "2.0") == -1

    def test_compare_versions_greater_than(self):
        """测试版本大于"""
        assert VersionComparator.compare_version("1.1", "1.0") == 1
        assert (
            VersionComparator.compare_version("1.10", "1.9") == 1
        )  # 关键测试：多位数版本比较
        assert VersionComparator.compare_version("1.10", "1.2") == 1
        assert VersionComparator.compare_version("2.0", "1.0") == 1

    def test_compare_versions_different_lengths(self):
        """测试不同长度版本比较"""
        assert VersionComparator.compare_version("1.0", "1.0.0") == 0
        assert VersionComparator.compare_version("1.0", "1.0.1") == -1
        assert VersionComparator.compare_version("1.0.1", "1.0") == 1

    def test_compare_versions_prerelease(self):
        """测试预发布版本比较"""
        # 预发布版本低于正式版本
        assert VersionComparator.compare_version("1.0.0-alpha", "1.0.0") == -1
        assert VersionComparator.compare_version("1.0.0", "1.0.0-beta") == 1
        # alpha < beta
        assert VersionComparator.compare_version("1.0.0-alpha", "1.0.0-beta") == -1


class TestImportPreCheckResult:
    """ImportPreCheckResult 类测试"""

    def test_init_default_values(self):
        """测试默认值初始化"""
        result = ImportPreCheckResult()
        assert result.valid is False
        assert result.can_import is False
        assert result.version_status == ""
        assert result.backup_version == ""
        assert result.current_version == VERSION
        assert result.confirm_message == ""
        assert result.warnings == []
        assert result.error == ""
        assert result.backup_summary == {}

    def test_to_dict(self):
        """测试转换为字典"""
        result = ImportPreCheckResult(
            valid=True,
            can_import=True,
            version_status="match",
            backup_version="4.9.0",
            confirm_message="确认导入？",
            warnings=["警告1"],
            backup_summary={"tables": ["table1"]},
        )

        d = result.to_dict()
        assert d["valid"] is True
        assert d["can_import"] is True
        assert d["version_status"] == "match"
        assert d["backup_version"] == "4.9.0"
        assert d["confirm_message"] == "确认导入？"
        assert "警告1" in d["warnings"]
        assert d["backup_summary"]["tables"] == ["table1"]


class TestPreCheck:
    """预检查功能测试"""

    def test_pre_check_file_not_exists(self, mock_main_db):
        """测试预检查不存在的文件"""
        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer.pre_check("/nonexistent/file.zip")

        assert result.valid is False
        assert "不存在" in result.error

    def test_pre_check_invalid_zip(self, mock_main_db, tmp_path):
        """测试预检查无效的 ZIP 文件"""
        invalid_zip = tmp_path / "invalid.zip"
        invalid_zip.write_text("not a zip file")

        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer.pre_check(str(invalid_zip))

        assert result.valid is False
        assert "ZIP" in result.error or "无效" in result.error

    def test_pre_check_missing_manifest(self, mock_main_db, tmp_path):
        """测试预检查缺少 manifest 的 ZIP 文件"""
        zip_path = tmp_path / "no_manifest.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("test.txt", "test content")

        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer.pre_check(str(zip_path))

        assert result.valid is False
        assert "manifest" in result.error.lower()

    def test_pre_check_version_match(self, mock_main_db, tmp_path):
        """测试预检查版本匹配"""
        zip_path = tmp_path / "backup.zip"
        manifest = {
            "version": "1.1",
            "astrbot_version": VERSION,
            "created_at": "2024-01-01T12:00:00",
            "tables": {"platform_stats": 1},
            "has_knowledge_bases": True,
            "has_config": True,
            "directories": ["plugins"],
        }

        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))

        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer.pre_check(str(zip_path))

        assert result.valid is True
        assert result.can_import is True
        assert result.version_status == "match"
        assert result.backup_version == VERSION
        # confirm_message 现在由前端生成，后端不再生成
        assert result.backup_summary["has_knowledge_bases"] is True

    def test_pre_check_minor_version_diff(self, mock_main_db, tmp_path):
        """测试预检查小版本差异"""
        # 构造一个同主版本但小版本不同的版本
        major_version = _get_major_version(VERSION)
        minor_diff_version = f"{major_version}.999"

        zip_path = tmp_path / "backup.zip"
        manifest = {
            "version": "1.1",
            "astrbot_version": minor_diff_version,
            "created_at": "2024-01-01T12:00:00",
            "tables": {},
        }

        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))

        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer.pre_check(str(zip_path))

        assert result.valid is True
        assert result.can_import is True
        assert result.version_status == "minor_diff"
        # 版本消息由前端 i18n 生成，后端 warnings 列表不再包含版本相关消息
        # warnings 列表保留用于其他非版本相关的警告

    def test_pre_check_major_version_diff(self, mock_main_db, tmp_path):
        """测试预检查主版本差异"""
        zip_path = tmp_path / "backup.zip"
        manifest = {
            "version": "1.1",
            "astrbot_version": "0.0.1",  # 主版本不同
            "created_at": "2024-01-01T12:00:00",
            "tables": {},
        }

        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))

        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer.pre_check(str(zip_path))

        assert result.valid is True  # 文件有效
        assert result.can_import is False  # 但不能导入
        assert result.version_status == "major_diff"
        # 版本消息由前端 i18n 生成，后端 warnings 列表不再包含版本相关消息


class TestVersionCompatibility:
    """版本兼容性检查测试"""

    def test_check_version_compatibility_match(self, mock_main_db):
        """测试版本完全匹配"""
        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer._check_version_compatibility(VERSION)

        assert result["status"] == "match"
        assert result["can_import"] is True

    def test_check_version_compatibility_minor_diff(self, mock_main_db):
        """测试小版本差异"""
        major_version = _get_major_version(VERSION)
        minor_diff_version = f"{major_version}.999"

        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer._check_version_compatibility(minor_diff_version)

        assert result["status"] == "minor_diff"
        assert result["can_import"] is True

    def test_check_version_compatibility_major_diff(self, mock_main_db):
        """测试主版本差异"""
        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer._check_version_compatibility("0.0.1")

        assert result["status"] == "major_diff"
        assert result["can_import"] is False

    def test_check_version_compatibility_empty_version(self, mock_main_db):
        """测试空版本号"""
        importer = AstrBotImporter(main_db=mock_main_db)
        result = importer._check_version_compatibility("")

        assert result["status"] == "major_diff"
        assert result["can_import"] is False


class TestModelMappings:
    """测试模型映射配置"""

    def test_main_db_models_not_empty(self):
        """测试主数据库模型映射非空"""
        assert len(MAIN_DB_MODELS) > 0

    def test_all_main_db_models_have_a_backup_policy(self):
        """Require each main database table to be backed up or explicitly excluded."""
        models = {
            model.__tablename__: model
            for model in vars(po).values()
            if isinstance(model, type)
            and issubclass(model, SQLModel)
            and "__table__" in vars(model)
        }
        # The V2 mapping is retained only for migration and legacy backup imports.
        assert models.pop("conversations") is ConversationV2
        assert MAIN_DB_MODELS.keys().isdisjoint(EXCLUDED_MAIN_DB_MODELS)
        assert models == MAIN_DB_MODELS | EXCLUDED_MAIN_DB_MODELS
        assert EXCLUDED_MAIN_DB_MODELS == {
            "dashboard_trusted_devices": DashboardTrustedDevice,
        }

    def test_main_db_models_contain_expected_tables(self):
        """测试主数据库模型映射包含预期的表"""
        expected_tables = [
            "platform_stats",
            "conversations_v3",
            "conversation_events",
            "personas",
            "preferences",
            "chatui_projects",
            "session_project_relations",
            "attachments",
        ]
        for table in expected_tables:
            assert table in MAIN_DB_MODELS, f"Missing table: {table}"

    def test_kb_metadata_models_not_empty(self):
        """测试知识库元数据模型映射非空"""
        assert len(KB_METADATA_MODELS) > 0

    def test_kb_metadata_models_contain_expected_tables(self):
        """测试知识库元数据模型映射包含预期的表"""
        expected_tables = [
            "knowledge_bases",
            "kb_documents",
            "kb_media",
        ]
        for table in expected_tables:
            assert table in KB_METADATA_MODELS, f"Missing table: {table}"


class TestBackupIntegration:
    """备份集成测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("relocate", [False, True], ids=["same-root", "new-root"])
    async def test_attachment_restore_paths(self, tmp_path, monkeypatch, relocate):
        """Restore attachment bytes and update database paths after relocation."""
        src_root = tmp_path / "source"
        dst_root = tmp_path / "target" if relocate else src_root
        src_data, dst_data = src_root / "data", dst_root / "data"
        original = src_data / "attachments" / "uploaded.txt"
        original.parent.mkdir(parents=True)
        dst_data.mkdir(parents=True, exist_ok=True)
        original.write_bytes(b"attachment payload")
        source, target = (
            SQLiteDatabase(str(src_data / "source.db")),
            SQLiteDatabase(str(dst_data / "target.db")),
        )
        try:
            monkeypatch.setenv("ASTRBOT_ROOT", str(src_root))
            attachment = await source.insert_attachment(str(original), "file", "text/plain")
            archive = await AstrBotExporter(
                source, config_path=str(src_data / "cmd_config.json")
            ).export_all(output_dir=str(tmp_path / "backups"))
            original.unlink()

            monkeypatch.setenv("ASTRBOT_ROOT", str(dst_root))
            result = await AstrBotImporter(
                target, config_path=str(dst_data / "cmd_config.json")
            ).import_all(archive)

            assert result.success and result.warnings == []
            assert result.imported_files["attachments"] == 1
            restored = await target.get_attachment_by_id(attachment.attachment_id)
            restored_path = Path(restored.path)
            assert restored_path.is_relative_to(dst_data / "attachments")
            assert restored_path.read_bytes() == b"attachment payload"
            assert (not original.exists()) if relocate else (restored_path == original)
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("model", "data"),
        [
            (
                AgentConfigRecord,
                {
                    "config_id": "c584220d-a53c-4499-89ad-0724d6f8ab2e",
                    "name": "Researcher",
                    "description": "Research delegated tasks",
                    "enabled": False,
                    "runtime": "astrbot",
                    "config": {
                        "persona": {"persona_id": "researcher"},
                        "model": {"provider_id": "chat-provider"},
                    },
                },
            ),
            (
                UmoAlias,
                {
                    "umo": "qq:GroupMessage:123",
                    "creator_sender_id": "admin",
                    "auto_name": "Original group name",
                    "user_alias": "Team chat",
                },
            ),
            (
                UmoSender,
                {
                    "umo": "qq:GroupMessage:123",
                    "sender_id": "456",
                    "sender_name": "Alice",
                },
            ),
            (
                ProviderStat,
                {
                    "umo": "qq:GroupMessage:123",
                    "conversation_id": "conversation-1",
                    "provider_id": "provider-1",
                    "provider_model": "model-1",
                    "status": "completed",
                    "token_input_other": 120,
                    "token_input_cached": 80,
                    "token_output": 40,
                    "start_time": 10.0,
                    "end_time": 12.5,
                    "time_to_first_token": 0.5,
                },
            ),
            (
                ApiKey,
                {
                    "name": "External client",
                    "key_id": "key-1",
                    "key_hash": "a" * 64,
                    "key_prefix": "ab_test",
                    "scopes": ["chat", "sessions"],
                    "created_by": "admin",
                    "last_used_at": datetime(2026, 1, 1),
                    "expires_at": datetime(2099, 1, 1),
                },
            ),
            (
                ApiKey,
                {
                    "name": "Revoked client",
                    "key_id": "key-2",
                    "key_hash": "b" * 64,
                    "key_prefix": "ab_revoked",
                    "scopes": [],
                    "created_by": "admin",
                    "revoked_at": datetime(2026, 1, 1),
                },
            ),
        ],
        ids=[
            "agent-config", "umo-alias", "umo-sender", "provider-stats",
            "api-key", "revoked-api-key",
        ],
    )
    async def test_persistent_models_roundtrip(
        self, tmp_path, monkeypatch, model, data
    ):
        """Preserve persistent records and replace existing target rows.

        Args:
            tmp_path: Temporary directory for SQLite databases and the archive.
            monkeypatch: Fixture used to isolate the AstrBot data directory.
            model: Model whose backup behavior is under test.
            data: Persisted field values to preserve through the archive.
        """
        monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
        source = SQLiteDatabase(str(tmp_path / "source.db"))
        target = SQLiteDatabase(str(tmp_path / "target.db"))
        try:
            async with source.get_db() as session:
                async with session.begin():
                    session.add(model(**data))
            async with source.get_db() as session:
                expected = (
                    (await session.execute(select(model))).scalar_one().model_dump()
                )
            async with target.get_db() as session:
                async with session.begin():
                    primary_key = next(iter(model.__table__.primary_key)).name
                    stale_key = (
                        "stale-record" if isinstance(data.get(primary_key), str) else 999
                    )
                    session.add(model(**(data | {primary_key: stale_key})))
            exporter = AstrBotExporter(
                main_db=source, config_path=str(tmp_path / "missing-config.json")
            )
            zip_path = await exporter.export_all(output_dir=str(tmp_path / "backups"))

            result = await AstrBotImporter(main_db=target).import_all(zip_path)
            assert result.success, result.errors
            assert result.imported_tables[model.__tablename__] == 1
            async with target.get_db() as session:
                restored = (await session.execute(select(model))).scalars().all()
                assert [row.model_dump() for row in restored] == [expected]
            if model is ApiKey:
                active = await target.get_active_api_key_by_hash(data["key_hash"])
                assert (active is None) == (data.get("revoked_at") is not None)
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    async def test_interactive_view_and_action_roundtrip(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
        source = SQLiteDatabase(str(tmp_path / "source.db"))
        target = SQLiteDatabase(str(tmp_path / "target.db"))
        try:
            await source.initialize()
            store = ViewStore(Path(source.db_path))
            view = store.create(
                "demo",
                ViewSpec(name="counter", target="chat_message", actions=["demo:add"]),
                ViewResult(name="counter", data={"count": 0}, text="Counter"),
                owner="alice",
                session_id="session-1",
                platform_id="webchat",
                history_platform_id="webchat",
                run_id="run-1",
            )
            history = await source.insert_platform_message_history(
                "webchat",
                "session-1",
                {"type": "bot", "message": [{"type": "view", "id": view["id"]}]},
            )
            store.bind_message(
                view["id"],
                str(history.id),
                platform_id="webchat",
                session_id="session-1",
                history_platform_id="webchat",
            )
            action = ViewActionRequest(
                action_id="demo:add", interaction_id="click-1", expected_revision=1
            )
            store.begin(view["id"], action)
            receipt = store.finish(view["id"], "click-1", {"count": 1})
            archive = await AstrBotExporter(
                source, config_path=str(tmp_path / "missing-config.json")
            ).export_all(str(tmp_path / "backups"))

            result = await AstrBotImporter(target).import_all(archive)
            assert result.success, result.errors
            restored = ViewStore(Path(target.db_path))
            assert restored.get(view["id"]) == store.get(view["id"])
            assert restored.begin(view["id"], action) == receipt
            restored_history = await target.get_platform_message_history_by_id(history.id)
            assert restored_history.content == history.content
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    async def test_device_trust_is_excluded_and_cleared(self, tmp_path, monkeypatch):
        """Exclude source device trust and invalidate target trust on replace restore.

        Args:
            tmp_path: Temporary directory for databases and the archive.
            monkeypatch: Fixture used to isolate the AstrBot data directory.
        """
        monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
        source = SQLiteDatabase(str(tmp_path / "source.db"))
        target = SQLiteDatabase(str(tmp_path / "target.db"))
        try:
            for database in (source, target):
                async with database.get_db() as session:
                    async with session.begin():
                        session.add(
                            DashboardTrustedDevice(
                                token_hash="device-token",
                                totp_secret_hash="totp-secret",
                                expires_at=datetime(2099, 1, 1),
                            )
                        )
            exporter = AstrBotExporter(
                main_db=source, config_path=str(tmp_path / "missing-config.json")
            )
            zip_path = await exporter.export_all(output_dir=str(tmp_path / "backups"))
            with zipfile.ZipFile(zip_path) as archive:
                main_data = json.loads(archive.read("databases/main_db.json"))
                assert "dashboard_trusted_devices" not in main_data

            result = await AstrBotImporter(main_db=target).import_all(zip_path)
            assert result.success, result.errors
            async with target.get_db() as session:
                assert (
                    not (await session.execute(select(DashboardTrustedDevice)))
                    .scalars()
                    .all()
                )
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_mcp", [True, False], ids=["mcp", "legacy"])
    @pytest.mark.parametrize(
        "existing_target", [True, False], ids=["existing", "fresh"]
    )
    async def test_mcp_config_roundtrip(
        self, tmp_path, monkeypatch, include_mcp, existing_target
    ):
        """Restore MCP configuration across distinct AstrBot roots.

        Args:
            tmp_path: Temporary directory for both instances and their databases.
            monkeypatch: Fixture used to switch between instance roots.
            include_mcp: Whether the backup contains an MCP configuration.
            existing_target: Whether the target already has MCP configuration.
        """
        source_root = tmp_path / "source"
        target_root = tmp_path / "target"
        source_data = source_root / "data"
        source_data.mkdir(parents=True)
        mcp_content = json.dumps(
            {
                "mcpServers": {
                    "search": {"url": "https://example.com/mcp", "enabled": False}
                }
            },
            indent=2,
        ).encode("utf-8")
        if include_mcp:
            (source_data / "mcp_server.json").write_bytes(mcp_content)
        target_data = target_root / "data"
        target_mcp = target_data / "mcp_server.json"
        if existing_target:
            target_data.mkdir(parents=True)
            target_mcp.write_bytes(b'{"mcpServers": {}}')

        source = SQLiteDatabase(str(tmp_path / "source.db"))
        target = SQLiteDatabase(str(tmp_path / "target.db"))
        try:
            monkeypatch.setenv("ASTRBOT_ROOT", str(source_root))
            exporter = AstrBotExporter(
                main_db=source, config_path=str(source_data / "cmd_config.json")
            )
            zip_path = await exporter.export_all(output_dir=str(tmp_path / "backups"))
            with zipfile.ZipFile(zip_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                assert ("config/mcp_server.json" in archive.namelist()) == include_mcp
                if include_mcp:
                    assert manifest["checksums"]["config/mcp_server.json"] == (
                        "sha256:" + hashlib.sha256(mcp_content).hexdigest()
                    )

            monkeypatch.setenv("ASTRBOT_ROOT", str(target_root))
            result = await AstrBotImporter(
                main_db=target, config_path=str(target_data / "cmd_config.json")
            ).import_all(zip_path)
            assert result.success, result.errors
            assert not result.warnings
            if include_mcp:
                assert target_mcp.read_bytes() == mcp_content
                assert result.imported_files["mcp_config"] == 1
                if existing_target:
                    assert (
                        target_mcp.with_suffix(".json.bak").read_bytes()
                        == b'{"mcpServers": {}}'
                    )
            elif existing_target:
                assert target_mcp.read_bytes() == b'{"mcpServers": {}}'
                assert not target_mcp.with_suffix(".json.bak").exists()
            else:
                assert not target_mcp.exists()
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    async def test_cron_jobs_roundtrip(self, tmp_path):
        """Preserve a scheduled task through backup export and import."""
        source = SQLiteDatabase(str(tmp_path / "source.db"))
        target = SQLiteDatabase(str(tmp_path / "target.db"))
        try:
            job = await source.create_cron_job(
                name="Daily reminder",
                job_type="active_agent",
                cron_expression="0 9 * * *",
                timezone="Asia/Taipei",
                payload={"message": "Reminder"},
            )
            exporter = AstrBotExporter(
                main_db=source, config_path=str(tmp_path / "missing-config.json")
            )
            with patch(
                "astrbot.core.backup.exporter.get_backup_directories", return_value={}
            ):
                zip_path = await exporter.export_all(
                    output_dir=str(tmp_path / "backups")
                )

            result = await AstrBotImporter(main_db=target).import_all(zip_path)
            assert result.success, result.errors
            restored = await target.list_cron_jobs()
            assert len(restored) == 1
            assert restored[0].model_dump() == job.model_dump()
        finally:
            await source.engine.dispose()
            await target.engine.dispose()

    @pytest.mark.asyncio
    async def test_export_import_roundtrip(self, tmp_path):
        """测试导出-导入往返"""
        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()

        data_dir = tmp_path / "data"
        data_dir.mkdir()

        config_path = data_dir / "cmd_config.json"
        config_path.write_text(json.dumps({"setting": "value"}))

        attachments_dir = data_dir / "attachments"
        attachments_dir.mkdir()

        # 创建模拟数据库
        mock_db = MagicMock()
        session = AsyncMock()
        result = MagicMock()
        result.scalars.return_value.all.return_value = []
        session.execute = AsyncMock(return_value=result)

        mock_db.get_db.return_value = AsyncMock(
            __aenter__=AsyncMock(return_value=session),
            __aexit__=AsyncMock(return_value=None),
        )

        # 导出
        exporter = AstrBotExporter(
            main_db=mock_db,
            kb_manager=None,
            config_path=str(config_path),
        )

        zip_path = await exporter.export_all(output_dir=str(backup_dir))
        assert os.path.exists(zip_path)

        # 验证 ZIP 内容
        with zipfile.ZipFile(zip_path, "r") as zf:
            # 读取 manifest
            manifest = json.loads(zf.read("manifest.json"))
            assert manifest["astrbot_version"] == VERSION
            assert manifest["origin"] == "exported"  # 验证备份来源标记

            # 读取配置
            config = json.loads(zf.read("config/cmd_config.json"))
            assert config["setting"] == "value"

            # 读取主数据库
            main_db = json.loads(zf.read("databases/main_db.json"))
            assert "platform_stats" in main_db

    @pytest.mark.asyncio
    async def test_sqlite_wal_online_snapshot_and_fallback(self, tmp_path, monkeypatch):
        """Snapshot live WAL SQLite databases cleanly and fall back on corrupt files."""
        monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
        plugin_dir = tmp_path / "data" / "plugin_data" / "demo"
        plugin_dir.mkdir(parents=True)

        # Keep an open WAL connection with uncheckpointed rows living in -wal
        db_path = plugin_dir / "state.db"
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO kv VALUES ('a', 'from-wal')")
            conn.commit()
            assert (plugin_dir / "state.db-wal").exists()

            # Corrupt file with valid SQLite magic header must fall back to raw copy
            (plugin_dir / "broken.db").write_bytes(b"SQLite format 3\x00corrupt-body")
            (plugin_dir / "broken.db-wal").write_bytes(b"raw-sidecar")
            (plugin_dir / "plain.db").write_bytes(b"not-sqlite-binary")

            real_walk = os.walk

            def sidecars_first_walk(top, *args, **kwargs):
                for root, dirs, files in real_walk(top, *args, **kwargs):
                    ordered = sorted(
                        files,
                        key=lambda name: (
                            0
                            if name.lower().endswith(("-wal", "-shm", "-journal"))
                            else 1,
                            name,
                        ),
                    )
                    yield root, dirs, ordered

            source = SQLiteDatabase(str(tmp_path / "source.db"))
            try:
                monkeypatch.setattr(
                    exporter_module,
                    "os",
                    SimpleNamespace(**(vars(os) | {"walk": sidecars_first_walk})),
                )
                exporter = AstrBotExporter(
                    main_db=source,
                    config_path=str(tmp_path / "missing-config.json"),
                )
                zip_path = await exporter.export_all(output_dir=str(tmp_path / "out"))
            finally:
                await source.engine.dispose()
        finally:
            conn.close()

        assert list((tmp_path / "out").iterdir()) == [Path(zip_path)]
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            assert "directories/plugin_data/demo/state.db" in names
            assert "directories/plugin_data/demo/state.db-wal" not in names
            assert "directories/plugin_data/demo/state.db-shm" not in names
            assert "directories/plugin_data/demo/broken.db" in names
            assert "directories/plugin_data/demo/broken.db-wal" in names
            assert "directories/plugin_data/demo/plain.db" in names

            extracted = tmp_path / "restored_state.db"
            extracted.write_bytes(zf.read("directories/plugin_data/demo/state.db"))
        check_conn = sqlite3.connect(str(extracted))
        try:
            assert check_conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert check_conn.execute("SELECT k, v FROM kv").fetchall() == [
                ("a", "from-wal")
            ]
        finally:
            check_conn.close()

    def test_sqlite_snapshot_busy_timeout_falls_back_to_raw_copy(
        self, tmp_path, monkeypatch
    ):
        """Warn and fall back to raw copy + sidecars when a live DB stays locked."""
        plugin_dir = tmp_path / "plugin_data" / "demo"
        plugin_dir.mkdir(parents=True)
        (out_dir := tmp_path / "out").mkdir()

        conn = sqlite3.connect(str(plugin_dir / "locked.db"))
        try:
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO kv VALUES ('a', 'committed')")
            conn.commit()
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("INSERT INTO kv VALUES ('b', 'uncommitted')")
            assert (plugin_dir / "locked.db-journal").exists()

            monkeypatch.setattr(exporter_module, "SQLITE_BACKUP_TIMEOUT_SECONDS", 0.05)
            monkeypatch.setattr(
                exporter_module,
                "get_backup_directories",
                lambda: {"plugin_data": str(plugin_dir.parent)},
            )
            zip_path = out_dir / "backup.zip"
            with (
                patch.object(exporter_module.logger, "warning") as warn_mock,
                zipfile.ZipFile(zip_path, "w") as zf,
            ):
                AstrBotExporter(MagicMock())._export_directories(zf)
        finally:
            conn.rollback()
            conn.close()

        assert any("locked.db" in str(c.args[0]) for c in warn_mock.call_args_list)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            assert "directories/plugin_data/demo/locked.db" in names
            assert "directories/plugin_data/demo/locked.db-journal" in names

    def test_sqlite_snapshot_cancel_event_aborts_export(self, tmp_path, monkeypatch):
        """Cancel via cancel_event inside progress callback aborts without fallback."""
        plugin_dir = tmp_path / "plugin_data" / "demo"
        plugin_dir.mkdir(parents=True)
        (out_dir := tmp_path / "out").mkdir()

        conn = sqlite3.connect(str(plugin_dir / "locked.db"))
        try:
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO kv VALUES ('a', '1')")
            conn.commit()
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("INSERT INTO kv VALUES ('b', '2')")

            cancel_event = threading.Event()
            real_connect = sqlite3.connect

            def connect_and_cancel(*args, **kwargs):
                opened = real_connect(*args, **kwargs)
                if kwargs.get("uri"):
                    cancel_event.set()
                return opened

            monkeypatch.setattr(
                exporter_module,
                "sqlite3",
                SimpleNamespace(**(vars(sqlite3) | {"connect": connect_and_cancel})),
            )
            monkeypatch.setattr(
                exporter_module,
                "get_backup_directories",
                lambda: {"plugin_data": str(plugin_dir.parent)},
            )
            zip_path = out_dir / "backup.zip"
            with (
                patch.object(exporter_module.logger, "warning") as warn_mock,
                zipfile.ZipFile(zip_path, "w") as zf,
                pytest.raises(asyncio.CancelledError),
            ):
                AstrBotExporter(MagicMock())._export_directories(
                    zf, cancel_event=cancel_event
                )
        finally:
            conn.rollback()
            conn.close()

        warn_mock.assert_not_called()
        with zipfile.ZipFile(zip_path, "r") as zf:
            assert "directories/plugin_data/demo/locked.db" not in zf.namelist()

    def test_sqlite_snapshot_non_corrupt_error_falls_back_to_raw_copy(
        self, tmp_path, monkeypatch
    ):
        """Fall back to raw copy + sidecars on non-corrupt sqlite3.Error (hot journal)."""
        (src_dir := tmp_path / "src").mkdir()
        plugin_dir = tmp_path / "plugin_data" / "demo"
        plugin_dir.mkdir(parents=True)
        (out_dir := tmp_path / "out").mkdir()

        # Copy mid-transaction to leave a real hot journal (SQLITE_READONLY_ROLLBACK on mode=ro)
        src_db = src_dir / "hot.db"
        conn = sqlite3.connect(str(src_db))
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA cache_size=1")
            conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT INTO kv VALUES ('a', '1')")
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            for i in range(50):
                conn.execute("INSERT INTO kv VALUES (?, ?)", (f"k{i}", "x" * 500))
            shutil.copy2(src_db, plugin_dir / "hot.db")
            shutil.copy2(src_dir / "hot.db-journal", plugin_dir / "hot.db-journal")
        finally:
            conn.rollback()
            conn.close()

        monkeypatch.setattr(
            exporter_module,
            "get_backup_directories",
            lambda: {"plugin_data": str(plugin_dir.parent)},
        )
        zip_path = out_dir / "backup.zip"
        with (
            patch.object(exporter_module.logger, "warning") as warn_mock,
            zipfile.ZipFile(zip_path, "w") as zf,
        ):
            AstrBotExporter(MagicMock())._export_directories(zf)

        assert any("hot.db" in str(c.args[0]) for c in warn_mock.call_args_list)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            assert "directories/plugin_data/demo/hot.db" in names
            assert "directories/plugin_data/demo/hot.db-journal" in names

    def test_sqlite_snapshot_uses_archive_dir_and_surfaces_enospc(
        self, tmp_path, monkeypatch
    ):
        """Place snapshot temp dir next to output archive and propagate ENOSPC."""
        plugin_dir = tmp_path / "plugin_data" / "demo"
        plugin_dir.mkdir(parents=True)
        (out_dir := tmp_path / "out").mkdir()

        conn = sqlite3.connect(str(plugin_dir / "state.db"))
        try:
            conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
            conn.commit()
        finally:
            conn.close()

        seen_dirs: list[Path | None] = []

        def fail_enospc(*args, dir=None, **kwargs):
            seen_dirs.append(dir)
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(
            exporter_module,
            "tempfile",
            SimpleNamespace(**(vars(tempfile) | {"TemporaryDirectory": fail_enospc})),
        )
        monkeypatch.setattr(
            exporter_module,
            "get_backup_directories",
            lambda: {"plugin_data": str(plugin_dir.parent)},
        )
        zip_path = out_dir / "backup.zip"
        with (
            zipfile.ZipFile(zip_path, "w") as zf,
            pytest.raises(OSError) as exc_info,
        ):
            AstrBotExporter(MagicMock())._export_directories(zf)

        assert exc_info.value.errno == errno.ENOSPC
        assert seen_dirs == [out_dir.resolve()]


class _StubUploadFile:
    """模拟 adapter 风格 save() 契约的上传文件对象"""

    def __init__(self, data: bytes):
        self._data = data

    async def save(self, destination, *, max_bytes=None) -> int:
        if max_bytes is not None and len(self._data) > max_bytes:
            raise UploadTooLargeError(max_bytes)
        Path(destination).write_bytes(self._data)
        return len(self._data)


class TestBackupUploadLimits:
    """备份上传大小限制测试"""

    @pytest.fixture
    def backup_service(self, tmp_path):
        """创建使用临时目录的 BackupService"""
        service = BackupService(db=MagicMock(), core_lifecycle=MagicMock())
        service.backup_dir = str(tmp_path / "backups")
        service.chunks_dir = str(tmp_path / "backups" / ".chunks")
        service.chunked_uploads.chunks_root = Path(service.chunks_dir)
        return service

    def test_upload_init_rejects_oversized_total(self, backup_service):
        """声明总大小超过上限时拒绝初始化"""
        with pytest.raises(BackupServiceError, match="size limit"):
            backup_service.upload_init(
                {"filename": "b.zip", "total_size": MAX_BACKUP_TOTAL_BYTES + 1},
                owner="tester",
            )

    @pytest.mark.asyncio
    async def test_upload_chunk_rejects_oversized_chunk(self, backup_service):
        """超过 CHUNK_SIZE 的分片被拒绝且不产生残留文件"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": CHUNK_SIZE}, owner="tester"
        )
        big_chunk = _StubUploadFile(b"x" * (CHUNK_SIZE + 1))

        with pytest.raises(BackupServiceError, match="Chunk exceeds the size limit"):
            await backup_service.upload_chunk(
                upload_id=session["upload_id"],
                chunk_index_str="0",
                chunk_file=big_chunk,
                owner="tester",
            )

        await backup_service.cleanup_upload_session(session["upload_id"])

    @pytest.mark.asyncio
    async def test_upload_chunk_accepts_small_chunk(self, backup_service):
        """正常大小的分片可以上传"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="tester"
        )
        result = await backup_service.upload_chunk(
            upload_id=session["upload_id"],
            chunk_index_str="0",
            chunk_file=_StubUploadFile(b"x" * 100),
            owner="tester",
        )
        assert result["received"] == 1
        assert result["total"] == 1

        await backup_service.cleanup_upload_session(session["upload_id"])

    @pytest.mark.asyncio
    async def test_upload_complete_rejects_size_mismatch(self, backup_service):
        """合并后大小与声明大小不一致时拒绝完成（分片带外损坏的兜底）"""
        declared = CHUNK_SIZE + 100
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": declared}, owner="tester"
        )
        await backup_service.upload_chunk(
            upload_id=session["upload_id"],
            chunk_index_str="0",
            chunk_file=_StubUploadFile(b"x" * CHUNK_SIZE),
            owner="tester",
        )
        await backup_service.upload_chunk(
            upload_id=session["upload_id"],
            chunk_index_str="1",
            chunk_file=_StubUploadFile(b"x" * 100),
            owner="tester",
        )
        # 传片时的字节数校验已拦截短写；此处绕过保存路径直接篡改磁盘上的
        # 分片（模拟带外损坏），验证合并时的大小复核仍然兜底
        chunk_path = (
            backup_service.chunked_uploads.chunks_root / session["upload_id"] / "1.part"
        )
        chunk_path.write_bytes(b"x" * 50)

        with pytest.raises(BackupServiceError, match="does not match"):
            await backup_service.upload_complete(
                {"upload_id": session["upload_id"]}, owner="tester"
            )

        await backup_service.cleanup_upload_session(session["upload_id"])

    @pytest.mark.asyncio
    async def test_session_rejects_other_owner(self, backup_service):
        """会话绑定创建者，其他用户无法传片、合并或取消"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )

        with pytest.raises(BackupServiceError, match="not found or expired"):
            await backup_service.upload_chunk(
                upload_id=session["upload_id"],
                chunk_index_str="0",
                chunk_file=_StubUploadFile(b"x" * 100),
                owner="mallory",
            )
        with pytest.raises(BackupServiceError, match="not found or expired"):
            await backup_service.upload_complete(
                {"upload_id": session["upload_id"]}, owner="mallory"
            )
        with pytest.raises(BackupServiceError, match="not found or expired"):
            await backup_service.upload_abort(
                {"upload_id": session["upload_id"]}, owner="mallory"
            )

        # 会话在攻击后仍然存活，真正的主人可以正常使用
        result = await backup_service.upload_chunk(
            upload_id=session["upload_id"],
            chunk_index_str="0",
            chunk_file=_StubUploadFile(b"x" * 100),
            owner="alice",
        )
        assert result["received"] == 1

        await backup_service.cleanup_upload_session(session["upload_id"])

    @pytest.mark.asyncio
    async def test_upload_status_reports_progress(self, backup_service):
        """状态查询返回已收分片，支持乱序后的续传定位"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": CHUNK_SIZE * 2}, owner="tester"
        )
        # 故意乱序：只传第 1 片（索引 1）
        await backup_service.upload_chunk(
            upload_id=session["upload_id"],
            chunk_index_str="1",
            chunk_file=_StubUploadFile(b"x" * CHUNK_SIZE),
            owner="tester",
        )

        status = backup_service.upload_status(
            {"upload_id": session["upload_id"]}, owner="tester"
        )
        assert status["received_chunks"] == [1]
        assert status["total_chunks"] == 2
        assert status["chunk_size"] == CHUNK_SIZE
        assert 0 < status["expires_in"] <= 3600

        await backup_service.cleanup_upload_session(session["upload_id"])

    def test_upload_status_bound_to_owner(self, backup_service):
        """状态查询同样绑定 owner，且不能探测他人会话"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )

        with pytest.raises(BackupServiceError, match="not found or expired"):
            backup_service.upload_status(
                {"upload_id": session["upload_id"]}, owner="mallory"
            )
        with pytest.raises(BackupServiceError, match="not found or expired"):
            backup_service.upload_status({"upload_id": "no-such-id"}, owner="alice")

    def test_upload_status_does_not_extend_lifetime(self, backup_service):
        """查询状态不得刷新 last_activity，否则轮询会让会话永不过期"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )
        inner = backup_service.chunked_uploads.get_session(
            session["upload_id"], owner="alice"
        )
        inner.last_activity -= 100  # 模拟会话已经闲置了 100 秒

        status = backup_service.upload_status(
            {"upload_id": session["upload_id"]}, owner="alice"
        )
        assert status["expires_in"] <= 3600 - 100 + 1
        assert (
            backup_service.chunked_uploads.get_session(
                session["upload_id"], owner="alice"
            ).last_activity
            == inner.last_activity
        )

    @pytest.mark.asyncio
    async def test_failed_chunk_retry_preserves_received_chunk(self, backup_service):
        """同索引重传失败不得破坏已收到的分片"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )
        upload_id = session["upload_id"]
        good = b"x" * 100
        await backup_service.upload_chunk(
            upload_id=upload_id,
            chunk_index_str="0",
            chunk_file=_StubUploadFile(good),
            owner="alice",
        )

        # 同索引用超大分片重试：必须报错，且已收到的分片原样保留
        with pytest.raises(BackupServiceError, match="size limit"):
            await backup_service.upload_chunk(
                upload_id=upload_id,
                chunk_index_str="0",
                chunk_file=_StubUploadFile(b"y" * (CHUNK_SIZE + 1)),
                owner="alice",
            )

        result = await backup_service.upload_complete(
            {"upload_id": upload_id}, owner="alice"
        )
        assert result["size"] == 100
        merged = Path(backup_service.backup_dir) / result["filename"]
        assert merged.read_bytes() == good

    @pytest.mark.asyncio
    async def test_chunk_publish_failure_cleans_temp(self, backup_service, monkeypatch):
        """原子改名失败时临时文件必须清理，已收分片不受影响"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": CHUNK_SIZE + 100}, owner="alice"
        )
        upload_id = session["upload_id"]
        await backup_service.upload_chunk(
            upload_id=upload_id,
            chunk_index_str="0",
            chunk_file=_StubUploadFile(b"x" * CHUNK_SIZE),
            owner="alice",
        )

        def _boom(*args, **kwargs):
            raise OSError("simulated rename failure")

        monkeypatch.setattr(
            "astrbot.dashboard.services.chunked_upload_service.os.replace", _boom
        )
        with pytest.raises(OSError, match="simulated rename failure"):
            await backup_service.upload_chunk(
                upload_id=upload_id,
                chunk_index_str="1",
                chunk_file=_StubUploadFile(b"y" * 100),
                owner="alice",
            )

        chunk_dir = backup_service.chunked_uploads.chunks_root / upload_id
        assert not list(chunk_dir.glob("*.tmp"))
        # 改名失败的分片未登记，已收到的第 0 片完好
        status = backup_service.upload_status({"upload_id": upload_id}, owner="alice")
        assert status["received_chunks"] == [0]
        assert (chunk_dir / "0.part").read_bytes() == b"x" * CHUNK_SIZE

        await backup_service.cleanup_upload_session(upload_id)

    @pytest.mark.asyncio
    async def test_expired_session_is_rejected_and_abortable(self, backup_service):
        """过期会话不可用（get_session 强制过期），但 abort 清理仍有效"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )
        upload_id = session["upload_id"]
        inner = backup_service.chunked_uploads.get_session(upload_id, owner="alice")
        inner.last_activity -= 7200  # 闲置两小时，已过 1 小时过期线

        with pytest.raises(BackupServiceError, match="not found or expired"):
            backup_service.upload_status({"upload_id": upload_id}, owner="alice")
        with pytest.raises(BackupServiceError, match="not found or expired"):
            await backup_service.upload_chunk(
                upload_id=upload_id,
                chunk_index_str="0",
                chunk_file=_StubUploadFile(b"x" * 100),
                owner="alice",
            )

        # abort 是清理路径，对过期会话仍然有效
        await backup_service.upload_abort({"upload_id": upload_id}, owner="alice")
        assert upload_id not in backup_service.chunked_uploads.sessions

    @pytest.mark.asyncio
    async def test_upload_init_starts_cleanup_task(self, backup_service):
        """备份上传初始化必须启动过期清理任务"""
        backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )
        task = backup_service.chunked_uploads._cleanup_task
        assert task is not None and not task.done()
        task.cancel()

    @pytest.mark.asyncio
    async def test_cleanup_failure_keeps_session_for_retry(
        self, backup_service, monkeypatch
    ):
        """目录删除失败时会话保持注册，看门狗可重试，成功后正常摘除"""
        import shutil

        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )
        upload_id = session["upload_id"]

        calls = {"n": 0}
        real_rmtree = shutil.rmtree

        def _flaky(path, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("transient fs error")
            return real_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(
            "astrbot.dashboard.services.chunked_upload_service.shutil.rmtree", _flaky
        )
        await backup_service.chunked_uploads.cleanup_session(upload_id)
        assert upload_id in backup_service.chunked_uploads.sessions

        await backup_service.chunked_uploads.cleanup_session(upload_id)
        assert upload_id not in backup_service.chunked_uploads.sessions

    @pytest.mark.asyncio
    async def test_short_write_chunk_is_rejected(self, backup_service):
        """save() 落盘字节数不足时不得发布分片，且不留临时文件"""
        session = backup_service.upload_init(
            {"filename": "b.zip", "total_size": 100}, owner="alice"
        )
        upload_id = session["upload_id"]

        with pytest.raises(BackupServiceError, match="size mismatch"):
            await backup_service.upload_chunk(
                upload_id=upload_id,
                chunk_index_str="0",
                chunk_file=_StubUploadFile(b"x" * 50),
                owner="alice",
            )

        # 分片未发布、无临时文件残留；补传完整数据后正常完成
        chunk_dir = backup_service.chunked_uploads.chunks_root / upload_id
        assert not list(chunk_dir.glob("*.tmp"))
        status = backup_service.upload_status({"upload_id": upload_id}, owner="alice")
        assert status["received_chunks"] == []

        await backup_service.upload_chunk(
            upload_id=upload_id,
            chunk_index_str="0",
            chunk_file=_StubUploadFile(b"y" * 100),
            owner="alice",
        )
        result = await backup_service.upload_complete(
            {"upload_id": upload_id}, owner="alice"
        )
        assert result["size"] == 100


@pytest.mark.asyncio
async def test_kb_restore_preserves_sparse_document_ids(tmp_path):
    """Restoring sparse KB documents preserves integer IDs for FAISS and FTS."""
    from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB

    orig_dir, rest_dir = tmp_path / "orig", tmp_path / "rest" / "kb1"
    orig_dir.mkdir()
    rest_dir.mkdir(parents=True)
    vecs = {"alpha": [1.0, 0.0], "bravo": [0.5, 0.5], "charlie": [0.0, 1.0]}
    provider = MagicMock(get_dim=MagicMock(return_value=2))
    provider.get_embedding = AsyncMock(side_effect=lambda c: vecs[c])

    orig = FaissVecDB(str(orig_dir / "doc.db"), str(orig_dir / "index.faiss"), provider)
    await orig.initialize()
    try:
        for name in ("alpha", "bravo", "charlie"):
            await orig.insert(name, id=name)
        await orig.delete("bravo")
        docs = await orig.document_storage.get_documents({})
    finally:
        await orig.close()

    await AstrBotImporter(
        MagicMock(), kb_root_dir=str(tmp_path / "rest")
    )._import_kb_documents("kb1", {"documents": docs})
    shutil.copyfile(orig_dir / "index.faiss", rest_dir / "index.faiss")

    rest = FaissVecDB(str(rest_dir / "doc.db"), str(rest_dir / "index.faiss"), provider)
    await rest.initialize()
    try:
        assert [r.data["doc_id"] for r in await rest.retrieve("charlie", k=1)] == [
            "charlie"
        ]
        sparse = await rest.document_storage.search_sparse(["charlie"], limit=1)
        assert [(d["id"], d["doc_id"]) for d in sparse] == [(3, "charlie")]
        assert await rest.insert("alpha", id="delta") == 4
    finally:
        await rest.close()


@pytest.mark.asyncio
async def test_import_replace_preserves_db_on_checksum_or_write_failure(tmp_path):
    """Bad checksums, empty payloads, and flush errors never wipe existing main DB."""
    db = SQLiteDatabase(str(tmp_path / "main.db"))
    await db.initialize()
    try:
        async with db.get_db() as s, s.begin():
            s.add(UmoAlias(umo="keep", creator_sender_id="u1", user_alias="orig"))
        imp = AstrBotImporter(main_db=db)
        base_m = {"version": BACKUP_MANIFEST_VERSION, "astrbot_version": VERSION}
        cases = [
            ({**base_m, "checksums": {"databases/main_db.json": "sha256:" + "0" * 64}}, {"platform_stats": []}),
            (base_m, {}),
            (base_m, {"umo_aliases": [{"umo": "d", "creator_sender_id": "u1"}, {"umo": "d", "creator_sender_id": "u1"}]}),
        ]
        for idx, (manifest, payload) in enumerate(cases):
            zp = tmp_path / f"bad_{idx}.zip"
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("manifest.json", json.dumps(manifest))
                zf.writestr("databases/main_db.json", json.dumps(payload))
            if idx == 0:
                assert not imp.pre_check(str(zp)).valid
            assert not (await imp.import_all(str(zp), mode="replace")).success
        async with db.get_db() as s:
            assert [r.umo for r in (await s.execute(select(UmoAlias))).scalars()] == ["keep"]
    finally:
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_unloaded_kb_export_cleanup_and_sp_cache_invalidation(
    tmp_path, monkeypatch
):
    """Unloaded KB doc.db export, targeted cleanup, manifest flags, and SP cache clear."""
    from astrbot.core.db.vec_db.faiss_impl.document_storage import DocumentStorage
    from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
    from astrbot.core.knowledge_base.models import KnowledgeBase
    from astrbot.core.utils.shared_preferences import SharedPreferences

    monkeypatch.setattr("astrbot.core.backup.exporter.get_backup_directories", lambda: {})
    monkeypatch.setattr("astrbot.core.backup.importer.get_backup_directories", lambda: {})
    db = SQLiteDatabase(str(tmp_path / "main.db"))
    kb_root = tmp_path / "knowledge_base"
    kb_root.mkdir()
    kb_db = KBSQLiteDatabase(str(kb_root / "kb.db"))
    test_sp = SharedPreferences(db_helper=db, json_storage_path=str(tmp_path / "sp.json"))
    await db.initialize()
    await kb_db.initialize()
    try:
        await test_sp.put_async("global", "global", "theme", "light")
        async with kb_db.get_db() as s, s.begin():
            s.add(KnowledgeBase(kb_id="kb-1", kb_name="Unloaded"))
        kb_dir = kb_root / "kb-1"
        kb_dir.mkdir()
        storage = DocumentStorage(str(kb_dir / "doc.db"))
        await storage.initialize()
        try:
            await storage.insert_document("c7", "hello", {"k": "v"}, integer_id=7)
        finally:
            await storage.close()

        cfg = tmp_path / "cmd_config.json"
        cfg.write_text("{}", encoding="utf-8")
        kb_mgr = MagicMock(kb_db=kb_db, kb_insts={}, load_kbs=AsyncMock())
        zp = await AstrBotExporter(db, kb_mgr, str(cfg)).export_all(str(tmp_path / "out"))

        with zipfile.ZipFile(zp, "r") as zf:
            manifest = json.loads(zf.read("manifest.json"))
            docs = json.loads(zf.read("databases/kb_kb-1/documents.json"))["documents"]
        assert manifest["has_config"] is True and manifest["has_knowledge_bases"] is True
        assert [(d["id"], d["doc_id"]) for d in docs] == [(7, "c7")]

        # Unsafe kb_id rejected; restore cleans kb-1 but keeps unrelated dir & invalidates SP
        imp = AstrBotImporter(db, kb_mgr, str(cfg))
        with pytest.raises(ValueError, match="unsafe kb_id"):
            imp._validate_kb_metadata({"knowledge_bases": [{"kb_id": "../x"}]})
        notes = kb_root / "manual_notes"
        notes.mkdir()
        test_sp.put("theme", "dark", scope="global", scope_id="global")

        svc = BackupService(db=db, core_lifecycle=MagicMock(kb_manager=kb_mgr, astrbot_config={}))
        svc.data_dir, svc.backup_dir = str(tmp_path), str(tmp_path / "out")
        svc._init_task("t1", "import", "pending")
        with patch("astrbot.dashboard.services.backup_service.sp", test_sp):
            await svc.background_import_task("t1", zp)

        assert svc.backup_tasks["t1"]["status"] == "completed"
        assert notes.exists() and (kb_root / "kb.db").exists()
        assert await test_sp.get_async("global", "global", "theme") == "light"
    finally:
        await test_sp.close()
        await kb_db.engine.dispose()
        await db.engine.dispose()
