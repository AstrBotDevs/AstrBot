"""AstrBot 数据导出器

负责将所有数据导出为 ZIP 备份文件。
导出格式为 JSON，这是数据库无关的方案，支持未来向 MySQL/PostgreSQL 迁移。
"""

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, text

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
# Maximum number of skipped-file samples included in the summary warning
SKIPPED_FILE_SAMPLE_LIMIT = 5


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
) -> int | None:
    """Snapshot a live SQLite database into the backup archive.

    Detects SQLite databases via their 16-byte header regardless of file
    extension, creates a consistent point-in-time snapshot via
    ``sqlite3.Connection.backup()`` in an isolated temporary directory, and
    writes that clean snapshot into ``zf``. If creating the snapshot fails (for
    example on a corrupted, encrypted, or persistently locked file), logs a
    warning and returns ``None`` so the caller can fall back to copying the raw
    file and its sidecars.

    Args:
        zf: Open backup ZIP archive receiving the snapshot.
        file_path: Source file path on disk.
        archive_path: Destination member path inside ``zf``.

    Returns:
        Snapshot size in bytes if ``file_path`` is a SQLite database and was
        snapshotted into ``zf``, or ``None`` if ``file_path`` is not a SQLite
        database or snapshot creation failed.
    """
    with open(file_path, "rb") as f:
        header = f.read(len(SQLITE_MAGIC_HEADER))
    if header != SQLITE_MAGIC_HEADER:
        return None

    try:
        tmp_ctx = tempfile.TemporaryDirectory(
            prefix="astrbot_sqlite_snapshot_",
            ignore_cleanup_errors=True,
        )
    except OSError as e:
        logger.warning(
            f"Failed to create temporary directory for SQLite snapshot of "
            f"{file_path}, falling back to raw copy: {e}"
        )
        return None

    with tmp_ctx as tmp_dir:
        snapshot_path = Path(tmp_dir) / "snapshot.db"
        try:
            source_uri = f"{file_path.resolve().as_uri()}?mode=ro"
            with (
                closing(
                    sqlite3.connect(
                        source_uri, uri=True, timeout=SQLITE_BACKUP_TIMEOUT_SECONDS
                    )
                ) as src_conn,
                closing(sqlite3.connect(str(snapshot_path))) as dst_conn,
            ):
                src_conn.backup(dst_conn)
        except (sqlite3.Error, OSError) as e:
            logger.warning(
                f"Failed to create SQLite online snapshot for {file_path}, "
                f"falling back to raw copy: {e}"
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

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # Allocate a unique ZIP per export so failure cleanup cannot remove a concurrent export.
        fd, zip_path = tempfile.mkstemp(
            prefix=f"astrbot_backup_{timestamp}_", suffix=".zip", dir=output_dir
        )
        os.close(fd)

        logger.info(f"开始导出备份到 {zip_path}")
        self._checksums = {}
        exported_kb_dirs: dict[str, Path] = {}

        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                # 1. 导出主数据库
                if progress_callback:
                    await progress_callback("main_db", 0, 100, "正在导出主数据库...")
                main_data = await self._export_main_database()
                main_db_json = json.dumps(
                    main_data, ensure_ascii=False, indent=2, default=str
                )
                zf.writestr("databases/main_db.json", main_db_json)
                self._add_checksum("databases/main_db.json", main_db_json)
                if progress_callback:
                    await progress_callback("main_db", 100, 100, "主数据库导出完成")

                # 2. 导出知识库数据
                kb_meta_data: dict[str, Any] = {
                    "knowledge_bases": [],
                    "kb_documents": [],
                    "kb_media": [],
                }
                if self.kb_manager:
                    if progress_callback:
                        await progress_callback(
                            "kb_metadata", 0, 100, "正在导出知识库元数据..."
                        )
                    kb_meta_data = await self._export_kb_metadata()
                    kb_meta_json = json.dumps(
                        kb_meta_data, ensure_ascii=False, indent=2, default=str
                    )
                    zf.writestr("databases/kb_metadata.json", kb_meta_json)
                    self._add_checksum("databases/kb_metadata.json", kb_meta_json)
                    if progress_callback:
                        await progress_callback(
                            "kb_metadata", 100, 100, "知识库元数据导出完成"
                        )

                    # Export both loaded KB instances and any unloaded KBs recorded in kb.db
                    kb_insts = self.kb_manager.kb_insts
                    kb_targets: list[tuple[str, Any | None, str, Path]] = []
                    seen_kb_ids: set[str] = set()
                    for kb_id, kb_helper in kb_insts.items():
                        seen_kb_ids.add(kb_id)
                        kb_name = getattr(
                            getattr(kb_helper, "kb", None), "kb_name", kb_id
                        )
                        kb_dir = Path(kb_helper.kb_dir)
                        kb_targets.append((kb_id, kb_helper, kb_name, kb_dir))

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
                        kb_targets.append((kb_id, None, kb_name, kb_dir))

                    kbs_with_chunks = {
                        doc.get("kb_id")
                        for doc in kb_meta_data.get("kb_documents", [])
                        if isinstance(doc, dict) and (doc.get("chunk_count") or 0) > 0
                    }

                    total_kbs = len(kb_targets)
                    for idx, (kb_id, kb_helper, kb_name, kb_dir) in enumerate(
                        kb_targets
                    ):
                        exported_kb_dirs[kb_id] = kb_dir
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
                        doc_data = await self._export_kb_documents(
                            kb_helper,
                            kb_dir=kb_dir,
                            expect_documents=expect_docs,
                        )
                        doc_json = json.dumps(
                            doc_data, ensure_ascii=False, indent=2, default=str
                        )
                        doc_path = f"databases/kb_{kb_id}/documents.json"
                        zf.writestr(doc_path, doc_json)
                        self._add_checksum(doc_path, doc_json)

                        # 导出 FAISS 索引文件
                        await self._export_faiss_index(
                            zf, kb_helper, kb_id, kb_dir=kb_dir
                        )

                        # 导出知识库多媒体文件
                        await self._export_kb_media_files(
                            zf, kb_helper, kb_id, kb_dir=kb_dir
                        )

                    if progress_callback:
                        await progress_callback(
                            "kb_documents", total_kbs, total_kbs, "知识库文档导出完成"
                        )

                # 3. 导出配置文件
                if progress_callback:
                    await progress_callback("config", 0, 100, "正在导出配置文件...")
                if os.path.exists(self.config_path):
                    with open(self.config_path, encoding="utf-8") as f:
                        config_content = f.read()
                    zf.writestr("config/cmd_config.json", config_content)
                    self._add_checksum("config/cmd_config.json", config_content)
                mcp_config_path = Path(get_astrbot_data_path()) / "mcp_server.json"
                if mcp_config_path.is_file():
                    mcp_content = mcp_config_path.read_bytes()
                    zf.writestr("config/mcp_server.json", mcp_content)
                    self._add_checksum("config/mcp_server.json", mcp_content)
                if progress_callback:
                    await progress_callback("config", 100, 100, "配置文件导出完成")

                # 4. 导出附件文件
                if progress_callback:
                    await progress_callback("attachments", 0, 100, "正在导出附件...")
                await self._export_attachments(zf, main_data.get("attachments", []))
                if progress_callback:
                    await progress_callback("attachments", 100, 100, "附件导出完成")

                # 5. 导出插件和其他目录
                if progress_callback:
                    await progress_callback(
                        "directories", 0, 100, "正在导出插件和数据目录..."
                    )
                dir_stats = await self._export_directories(zf)
                if progress_callback:
                    await progress_callback("directories", 100, 100, "目录导出完成")

                # 6. 生成 manifest
                if progress_callback:
                    await progress_callback("manifest", 0, 100, "正在生成清单...")
                manifest = self._generate_manifest(
                    main_data,
                    kb_meta_data,
                    dir_stats,
                    exported_kb_dirs=exported_kb_dirs,
                )
                manifest_json = json.dumps(manifest, ensure_ascii=False, indent=2)
                zf.writestr("manifest.json", manifest_json)
                if progress_callback:
                    await progress_callback("manifest", 100, 100, "清单生成完成")

            logger.info(f"备份导出完成: {zip_path}")
            return zip_path

        except Exception as e:
            logger.error(f"备份导出失败: {e}")
            # 清理失败的文件
            if os.path.exists(zip_path):
                os.remove(zip_path)
            raise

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

    async def _export_faiss_index(
        self,
        zf: zipfile.ZipFile,
        kb_helper: Any | None,
        kb_id: str,
        kb_dir: Path | None = None,
    ) -> None:
        """导出 FAISS 索引文件"""
        resolved_kb_dir = kb_dir or (Path(kb_helper.kb_dir) if kb_helper else None)
        if resolved_kb_dir is None:
            return
        index_path = resolved_kb_dir / "index.faiss"
        if index_path.exists():
            archive_path = f"databases/kb_{kb_id}/index.faiss"
            zf.write(str(index_path), archive_path)
            logger.debug(f"导出 FAISS 索引: {archive_path}")

    async def _export_kb_media_files(
        self,
        zf: zipfile.ZipFile,
        kb_helper: Any | None,
        kb_id: str,
        kb_dir: Path | None = None,
    ) -> None:
        """导出知识库的多媒体文件"""
        resolved_kb_dir = kb_dir or (Path(kb_helper.kb_dir) if kb_helper else None)
        if resolved_kb_dir is None:
            return
        media_dir = (
            Path(kb_helper.kb_medias_dir)
            if kb_helper is not None
            else resolved_kb_dir / "medias" / kb_id
        )
        if not media_dir.exists():
            return

        for root, _, files in os.walk(media_dir):
            for file in files:
                file_path = Path(root) / file
                rel_path = file_path.relative_to(resolved_kb_dir)
                zf.write(str(file_path), f"files/kb_media/{kb_id}/{rel_path}")

    async def _export_directories(
        self, zf: zipfile.ZipFile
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
                        # Skip .pyc / .pyo bytecode files
                        if file.endswith((".pyc", ".pyo")):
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
                                else _write_sqlite_snapshot(zf, file_path, archive_path)
                            )
                            if snapshot_size is not None:
                                file_size = snapshot_size
                                snapshotted_dbs.add(os.path.normcase(file))
                            else:
                                file_size = file_path.stat().st_size
                                zf.write(str(file_path), archive_path)
                        except Exception as e:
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
                logger.warning(f"导出目录 {dir_path} 失败: {e}")
                stats[dir_name] = {"files": 0, "size": 0}

        if skipped_files:
            samples_str = ", ".join(skipped_samples)
            logger.warning(
                f"Backup export skipped {skipped_files} unreadable or locked file(s); samples: {samples_str}"
            )

        return stats

    async def _export_attachments(
        self, zf: zipfile.ZipFile, attachments: list[dict]
    ) -> None:
        """导出附件文件"""
        for attachment in attachments:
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
    ) -> dict:
        """生成备份清单"""
        if dir_stats is None:
            dir_stats = {}
        kb_insts = self.kb_manager.kb_insts if self.kb_manager else {}
        kb_ids = list(dict.fromkeys([*kb_insts.keys(), *(exported_kb_dirs or {})]))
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
            media_dir = (
                Path(kb_insts[kb_id].kb_medias_dir)
                if kb_id in kb_insts
                else exported_kb_dirs[kb_id] / "medias" / kb_id  # type: ignore[index]
            )
            if media_dir.exists():
                media_files = [f for _, _, files in os.walk(media_dir) for f in files]
                if media_files:
                    kb_media_files[kb_id] = media_files

        has_config = (
            "config/cmd_config.json" in self._checksums
            or "config/mcp_server.json" in self._checksums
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
                "main_db": list(main_data.keys()),
                "kb_metadata": list(kb_meta_data.keys()),
                "kb_documents": kb_document_tables,
            },
            "files": {
                "attachments": attachment_files,
                "kb_media": kb_media_files,
            },
            "directories": list(dir_stats.keys()),
            "checksums": self._checksums,
            "statistics": {
                "main_db": {
                    table: len(records) for table, records in main_data.items()
                },
                "kb_metadata": {
                    table: len(records) for table, records in kb_meta_data.items()
                },
                "directories": dir_stats,
            },
        }

        return manifest
