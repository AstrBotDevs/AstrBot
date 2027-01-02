"""AstrBot 数据导出器

负责将所有数据导出为 ZIP 备份文件。
导出格式为 JSON，这是数据库无关的方案，支持未来向 MySQL/PostgreSQL 迁移。
"""

import asyncio
import errno
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from contextlib import AsyncExitStack, closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session

from astrbot.core import logger
from astrbot.core.config.default import VERSION
from astrbot.core.db import BaseDatabase
from astrbot.core.utils.astrbot_path import (
    get_astrbot_backups_path,
    get_astrbot_data_path,
    get_astrbot_knowledge_base_path,
)

# 从共享常量模块导入
from .constants import (
    BACKUP_MANIFEST_VERSION,
    KB_METADATA_MODELS,
    MAIN_DB_MODELS,
    get_backup_directories,
    resolve_safe_kb_dir,
)

if TYPE_CHECKING:
    from astrbot.core.knowledge_base.kb_mgr import KnowledgeBaseManager

CMD_CONFIG_FILE_PATH = os.path.join(get_astrbot_data_path(), "cmd_config.json")

# Rebuildable cache directories that can always be skipped during backup
EXCLUDED_CACHE_DIR_NAMES = frozenset(
    {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
)
# Temporary/media cache directory names under plugins and plugin_data
EXCLUDED_PLUGIN_CACHE_DIR_NAMES = frozenset({"cache", ".cache"})
# SQLite 3 file header magic and transaction sidecar suffixes
SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"
SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
SQLITE_BACKUP_TIMEOUT_SECONDS = 30.0
# Bytecode and transient runtime PID files skipped during directory export
EXCLUDED_TRANSIENT_FILE_SUFFIXES = (".pyc", ".pyo", ".pid")
# Maximum number of skipped-file samples included in the summary warning
SKIPPED_FILE_SAMPLE_LIMIT = 5
# Batch size for streaming main SQLite tables into the backup archive
MAIN_DB_STREAM_BATCH_SIZE = 100


def _should_skip_backup_dir(dir_name: str, parent_dir: Path, subdir_name: str) -> bool:
    """Determine whether a subdirectory should be skipped during backup traversal.

    Always skips common rebuildable cache directories (``__pycache__``,
    ``.pytest_cache``, ``.ruff_cache``, ``.mypy_cache``), skips ``cache`` and
    ``.cache`` under ``plugin_data``, and skips ``.cache`` under ``plugins`` as well
    as ``cache`` directories under ``plugins`` that do not contain ``__init__.py``
    (to avoid skipping a plugin's Python ``cache`` package).

    Args:
        dir_name: Top-level backup directory key (e.g., ``"plugins"``, ``"plugin_data"``).
        parent_dir: Parent directory currently being traversed.
        subdir_name: Immediate subdirectory name to evaluate.

    Returns:
        True if the subdirectory should be excluded from the backup archive.
    """
    lowered = subdir_name.lower()
    if lowered in EXCLUDED_CACHE_DIR_NAMES:
        return True
    if dir_name == "plugin_data" and lowered in EXCLUDED_PLUGIN_CACHE_DIR_NAMES:
        return True
    if dir_name == "plugins" and lowered in EXCLUDED_PLUGIN_CACHE_DIR_NAMES:
        if lowered == ".cache":
            return True
        return not (parent_dir / subdir_name / "__init__.py").exists()
    return False


def _write_sqlite_snapshot(
    zf: zipfile.ZipFile,
    file_path: Path,
    archive_path: str,
    cancel_event: threading.Event | None = None,
) -> int | None:
    """Snapshot a live SQLite database into the backup archive.

    Detects SQLite databases via their 16-byte header regardless of file
    extension, creates a consistent point-in-time snapshot via
    ``sqlite3.Connection.backup()`` in an isolated temporary directory next to
    the output archive, and writes that clean snapshot into ``zf``. Falls back
    to returning ``None`` with a warning on any SQLite error or busy timeout so
    the caller preserves the raw database and sidecar files.

    Args:
        zf: Open backup ZIP archive receiving the snapshot.
        file_path: Source file path on disk.
        archive_path: Destination member path inside ``zf``.
        cancel_event: Signal to interrupt an in-progress snapshot.

    Returns:
        Snapshot size in bytes if ``file_path`` is a SQLite database and was
        snapshotted into ``zf``, or ``None`` if ``file_path`` is not a SQLite
        database or could not be snapshotted cleanly.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError()

    with open(file_path, "rb") as f:
        header = f.read(len(SQLITE_MAGIC_HEADER))
    if header != SQLITE_MAGIC_HEADER:
        return None

    zip_filename = getattr(zf, "filename", None)
    snapshot_parent: Path | None = None
    if isinstance(zip_filename, (str, os.PathLike)) and zip_filename:
        candidate = Path(zip_filename).resolve().parent
        if candidate.is_dir():
            snapshot_parent = candidate

    with tempfile.TemporaryDirectory(
        prefix=".astrbot_sqlite_snapshot_",
        dir=snapshot_parent,
        ignore_cleanup_errors=True,
    ) as tmp_dir:
        snapshot_path = Path(tmp_dir) / "snapshot.db"
        try:
            source_uri = f"{file_path.resolve().as_uri()}?mode=ro"
            with (
                closing(sqlite3.connect(source_uri, uri=True, timeout=0)) as src_conn,
                closing(sqlite3.connect(str(snapshot_path))) as dst_conn,
            ):
                deadline = time.monotonic() + SQLITE_BACKUP_TIMEOUT_SECONDS

                def check_progress(status: int, remaining: int, total: int) -> None:
                    if cancel_event is not None and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    if (
                        status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        and time.monotonic() >= deadline
                    ):
                        raise TimeoutError(
                            f"SQLite snapshot stayed busy: {archive_path}"
                        )

                src_conn.backup(dst_conn, pages=256, progress=check_progress)
        except (sqlite3.Error, TimeoutError) as exc:
            logger.warning(
                f"SQLite snapshot failed for {archive_path}, falling back to raw copy: {exc}"
            )
            return None

        snapshot_size = snapshot_path.stat().st_size
        zf.write(str(snapshot_path), archive_path)
        return snapshot_size


class AstrBotExporter:
    """AstrBot 数据导出器

    导出内容：
    - 主数据库所有表（data/data_v4.db）
    - 知识库元数据（data/knowledge_base/kb.db）
    - 每个知识库的向量文档数据
    - 配置文件（data/cmd_config.json）
    - 附件文件
    - 知识库多媒体文件
    - 插件目录（data/plugins）
    - 插件数据目录（data/plugin_data）
    - 配置目录（data/config）
    - T2I 模板目录（data/t2i_templates）
    - WebChat 数据目录（data/webchat）
    - 临时文件目录（data/temp）
    """

    def __init__(
        self,
        main_db: BaseDatabase,
        kb_manager: "KnowledgeBaseManager | None" = None,
        config_path: str = CMD_CONFIG_FILE_PATH,
    ) -> None:
        self.main_db = main_db
        self.kb_manager = kb_manager
        self.config_path = config_path
        self._checksums: dict[str, str] = {}

    async def export_all(
        self,
        output_dir: str | None = None,
        progress_callback: Any | None = None,
    ) -> str:
        """导出所有数据到 ZIP 文件

        Args:
            output_dir: 输出目录
            progress_callback: 进度回调函数，接收参数 (stage, current, total, message)

        Returns:
            str: 生成的 ZIP 文件路径
        """
        if output_dir is None:
            output_dir = get_astrbot_backups_path()

        # 确保输出目录存在
        Path(output_dir).mkdir(parents=True, exist_ok=True)

        # Resolve a file-backed SQLite DB and finish async prep BEFORE allocating
        # the archive file so failures never leave an empty .zip behind.
        db_path = getattr(self.main_db, "db_path", None)
        sqlite_db_path: Path | None = None
        if (
            type(self)._export_main_database is AstrBotExporter._export_main_database
            and "_export_main_database" not in self.__dict__
            and isinstance(db_path, (str, Path))
            and (raw_db_path := str(db_path))
            and raw_db_path != ":memory:"
            and not raw_db_path.startswith("file::memory:")
        ):
            if getattr(self.main_db, "inited", True) is False and hasattr(
                self.main_db, "initialize"
            ):
                await self.main_db.initialize()
            candidate = Path(raw_db_path)
            if candidate.is_file():
                sqlite_db_path = candidate

        fallback_main_data: dict[str, list[dict]] | None = None
        if sqlite_db_path is None:
            if progress_callback:
                await progress_callback("main_db", 0, 100, "正在导出主数据库...")
            fallback_main_data = await self._export_main_database()

        kb_meta_data: dict[str, Any] = {
            "knowledge_bases": [],
            "kb_documents": [],
            "kb_media": [],
        }
        kb_exports: list[tuple[str, Path, Path, dict[str, Any], Path | None]] | None = (
            None
        )
        snapshot_dir: tempfile.TemporaryDirectory[str] | None = None
        loop = asyncio.get_running_loop()
        try:
            if self.kb_manager:
                if progress_callback:
                    await progress_callback(
                        "kb_metadata", 0, 100, "正在导出知识库元数据..."
                    )
                kb_meta_data = await self._export_kb_metadata()

                # Snapshot the live KB registry on the event loop before the worker runs.
                kb_targets: list[tuple[str, Any | None, str, Path, Path]] = []
                seen_kb_ids: set[str] = set()
                for kb_id, kb_helper in list(self.kb_manager.kb_insts.items()):
                    seen_kb_ids.add(kb_id)
                    kb_name = getattr(getattr(kb_helper, "kb", None), "kb_name", kb_id)
                    kb_dir = Path(kb_helper.kb_dir)
                    media_dir = Path(kb_helper.kb_medias_dir)
                    kb_targets.append((kb_id, kb_helper, kb_name, kb_dir, media_dir))

                kb_db_path = getattr(
                    getattr(self.kb_manager, "kb_db", None), "db_path", None
                )
                kb_root = (
                    Path(kb_db_path).parent
                    if isinstance(kb_db_path, (str, Path))
                    else Path(get_astrbot_knowledge_base_path())
                )
                for kb_record in kb_meta_data.get("knowledge_bases", []):
                    kb_id = kb_record.get("kb_id")
                    if not kb_id or kb_id in seen_kb_ids:
                        continue
                    kb_dir = resolve_safe_kb_dir(kb_root, kb_id)
                    if kb_dir is None:
                        raise ValueError(
                            f"Unsafe knowledge base ID in metadata: {kb_id!r}"
                        )
                    seen_kb_ids.add(kb_id)
                    kb_name = kb_record.get("kb_name") or kb_id
                    kb_targets.append(
                        (kb_id, None, kb_name, kb_dir, kb_dir / "medias" / kb_id)
                    )

                kbs_with_chunks = {
                    doc.get("kb_id")
                    for doc in kb_meta_data.get("kb_documents", [])
                    if isinstance(doc, dict) and (doc.get("chunk_count") or 0) > 0
                }

                kb_exports = []
                total_kbs = len(kb_targets)
                for idx, (kb_id, kb_helper, kb_name, kb_dir, media_dir) in enumerate(
                    kb_targets
                ):
                    if progress_callback:
                        await progress_callback(
                            "kb_documents",
                            idx,
                            total_kbs,
                            f"正在导出知识库 {kb_name} 的文档数据...",
                        )
                    expect_docs = (kb_dir / "index.faiss").exists() or (
                        kb_id in kbs_with_chunks
                    )
                    vec_db = (
                        getattr(kb_helper, "vec_db", None)
                        if kb_helper is not None
                        else None
                    )
                    io_lock = getattr(vec_db, "io_lock", None)
                    faiss_snapshot_path: Path | None = None
                    # Hold FaissVecDB.io_lock (when loaded) across both document
                    # export and index copy so documents.json and index.faiss stay
                    # aligned and the worker never reads a live index path later.
                    async with AsyncExitStack() as kb_stack:
                        if isinstance(io_lock, asyncio.Lock):
                            await kb_stack.enter_async_context(io_lock)
                        doc_data = await self._export_kb_documents(
                            kb_helper,
                            kb_dir=kb_dir,
                            expect_documents=expect_docs,
                        )
                        index_path = kb_dir / "index.faiss"
                        if index_path.exists():
                            if snapshot_dir is None:
                                snapshot_dir = tempfile.TemporaryDirectory(
                                    prefix="astrbot_faiss_snapshot_"
                                )
                            faiss_snapshot_path = (
                                Path(snapshot_dir.name) / f"{idx}.faiss"
                            )
                            copy_fut = loop.run_in_executor(
                                None, shutil.copy2, index_path, faiss_snapshot_path
                            )
                            try:
                                await asyncio.shield(copy_fut)
                            except BaseException:
                                while not copy_fut.done():
                                    try:
                                        await asyncio.shield(copy_fut)
                                    except BaseException:
                                        pass
                                raise
                    kb_exports.append(
                        (kb_id, kb_dir, media_dir, doc_data, faiss_snapshot_path)
                    )

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            # Allocate a unique ZIP per export so failure cleanup cannot remove a concurrent export.
            fd, zip_path = tempfile.mkstemp(
                prefix=f"astrbot_backup_{timestamp}_", suffix=".zip", dir=output_dir
            )
            os.close(fd)

            logger.info(f"开始导出备份到 {zip_path}")

            cancel_event = threading.Event()
            progress_queue: asyncio.Queue[tuple[str, int, int, str] | None] | None = (
                asyncio.Queue() if progress_callback is not None else None
            )
            worker_fut: asyncio.Future[dict[str, str]] | None = None

            try:
                worker_fut = loop.run_in_executor(
                    None,
                    self._export_all_sync,
                    zip_path,
                    sqlite_db_path,
                    fallback_main_data,
                    kb_meta_data,
                    kb_exports,
                    loop,
                    progress_queue,
                    cancel_event,
                )
                if progress_queue is not None:
                    worker_fut.add_done_callback(
                        lambda _fut: progress_queue.put_nowait(None)
                    )
                    while True:
                        item = await progress_queue.get()
                        if item is None:
                            break
                        await progress_callback(*item)
                checksums = await asyncio.shield(worker_fut)
                self._checksums = checksums
                logger.info(f"备份导出完成: {zip_path}")
                return zip_path
            except BaseException as e:
                cancel_event.set()
                if worker_fut is not None:
                    while not worker_fut.done():
                        try:
                            await asyncio.shield(worker_fut)
                        except BaseException:
                            pass
                if os.path.exists(zip_path):
                    try:
                        os.remove(zip_path)
                    except OSError as remove_err:
                        logger.warning(
                            f"Failed to remove partial backup archive: {remove_err}"
                        )
                if isinstance(e, Exception):
                    logger.error(f"备份导出失败: {e}")
                raise
        finally:
            if snapshot_dir is not None:
                try:
                    snapshot_dir.cleanup()
                except OSError as cleanup_err:
                    logger.warning(
                        f"Failed to clean up temporary FAISS snapshot directory: {cleanup_err}"
                    )

    def _export_all_sync(
        self,
        zip_path: str,
        sqlite_db_path: Path | None,
        fallback_main_data: dict[str, list[dict]] | None,
        kb_meta_data: dict[str, Any],
        kb_exports: list[tuple[str, Path, Path, dict[str, Any], Path | None]] | None,
        loop: asyncio.AbstractEventLoop,
        progress_queue: asyncio.Queue[tuple[str, int, int, str] | None] | None,
        cancel_event: threading.Event,
    ) -> dict[str, str]:
        """Build the backup ZIP archive on a worker thread.

        All blocking SQLite reads, JSON serialization, SHA-256 hashing,
        directory walks, and ZIP compression run here so the asyncio event
        loop stays responsive.
        """
        checksums: dict[str, str] = {}

        def emit_progress(stage: str, current: int, total: int, message: str) -> None:
            if progress_queue is not None:
                try:
                    loop.call_soon_threadsafe(
                        progress_queue.put_nowait, (stage, current, total, message)
                    )
                except RuntimeError:
                    pass

        def write_member(
            zf: zipfile.ZipFile,
            archive_path: str,
            payload: bytes,
            *,
            checksum: bool = True,
        ) -> None:
            zf.writestr(archive_path, payload)
            if checksum:
                checksums[archive_path] = (
                    f"sha256:{hashlib.sha256(payload).hexdigest()}"
                )

        def write_json(
            zf: zipfile.ZipFile,
            archive_path: str,
            data: Any,
            *,
            checksum: bool = True,
        ) -> None:
            write_member(
                zf,
                archive_path,
                json.dumps(data, ensure_ascii=False, indent=2, default=str).encode(
                    "utf-8"
                ),
                checksum=checksum,
            )

        if cancel_event.is_set():
            raise asyncio.CancelledError()

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            # 1. Export main database
            main_table_counts: dict[str, int] | None = None
            if sqlite_db_path is not None:
                emit_progress("main_db", 0, 100, "正在导出主数据库...")
                (
                    main_table_counts,
                    attachments,
                    checksums["databases/main_db.json"],
                ) = self._stream_sqlite_main_db_to_zip(zf, sqlite_db_path, cancel_event)
                main_data: dict[str, list[dict]] = {"attachments": attachments}
            else:
                main_data = fallback_main_data or {}
                write_json(zf, "databases/main_db.json", main_data)
            emit_progress("main_db", 100, 100, "主数据库导出完成")

            # 2. Export knowledge bases
            exported_kb_media_dirs: dict[str, Path] = {}
            if kb_exports is not None:
                write_json(zf, "databases/kb_metadata.json", kb_meta_data)
                emit_progress("kb_metadata", 100, 100, "知识库元数据导出完成")

                for (
                    kb_id,
                    kb_dir,
                    media_dir,
                    doc_data,
                    faiss_snapshot_path,
                ) in kb_exports:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()
                    exported_kb_media_dirs[kb_id] = media_dir
                    write_json(zf, f"databases/kb_{kb_id}/documents.json", doc_data)
                    if faiss_snapshot_path is not None:
                        zf.write(
                            str(faiss_snapshot_path),
                            f"databases/kb_{kb_id}/index.faiss",
                        )
                    self._export_kb_media_files(
                        zf, kb_id, kb_dir, media_dir, cancel_event=cancel_event
                    )

                total_kbs = len(kb_exports)
                emit_progress(
                    "kb_documents", total_kbs, total_kbs, "知识库文档导出完成"
                )

            # 3. Export configuration files
            emit_progress("config", 0, 100, "正在导出配置文件...")
            if os.path.exists(self.config_path):
                config_bytes = Path(self.config_path).read_bytes()
                # Preserve original bytes while validating UTF-8 decodability.
                config_bytes.decode("utf-8-sig")
                write_member(zf, "config/cmd_config.json", config_bytes)
            mcp_config_path = Path(get_astrbot_data_path()) / "mcp_server.json"
            if mcp_config_path.is_file():
                write_member(zf, "config/mcp_server.json", mcp_config_path.read_bytes())
            emit_progress("config", 100, 100, "配置文件导出完成")

            # 4. Export attachments
            emit_progress("attachments", 0, 100, "正在导出附件...")
            self._export_attachments(
                zf, main_data.get("attachments", []), cancel_event=cancel_event
            )
            emit_progress("attachments", 100, 100, "附件导出完成")

            # 5. Export plugins and data directories
            emit_progress("directories", 0, 100, "正在导出插件和数据目录...")
            dir_stats = self._export_directories(zf, cancel_event=cancel_event)
            emit_progress("directories", 100, 100, "目录导出完成")

            # 6. Generate manifest
            emit_progress("manifest", 0, 100, "正在生成清单...")
            manifest = self._generate_manifest(
                main_data,
                kb_meta_data,
                dir_stats,
                exported_kb_media_dirs=exported_kb_media_dirs,
                main_table_counts=main_table_counts,
                checksums=checksums,
            )
            write_json(zf, "manifest.json", manifest, checksum=False)
            emit_progress("manifest", 100, 100, "清单生成完成")

        return checksums

    def _stream_sqlite_main_db_to_zip(
        self,
        zf: zipfile.ZipFile,
        db_path: Path,
        cancel_event: threading.Event,
    ) -> tuple[dict[str, int], list[dict], str]:
        """Stream all main SQLite tables directly into ``databases/main_db.json``.

        Uses a read-only snapshot transaction with ``yield_per`` batching and
        incremental SHA-256 hashing so multi-GB databases export with bounded
        memory and zero event-loop blocking.
        """
        table_counts: dict[str, int] = {}
        attachments: list[dict] = []
        hasher = hashlib.sha256()

        sync_engine = create_engine(
            URL.create("sqlite", database=str(db_path)),
            connect_args={"timeout": 30},
        )
        try:
            with Session(sync_engine) as session:
                session.execute(text("PRAGMA query_only=ON"))
                session.execute(text("BEGIN"))
                with zf.open("databases/main_db.json", "w", force_zip64=True) as entry:

                    def write_bytes(chunk: bytes) -> None:
                        entry.write(chunk)
                        hasher.update(chunk)

                    write_bytes(b"{\n")
                    for table_idx, (table_name, model_class) in enumerate(
                        MAIN_DB_MODELS.items()
                    ):
                        if cancel_event.is_set():
                            raise asyncio.CancelledError()
                        if table_idx > 0:
                            write_bytes(b",\n")
                        write_bytes(f"  {json.dumps(table_name)}: [".encode())
                        row_count = 0
                        try:
                            result = session.execute(
                                select(model_class).execution_options(
                                    yield_per=MAIN_DB_STREAM_BATCH_SIZE
                                )
                            )
                            try:
                                for batch in result.scalars().partitions(
                                    MAIN_DB_STREAM_BATCH_SIZE
                                ):
                                    if cancel_event.is_set():
                                        raise asyncio.CancelledError()
                                    for record in batch:
                                        if row_count > 0:
                                            write_bytes(b",")
                                        row = self._model_to_dict(record)
                                        if table_name == "attachments":
                                            attachments.append(row)
                                        write_bytes(b"\n    ")
                                        write_bytes(
                                            json.dumps(
                                                row, ensure_ascii=False, default=str
                                            ).encode("utf-8")
                                        )
                                        row_count += 1
                            finally:
                                result.close()
                            session.expunge_all()
                        except Exception as e:
                            logger.warning(f"Failed to export table {table_name}: {e}")
                            raise
                        write_bytes(b"\n  ]" if row_count else b"]")
                        table_counts[table_name] = row_count
                        logger.debug(f"Exported table {table_name}: {row_count} rows")
                    write_bytes(b"\n}\n")
        finally:
            sync_engine.dispose()

        return table_counts, attachments, f"sha256:{hasher.hexdigest()}"

    async def _export_main_database(self) -> dict[str, list[dict]]:
        """导出主数据库所有表"""
        export_data: dict[str, list[dict]] = {}

        async with self.main_db.get_db() as session:
            await session.execute(text("BEGIN"))
            for table_name, model_class in MAIN_DB_MODELS.items():
                try:
                    result = await session.execute(select(model_class))
                    records = result.scalars().all()
                    export_data[table_name] = [
                        self._model_to_dict(record) for record in records
                    ]
                    logger.debug(
                        f"导出表 {table_name}: {len(export_data[table_name])} 条记录"
                    )
                except Exception as e:
                    logger.warning(f"导出表 {table_name} 失败: {e}")
                    raise

        return export_data

    async def _export_kb_metadata(self) -> dict[str, list[dict]]:
        """导出知识库元数据库"""
        if not self.kb_manager:
            return {"knowledge_bases": [], "kb_documents": [], "kb_media": []}

        export_data: dict[str, list[dict]] = {}

        async with self.kb_manager.kb_db.get_db() as session:
            await session.execute(text("BEGIN"))
            for table_name, model_class in KB_METADATA_MODELS.items():
                result = await session.execute(select(model_class))
                records = result.scalars().all()
                export_data[table_name] = [
                    self._model_to_dict(record) for record in records
                ]
                logger.debug(
                    f"导出知识库表 {table_name}: {len(export_data[table_name])} 条记录"
                )

        return export_data

    async def _export_kb_documents(
        self,
        kb_helper: Any | None,
        kb_dir: Path | None = None,
        *,
        expect_documents: bool = False,
    ) -> dict[str, Any]:
        """Export document chunks for a knowledge base.

        Uses the initialized ``vec_db.document_storage`` when available and
        falls back to opening ``doc.db`` directly on disk when a knowledge base
        failed to initialize (for example, when its embedding provider is
        unavailable). Read failures propagate so export does not silently write
        an empty document list alongside an existing FAISS index.

        Args:
            kb_helper: Loaded ``KBHelper`` instance, or ``None`` if unloaded.
            kb_dir: Optional knowledge base directory override.
            expect_documents: Whether metadata or an existing FAISS index
                indicates that ``doc.db`` must be present.

        Returns:
            Dictionary containing the exported ``documents`` list.
        """
        vec_db = getattr(kb_helper, "vec_db", None) if kb_helper is not None else None
        document_storage = getattr(vec_db, "document_storage", None)
        if (
            document_storage is not None
            and getattr(document_storage, "engine", True) is not None
        ):
            docs = await document_storage.get_documents(
                metadata_filters={},
                offset=0,
                limit=None,
            )
            return {"documents": docs}

        resolved_kb_dir = kb_dir or (
            Path(kb_helper.kb_dir)
            if kb_helper is not None
            and isinstance(getattr(kb_helper, "kb_dir", None), (str, Path))
            else None
        )
        doc_db_path = resolved_kb_dir / "doc.db" if resolved_kb_dir else None
        if doc_db_path is None or not doc_db_path.is_file():
            if expect_documents:
                raise FileNotFoundError(
                    f"Missing knowledge base document store: {doc_db_path}"
                )
            return {"documents": []}

        from astrbot.core.db.vec_db.faiss_impl.document_storage import DocumentStorage

        temp_storage = DocumentStorage(str(doc_db_path))
        await temp_storage.connect()
        try:
            docs = await temp_storage.get_documents(
                metadata_filters={},
                offset=0,
                limit=None,
            )
            return {"documents": docs}
        finally:
            await temp_storage.close()

    def _export_kb_media_files(
        self,
        zf: zipfile.ZipFile,
        kb_id: str,
        kb_dir: Path,
        media_dir: Path,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """导出知识库的多媒体文件"""
        if not media_dir.exists():
            return
        for root, _, files in os.walk(media_dir):
            for file in files:
                if cancel_event is not None and cancel_event.is_set():
                    raise asyncio.CancelledError()
                file_path = Path(root) / file
                rel_path = file_path.relative_to(kb_dir)
                zf.write(str(file_path), f"files/kb_media/{kb_id}/{rel_path}")

    def _export_directories(
        self,
        zf: zipfile.ZipFile,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, dict[str, int]]:
        """导出插件和其他数据目录

        Returns:
            dict: 每个目录的统计信息 {dir_name: {"files": count, "size": bytes}}
        """
        stats: dict[str, dict[str, int]] = {}
        backup_directories = get_backup_directories()
        skipped_files = 0
        skipped_samples: list[str] = []

        for dir_name, dir_path in backup_directories.items():
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError()
            full_path = Path(dir_path)
            if not full_path.exists():
                logger.debug(f"目录不存在，跳过: {full_path}")
                continue

            file_count = 0
            total_size = 0

            try:
                for root, dirs, files in os.walk(full_path):
                    root_path = Path(root)
                    # Skip bytecode and rebuildable plugin cache directories
                    dirs[:] = [
                        d
                        for d in dirs
                        if not _should_skip_backup_dir(dir_name, root_path, d)
                    ]

                    # Process primary files before SQLite sidecars (-wal/-shm/-journal)
                    # so sidecars are skipped only for databases snapshotted cleanly
                    primary_files: list[tuple[str, str | None]] = []
                    sidecar_files: list[tuple[str, str | None]] = []
                    for file in files:
                        if cancel_event is not None and cancel_event.is_set():
                            raise asyncio.CancelledError()
                        # Skip bytecode and transient runtime PID files
                        if file.endswith(EXCLUDED_TRANSIENT_FILE_SUFFIXES):
                            continue
                        lowered_file = file.lower()
                        matched_suffix = next(
                            (
                                suffix
                                for suffix in SQLITE_SIDECAR_SUFFIXES
                                if lowered_file.endswith(suffix)
                            ),
                            None,
                        )
                        if matched_suffix is not None:
                            sidecar_files.append((file, file[: -len(matched_suffix)]))
                        else:
                            primary_files.append((file, None))

                    snapshotted_dbs: set[str] = set()
                    for file, base_name in (*primary_files, *sidecar_files):
                        if cancel_event is not None and cancel_event.is_set():
                            raise asyncio.CancelledError()
                        if (
                            base_name is not None
                            and os.path.normcase(base_name) in snapshotted_dbs
                        ):
                            continue

                        file_path = root_path / file
                        try:
                            # Compute relative path and size before writing so stats match archived files on error
                            rel_path = file_path.relative_to(full_path)
                            archive_path = f"directories/{dir_name}/{rel_path}"
                            snapshot_size = (
                                None
                                if base_name is not None
                                else _write_sqlite_snapshot(
                                    zf, file_path, archive_path, cancel_event
                                )
                            )
                            if snapshot_size is not None:
                                file_size = snapshot_size
                                snapshotted_dbs.add(os.path.normcase(file))
                            else:
                                file_size = file_path.stat().st_size
                                zf.write(str(file_path), archive_path)
                        except Exception as e:
                            if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                                raise
                            if isinstance(e, PermissionError) and file.endswith(
                                ".lock"
                            ):
                                logger.debug(
                                    f"Skipped locked runtime file during backup export {file_path}: {e}"
                                )
                                continue
                            skipped_files += 1
                            if len(skipped_samples) < SKIPPED_FILE_SAMPLE_LIMIT:
                                skipped_samples.append(f"{file_path} ({e})")
                            logger.debug(
                                f"Skipped unreadable or inaccessible file during backup export {file_path}: {e}"
                            )
                            continue
                        file_count += 1
                        total_size += file_size

                stats[dir_name] = {"files": file_count, "size": total_size}
                logger.debug(
                    f"导出目录 {dir_name}: {file_count} 个文件, {total_size} 字节"
                )
            except Exception as e:
                if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                    raise
                logger.warning(f"导出目录 {dir_path} 失败: {e}")
                stats[dir_name] = {"files": 0, "size": 0}

        if skipped_files:
            samples_str = ", ".join(skipped_samples)
            logger.warning(
                f"Backup export skipped {skipped_files} unreadable or locked file(s); samples: {samples_str}"
            )

        return stats

    def _export_attachments(
        self,
        zf: zipfile.ZipFile,
        attachments: list[dict],
        cancel_event: threading.Event | None = None,
    ) -> None:
        """导出附件文件"""
        for attachment in attachments:
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError()
            try:
                file_path = attachment.get("path", "")
                if file_path and os.path.exists(file_path):
                    # 使用 attachment_id 作为文件名
                    attachment_id = attachment.get("attachment_id", "")
                    ext = os.path.splitext(file_path)[1]
                    archive_path = f"files/attachments/{attachment_id}{ext}"
                    zf.write(file_path, archive_path)
            except Exception as e:
                logger.warning(f"导出附件失败: {e}")

    def _model_to_dict(self, record: Any) -> dict:
        """将 SQLModel 实例转换为字典

        这是数据库无关的序列化方式，支持未来迁移到其他数据库。
        """
        # 使用 SQLModel 内置的 model_dump 方法（如果可用）
        if hasattr(record, "model_dump"):
            data = record.model_dump(mode="python")
            # 处理 datetime 类型
            for key, value in data.items():
                if isinstance(value, datetime):
                    data[key] = value.isoformat()
            return data

        # 回退到手动提取
        data = {}
        # 使用 inspect 获取表信息
        from sqlalchemy import inspect as sa_inspect

        mapper = sa_inspect(record.__class__)
        for column in mapper.columns:
            value = getattr(record, column.name)
            # 处理 datetime 类型 - 统一转为 ISO 格式字符串
            if isinstance(value, datetime):
                value = value.isoformat()
            data[column.name] = value
        return data

    def _add_checksum(self, path: str, content: str | bytes) -> None:
        """计算并添加文件校验和"""
        if isinstance(content, str):
            content = content.encode("utf-8")
        checksum = hashlib.sha256(content).hexdigest()
        self._checksums[path] = f"sha256:{checksum}"

    def _generate_manifest(
        self,
        main_data: dict[str, list[dict]],
        kb_meta_data: dict[str, list[dict]],
        dir_stats: dict[str, dict[str, int]] | None = None,
        *,
        exported_kb_dirs: dict[str, Path] | None = None,
        exported_kb_media_dirs: dict[str, Path] | None = None,
        main_table_counts: dict[str, int] | None = None,
        checksums: dict[str, str] | None = None,
    ) -> dict:
        """生成备份清单"""
        if dir_stats is None:
            dir_stats = {}
        resolved_checksums = self._checksums if checksums is None else checksums
        if exported_kb_media_dirs is not None:
            kb_ids = list(exported_kb_media_dirs.keys())
            kb_media_lookup = exported_kb_media_dirs
        else:
            kb_insts = self.kb_manager.kb_insts if self.kb_manager else {}
            kb_ids = list(dict.fromkeys([*kb_insts.keys(), *(exported_kb_dirs or {})]))
            kb_media_lookup = {
                kb_id: (
                    Path(kb_insts[kb_id].kb_medias_dir)
                    if kb_id in kb_insts
                    else exported_kb_dirs[kb_id] / "medias" / kb_id  # type: ignore[index]
                )
                for kb_id in kb_ids
            }
        kb_document_tables = dict.fromkeys(kb_ids, "documents")

        # 收集附件文件列表
        attachment_files = []
        for attachment in main_data.get("attachments", []):
            attachment_id = attachment.get("attachment_id", "")
            path = attachment.get("path", "")
            if attachment_id and path:
                ext = os.path.splitext(path)[1]
                attachment_files.append(f"{attachment_id}{ext}")

        # 收集知识库媒体文件
        kb_media_files: dict[str, list[str]] = {}
        for kb_id in kb_ids:
            media_dir = kb_media_lookup[kb_id]
            if media_dir.exists():
                media_files = [f for _, _, files in os.walk(media_dir) for f in files]
                if media_files:
                    kb_media_files[kb_id] = media_files

        has_config = (
            "config/cmd_config.json" in resolved_checksums
            or "config/mcp_server.json" in resolved_checksums
        )
        has_knowledge_bases = bool(kb_meta_data.get("knowledge_bases")) or bool(
            kb_document_tables
        )

        manifest = {
            "version": BACKUP_MANIFEST_VERSION,
            "astrbot_version": VERSION,
            "exported_at": datetime.now(UTC).isoformat(),
            "origin": "exported",  # 标记备份来源：exported=本实例导出, uploaded=用户上传
            "has_knowledge_bases": has_knowledge_bases,
            "has_config": has_config,
            "schema_version": {
                "main_db": "v4",
                "kb_db": "v1",
            },
            "tables": {
                "main_db": (
                    list(main_table_counts.keys())
                    if main_table_counts is not None
                    else list(main_data.keys())
                ),
                "kb_metadata": list(kb_meta_data.keys()),
                "kb_documents": kb_document_tables,
            },
            "files": {
                "attachments": attachment_files,
                "kb_media": kb_media_files,
            },
            "directories": list(dir_stats.keys()),
            "checksums": resolved_checksums,
            "statistics": {
                "main_db": (
                    dict(main_table_counts)
                    if main_table_counts is not None
                    else {table: len(records) for table, records in main_data.items()}
                ),
                "kb_metadata": {
                    table: len(records) for table, records in kb_meta_data.items()
                },
                "directories": dir_stats,
            },
        }

        return manifest
