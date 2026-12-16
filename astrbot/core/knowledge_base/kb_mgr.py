import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from types import EllipsisType

from sqlalchemy.exc import IntegrityError  # type: ignore

from astrbot.core import astrbot_config, logger
from astrbot.core.i18n import get_config_locale, translate
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.utils.astrbot_path import get_astrbot_knowledge_base_path

# from .chunking.fixed_size import FixedSizeChunker
from .chunking.recursive import RecursiveCharacterChunker
from .kb_db_sqlite import KBSQLiteDatabase
from .kb_helper import KBHelper
from .models import KBDocument, KnowledgeBase, validate_dense_weight
from .retrieval.manager import RetrievalManager, RetrievalResult
from .retrieval.rank_fusion import RankFusion
from .retrieval.sparse_retriever import SparseRetriever

FILES_PATH = get_astrbot_knowledge_base_path()
DB_PATH = Path(FILES_PATH) / "kb.db"
"""Knowledge Base storage root directory"""
CHUNKER = RecursiveCharacterChunker()


class KnowledgeBaseManager:
    kb_db: KBSQLiteDatabase
    retrieval_manager: RetrievalManager

    def __init__(
        self,
        provider_manager: ProviderManager,
    ) -> None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.provider_manager = provider_manager
        self._session_deleted_callback_registered = False

        self.kb_insts: dict[str, KBHelper] = {}
        self._pending_close: set[KBHelper] = set()
        self._creation_lock = asyncio.Lock()

    async def initialize(self) -> None:
        """初始化知识库模块"""
        try:
            # 初始化数据库
            await self._init_kb_database()

            # 初始化检索管理器
            sparse_retriever = SparseRetriever(self.kb_db)
            rank_fusion = RankFusion(self.kb_db)
            self.retrieval_manager = RetrievalManager(
                sparse_retriever=sparse_retriever,
                rank_fusion=rank_fusion,
                kb_db=self.kb_db,
            )
            await self.load_kbs()

        except ImportError as e:
            logger.error(f"知识库模块导入失败: {e}")
            logger.warning("请确保已安装所需依赖: pypdf, aiofiles, Pillow, rank-bm25")
        except Exception as e:
            logger.error(f"知识库模块初始化失败: {e}", exc_info=True)

    async def _init_kb_database(self) -> None:
        self.kb_db = KBSQLiteDatabase(DB_PATH.as_posix())
        await self.kb_db.initialize()
        await self.kb_db.migrate_to_v1()
        await self.kb_db.migrate_to_v2()
        logger.info(f"KnowledgeBase database initialized: {DB_PATH}")

    async def load_kbs(self) -> None:
        """加载所有知识库实例"""
        kb_records = await self.kb_db.list_kbs()
        for record in kb_records:
            kb_helper = KBHelper(
                kb_db=self.kb_db,
                kb=record,
                provider_manager=self.provider_manager,
                kb_root_dir=FILES_PATH,
                chunker=CHUNKER,
            )
            try:
                await kb_helper.initialize()
            except Exception as e:
                kb_helper.init_error = str(e)
                logger.error(
                    f"知识库 {record.kb_name}({record.kb_id}) 初始化失败: {e}",
                    exc_info=True,
                )
            self.kb_insts[record.kb_id] = kb_helper

    async def create_kb(
        self,
        kb_name: str,
        description: str | None = None,
        emoji: str | None = None,
        embedding_provider_id: str | None = None,
        rerank_provider_id: str | None = None,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        top_k_dense: int | None = None,
        top_k_sparse: int | None = None,
        top_m_final: int | None = None,
        dense_weight: float | None = None,
    ) -> KBHelper:
        """创建新的知识库实例"""
        if embedding_provider_id is None:
            raise ValueError("创建知识库时必须提供embedding_provider_id")
        # 预先检查名称是否已存在，避免依赖异常字符串匹配
        existing = await self.kb_db.get_kb_by_name(kb_name)
        if existing:
            raise ValueError(f"知识库名称 '{kb_name}' 已存在")

        kb = KnowledgeBase(
            kb_name=kb_name,
            description=description,
            emoji=emoji or "📚",
            embedding_provider_id=embedding_provider_id,
            rerank_provider_id=rerank_provider_id,
            chunk_size=chunk_size if chunk_size is not None else 512,
            chunk_overlap=chunk_overlap if chunk_overlap is not None else 50,
            top_k_dense=top_k_dense if top_k_dense is not None else 50,
            top_k_sparse=top_k_sparse if top_k_sparse is not None else 50,
            top_m_final=top_m_final if top_m_final is not None else 5,
            dense_weight=validate_dense_weight(dense_weight),
        )
        try:
            async with self._creation_lock, self.kb_db.get_db() as session:
                session.add(kb)
                await session.flush()

                kb_helper = KBHelper(
                    kb_db=self.kb_db,
                    kb=kb,
                    provider_manager=self.provider_manager,
                    kb_root_dir=FILES_PATH,
                    chunker=CHUNKER,
                )
                try:
                    await kb_helper.initialize()
                    await session.commit()
                except BaseException:
                    await self._close_helper(kb_helper)
                    raise
                self.kb_insts[kb.kb_id] = kb_helper
                return kb_helper
        except IntegrityError as e:
            logger.exception("创建知识库失败：唯一约束冲突")
            raise ValueError(f"知识库名称 '{kb_name}' 已存在") from e
        except Exception:
            logger.exception("创建知识库失败")
            raise

    async def get_kb(self, kb_id: str) -> KBHelper | None:
        """获取知识库实例"""
        if kb_id in self.kb_insts:
            return self.kb_insts[kb_id]

    async def get_kb_by_name(self, kb_name: str) -> KBHelper | None:
        """通过名称获取知识库实例

        Args:
            kb_name: 知识库名称或 UUID

        Returns:
            KBHelper | None: 知识库实例，未找到返回 None
        """
        # 首先按名称匹配
        for kb_helper in self.kb_insts.values():
            if kb_helper.kb.kb_name == kb_name:
                return kb_helper

        # 如果没找到，尝试按 UUID 匹配（兼容旧配置）
        if kb_name in self.kb_insts:
            return self.kb_insts[kb_name]

        return None

    @asynccontextmanager
    async def prepare_storage_removal(
        self, kb_id: str | None = None
    ) -> AsyncIterator[None]:
        """Close stores before removing a KB or replacing all KB data.

        Args:
            kb_id: The KB to delete, or None for a replace restore.

        Raises:
            ValueError: If a selected store is busy.
        """
        async with AsyncExitStack() as locks:
            if kb_id is None:
                # Keep the registry stable while acquiring each KB's update lock.
                await locks.enter_async_context(self._creation_lock)
                ids = sorted(self.kb_insts)
            else:
                ids = [kb_id]
            for key in ids:
                await locks.enter_async_context(
                    self.kb_db.metadata_locks.acquire_lock(key)
                )

            blocked = []
            try:
                # Fail fast: an uploader may need the metadata lock to finish.
                for key in ids:
                    if helper := self.kb_insts.get(key):
                        helper.block_storage()
                        blocked.append(helper)

                # Retired helpers may still hold Windows file handles. A failed
                # retry must abort before either database is changed.
                for old in tuple(self._pending_close):
                    if kb_id is None or old.kb.kb_id == kb_id:
                        await old.terminate()
                        self._pending_close.discard(old)
                for helper in blocked:
                    await helper.terminate()
                yield
            finally:
                # On abort, release every surviving helper before awaiting I/O.
                remaining = [
                    helper
                    for helper in blocked
                    if self.kb_insts.get(helper.kb.kb_id) is helper
                ]
                for helper in remaining:
                    helper.storage_blocked = False
                for helper in remaining:
                    if not helper.storage_open and not helper.init_error:
                        try:
                            await helper.initialize()
                        except Exception as exc:
                            helper.init_error = str(exc)
                            logger.exception("Failed to reopen KB %s", helper.kb.kb_id)

    async def delete_kb(self, kb_id: str) -> bool:
        """删除知识库实例"""
        async with self.prepare_storage_removal(kb_id):
            kb_helper = await self.get_kb(kb_id)
            if not kb_helper:
                return False
            async with self.kb_db.get_db() as session:
                await session.delete(kb_helper.kb)
                await session.commit()
                self.kb_insts.pop(kb_id)
            await kb_helper.delete_vec_db()
            return True

    async def list_kbs(self) -> list[KnowledgeBase]:
        """列出所有知识库实例"""
        kbs = [kb_helper.kb for kb_helper in self.kb_insts.values()]
        return kbs

    async def update_kb(
        self,
        kb_id: str,
        kb_name: str | None = None,
        description: str | None = None,
        emoji: str | None = None,
        embedding_provider_id: str | None = None,
        rerank_provider_id: str | None | EllipsisType = ...,
        chunk_size: int | None = None,
        chunk_overlap: int | None = None,
        top_k_dense: int | None = None,
        top_k_sparse: int | None = None,
        top_m_final: int | None = None,
        dense_weight: float | None | EllipsisType = ...,
    ) -> KBHelper | None:
        """Apply a partial update against the latest committed settings.

        Returns:
            The active helper, including the original helper on provider
            initialization failure, or None if the KB no longer exists.
        """
        async with self.kb_db.metadata_locks.acquire_lock(kb_id):
            current = await self.get_kb(kb_id)
            if current is None:
                return None
            # Keep uncommitted settings off the live helper.
            kb = await self.kb_db.get_kb_by_id(kb_id)
            if kb is None:
                return None

            if kb_name is not None:
                kb.kb_name = kb_name
            if description is not None:
                kb.description = description
            if emoji is not None:
                kb.emoji = emoji
            if embedding_provider_id is not None:
                kb.embedding_provider_id = embedding_provider_id
            if rerank_provider_id is not ...:
                kb.rerank_provider_id = rerank_provider_id
            if chunk_size is not None:
                kb.chunk_size = chunk_size
            if chunk_overlap is not None:
                kb.chunk_overlap = chunk_overlap
            if top_k_dense is not None:
                kb.top_k_dense = top_k_dense
            if top_k_sparse is not None:
                kb.top_k_sparse = top_k_sparse
            if top_m_final is not None:
                kb.top_m_final = top_m_final
            if dense_weight is not ...:
                kb.dense_weight = validate_dense_weight(dense_weight)

            replacement = None
            changing_provider = (
                kb.embedding_provider_id != current.kb.embedding_provider_id
                or kb.rerank_provider_id != current.kb.rerank_provider_id
            )
            if changing_provider:
                replacement = KBHelper(
                    kb_db=self.kb_db,
                    kb=kb,
                    provider_manager=self.provider_manager,
                    kb_root_dir=FILES_PATH,
                    chunker=CHUNKER,
                )
                current.block_storage()
            else:
                await current.refresh_embedding_provider()

            published = False
            try:
                if replacement is not None:
                    try:
                        await replacement.initialize()
                    except Exception:
                        logger.exception(
                            "Failed to initialize providers for KB %s", kb_id
                        )
                        return current

                async with self.kb_db.get_db() as session:
                    session.add(kb)
                    await session.flush()
                    await session.refresh(kb)
                    await session.commit()
                    if replacement is None:
                        current.kb = kb
                        return current
                    self.kb_insts[kb_id] = replacement
                    published = True
            finally:
                if replacement is not None and not published:
                    current.storage_blocked = False
                    await self._close_helper(replacement)

            # Record failed cleanup before a delete or restore can take the lock.
            await self._close_helper(current)
            return replacement

    async def _close_helper(self, helper: KBHelper) -> None:
        """Retry incomplete cleanup at shutdown without masking the update result."""
        try:
            await helper.terminate()
        except asyncio.CancelledError:
            self._pending_close.add(helper)
            raise
        except Exception:
            logger.warning("Failed to close KB %s", helper.kb.kb_id, exc_info=True)
            self._pending_close.add(helper)

    async def retrieve(
        self,
        query: str,
        kb_names: list[str],
        top_k_fusion: int = 20,
        top_m_final: int = 5,
        locale: str | None = None,
        dense_weight: float | None = None,
    ) -> dict | None:
        """从指定知识库中检索相关内容"""
        kb_ids = []
        kb_id_helper_map = {}
        for kb_name in kb_names:
            if kb_helper := await self.get_kb_by_name(kb_name):
                kb_ids.append(kb_helper.kb.kb_id)
                kb_id_helper_map[kb_helper.kb.kb_id] = kb_helper

        if not kb_ids:
            return {}

        results = await self.retrieval_manager.retrieve(
            query=query,
            kb_ids=kb_ids,
            kb_id_helper_map=kb_id_helper_map,
            top_k_fusion=top_k_fusion,
            top_m_final=top_m_final,
            dense_weight=dense_weight,
        )
        if not results:
            return None

        context_text = self._format_context(results, locale=locale)

        results_dict = [
            {
                "chunk_id": r.chunk_id,
                "doc_id": r.doc_id,
                "kb_id": r.kb_id,
                "kb_name": r.kb_name,
                "doc_name": r.doc_name,
                "chunk_index": r.metadata.get("chunk_index", 0),
                "content": r.content,
                "score": r.score,
                "char_count": r.metadata.get("char_count", 0),
            }
            for r in results
        ]

        return {
            "context_text": context_text,
            "results": results_dict,
        }

    def _format_context(
        self,
        results: list[RetrievalResult],
        locale: str | None = None,
    ) -> str:
        """格式化知识上下文

        Args:
            results: 检索结果列表
            locale: 可选语言代码

        Returns:
            str: 格式化的上下文文本

        """
        resolved_locale = (
            locale if locale is not None else get_config_locale(astrbot_config)
        )
        lines = [translate("kb_context_header", locale=resolved_locale)]

        for i, result in enumerate(results, 1):
            lines.append(
                translate(
                    "kb_context_item",
                    locale=resolved_locale,
                    index=i,
                    kb_name=result.kb_name,
                    doc_name=result.doc_name,
                    content=result.content,
                    score=result.score,
                )
            )

        return "\n".join(lines)

    async def terminate(self) -> None:
        """终止所有知识库实例,关闭数据库连接"""
        for kb_helper in (*self.kb_insts.values(), *self._pending_close):
            try:
                await kb_helper.terminate()
            except Exception:
                logger.exception(
                    "Failed to close KB %s at shutdown", kb_helper.kb.kb_id
                )

        self.kb_insts.clear()
        self._pending_close.clear()

        # 关闭元数据数据库
        if hasattr(self, "kb_db") and self.kb_db:
            try:
                await self.kb_db.close()
            except Exception as e:
                logger.error(f"关闭知识库元数据数据库失败: {e}")

    async def upload_from_url(
        self,
        kb_id: str,
        url: str,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
    ) -> KBDocument:
        """从 URL 上传文档到指定的知识库

        Args:
            kb_id: 知识库 ID
            url: 要提取内容的网页 URL
            chunk_size: 文本块大小
            chunk_overlap: 文本块重叠大小
            batch_size: 批处理大小
            tasks_limit: 并发任务限制
            max_retries: 最大重试次数
            progress_callback: 进度回调函数

        Returns:
            KBDocument: 上传的文档对象

        Raises:
            ValueError: 如果知识库不存在或 URL 为空
            IOError: 如果网络请求失败
        """
        kb_helper = await self.get_kb(kb_id)
        if not kb_helper:
            raise ValueError(f"Knowledge base with id {kb_id} not found.")

        return await kb_helper.upload_from_url(
            url=url,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            batch_size=batch_size,
            tasks_limit=tasks_limit,
            max_retries=max_retries,
            progress_callback=progress_callback,
        )
