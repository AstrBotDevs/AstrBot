import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from pathlib import Path
from types import EllipsisType

from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError  # type: ignore
from sqlalchemy.ext.asyncio import AsyncSession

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
    _restore_generation: int = 0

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

    def _new_helper(self, kb: KnowledgeBase) -> KBHelper:
        return KBHelper(
            kb_db=self.kb_db,
            kb=kb,
            provider_manager=self.provider_manager,
            kb_root_dir=FILES_PATH,
            chunker=CHUNKER,
        )

    async def load_kbs(self) -> None:
        """加载所有知识库实例"""
        kb_records = await self.kb_db.list_kbs()
        for record in kb_records:
            kb_helper = self._new_helper(record)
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

                kb_helper = self._new_helper(kb)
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
        helper = self.kb_insts.get(kb_id)
        if helper is not None and getattr(helper, "unconfirmed_name", None) is not None:
            try:
                await helper.refresh_kb()
            except Exception as exc:
                raise ValueError(
                    "Knowledge base commit status unknown. Please retry."
                ) from exc
            if (
                helper.unconfirmed_name is not None
                or self.kb_insts.get(kb_id) is not helper
            ):
                raise ValueError("Knowledge base changed. Please retry.")
        return helper

    async def get_kb_by_name(self, kb_name: str) -> KBHelper | None:
        """通过名称获取知识库实例

        Args:
            kb_name: 知识库名称或 UUID

        Returns:
            KBHelper | None: 知识库实例，未找到返回 None
        """
        # A lost acknowledgement may have changed the name as well as the weight.
        # Finish iterating the registry before awaiting any verification reads.
        pending = []
        for kb_id, helper in self.kb_insts.items():
            pending_name = getattr(helper, "unconfirmed_name", None)
            if pending_name is not None:
                if kb_name in (helper.kb.kb_name, pending_name):
                    pending.append(kb_id)
            elif helper.kb.kb_name == kb_name:
                return helper
        for kb_id in pending:
            helper = await self.get_kb(kb_id)
            if helper is not None and helper.kb.kb_name == kb_name:
                return helper

        # Keep the existing UUID fallback after the name lookup.
        return await self.get_kb(kb_name)

    @asynccontextmanager
    async def prepare_storage_removal(
        self, kb_id: str | None = None
    ) -> AsyncIterator[set[str]]:
        """Close stores before removing a KB or replacing all KB data.

        Args:
            kb_id: The KB to delete, or None for a replace restore.

        Yields:
            IDs to verify on abort. The importer adds the affected IDs when
            it reaches the metadata clear, while the registry is still locked.

        Raises:
            ValueError: If a store is busy or a restore overtook a deletion.
        """
        generation = self._restore_generation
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
            if kb_id is not None and generation != self._restore_generation:
                raise ValueError("Knowledge base changed. Please retry.")

            # Do not wait for an uploader that may need the metadata lock.
            blocked = []
            verify_on_abort = set()
            for key in ids:
                if helper := self.kb_insts.get(key):
                    # Only removal can retry a store left unavailable by a
                    # previous failure. A live user must still prevent removal.
                    if (
                        helper.storage_blocked
                        and helper.init_error
                        and not helper.active_operations
                    ):
                        verify_on_abort.add(key)
                    else:
                        helper.block_storage()
                    locks.push_async_callback(
                        self._resume_storage, key, helper, verify_on_abort
                    )
                    # Reopening after an aborted removal would replace the
                    # lock held by an exporter copying this store's index.
                    if helper.storage_open and helper.vec_db.io_lock.locked():
                        raise ValueError(
                            "Knowledge base storage is busy. Please retry."
                        )
                    blocked.append(helper)

            # Retry failed closes before changing either database.
            for old in tuple(self._pending_close):
                if kb_id is None or old.kb.kb_id == kb_id:
                    await old.terminate()
                    self._pending_close.discard(old)
            for helper in blocked:
                await helper.terminate()
            try:
                yield verify_on_abort
            finally:
                # A replacement can reuse both the KB ID and the SQLite row ID.
                if kb_id is None:
                    self._restore_generation += 1

    def _owns_storage(
        self, kb_id: str, helper: KBHelper, row: KnowledgeBase | None
    ) -> bool:
        """Check the registered owner and its files under the KB metadata lock."""
        if self.kb_insts.get(kb_id) is not helper:
            return False
        if row is None or row.kb_id != kb_id or row.id != helper.kb.id:
            self.kb_insts.pop(kb_id)
            return False
        if not helper.kb_dir.is_dir() or (
            row.chunk_count
            and not all(
                (helper.kb_dir / name).is_file() for name in ("doc.db", "index.faiss")
            )
        ):
            helper.init_error = "Incomplete knowledge base storage. Retry removal."
            return False
        return True

    async def _resume_storage(
        self, kb_id: str, helper: KBHelper, verify_on_abort: set[str]
    ) -> None:
        """Recover one surviving helper. The exit stack unwinds the rest independently."""
        if self.kb_insts.get(kb_id) is not helper:
            return
        if helper.storage_open:
            helper.storage_blocked = helper.binding_unverified
            return

        # Before a KB write, the locked registry still owns the original row.
        row = helper.kb
        if kb_id in verify_on_abort:
            try:
                row = await self.kb_db.get_kb_by_id(kb_id)
            except (Exception, asyncio.CancelledError):
                helper.init_error = "Cannot verify knowledge base metadata."
                raise
        if not self._owns_storage(kb_id, helper, row) or helper.binding_unverified:
            return
        try:
            if not helper.init_error:
                await helper.reopen_storage()
        finally:
            if self.kb_insts.get(kb_id) is helper:
                helper.storage_blocked = False
            else:
                await self._close_helper(helper)

    async def delete_kb(self, kb_id: str) -> bool:
        """Remove a KB while keeping a failed directory removal retryable.

        Args:
            kb_id: Stable ID of the knowledge base.

        Returns:
            Whether a registered knowledge base was removed.
        """
        # A restore can register an absent ID before its generation changes.
        if kb_id not in self.kb_insts:
            return False
        async with self.prepare_storage_removal(kb_id) as verify_on_abort:
            helper = self.kb_insts.get(kb_id)
            if helper is None:
                return False
            async with self.kb_db.get_db() as session:
                # Check DELETE constraints before touching files. Rollback must
                # not expire the live helper's ORM object.
                verify_on_abort.add(kb_id)
                deleted = await session.execute(
                    delete(KnowledgeBase).where(KnowledgeBase.kb_id == kb_id)
                )
                if not deleted.rowcount:
                    raise ValueError("Knowledge base deletion was not applied.")
                await helper.delete_vec_db()
                _, cancelled = await self._commit_kb_change(session, helper.kb)
                self.kb_insts.pop(kb_id)
                if cancelled is not None:
                    raise cancelled
            return True

    async def list_kbs(self) -> list[KnowledgeBase]:
        """列出所有知识库实例"""
        return [
            helper.kb
            for key in tuple(self.kb_insts)
            if (helper := await self.get_kb(key)) is not None
        ]

    async def update_unloaded_weight(
        self, kb_id: str, dense_weight: float | None
    ) -> KnowledgeBase | None:
        """Repair the override of a persisted KB outside the startup page.

        Args:
            kb_id: Stable ID of the unloaded knowledge base.
            dense_weight: Numeric override or None to restore inheritance.

        Returns:
            Committed metadata, or None if the row does not exist.

        Raises:
            ValueError: If the weight is invalid or the KB changed while waiting.
        """
        weight = validate_dense_weight(dense_weight)
        generation = self._restore_generation
        # Replace locks the registry before locking loaded KBs. An unloaded
        # row has no helper in that set, so it needs the registry lock too.
        async with self._creation_lock, self.kb_db.metadata_locks.acquire_lock(kb_id):
            if generation != self._restore_generation or kb_id in self.kb_insts:
                raise ValueError("Knowledge base changed. Please retry.")
            kb = await self.kb_db.get_kb_by_id(kb_id)
            if kb is None or kb.dense_weight == weight:
                return kb

            async with self.kb_db.get_db() as session:
                # Keep all other fields, including the ORM's on-update timestamp.
                result = await session.execute(
                    text(
                        "UPDATE knowledge_bases SET dense_weight = :weight "
                        "WHERE kb_id = :kb_id AND id = :id"
                    ),
                    {"weight": weight, "kb_id": kb_id, "id": kb.id},
                )
                if result.rowcount != 1 or kb_id in self.kb_insts:
                    raise ValueError("Knowledge base changed. Please retry.")
                kb.dense_weight = weight
                kb, cancelled = await self._commit_kb_change(
                    session, kb, {"dense_weight": weight}
                )
                if cancelled is not None:
                    raise cancelled
                return kb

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

        Args:
            kb_id: Stable ID of the knowledge base.
            kb_name: New display name.
            description: New description.
            emoji: New icon.
            embedding_provider_id: Embedding provider ID, or None to keep it.
            rerank_provider_id: Reranker ID. Pass None to clear it.
            chunk_size: Target chunk length.
            chunk_overlap: Overlap between adjacent chunks.
            top_k_dense: Dense retrieval limit.
            top_k_sparse: Sparse retrieval limit.
            top_m_final: Final result limit.
            dense_weight: Dense weight in [0, 1]. None restores inheritance.
                Omit to preserve the current override.

        Returns:
            The active helper, including the original helper on provider
            initialization failure, or None if no helper is registered.

        Raises:
            ValueError: If the weight is invalid or a store cannot be switched.
            asyncio.CancelledError: If cancelled, after resolving any pending commit.
        """
        fields = {
            "kb_name": kb_name,
            "description": description,
            "emoji": emoji,
            "embedding_provider_id": embedding_provider_id,
            "chunk_size": chunk_size,
            "chunk_overlap": chunk_overlap,
            "top_k_dense": top_k_dense,
            "top_k_sparse": top_k_sparse,
            "top_m_final": top_m_final,
        }
        updates: dict[str, str | int | float | None] = {
            key: value for key, value in fields.items() if value is not None
        }
        if rerank_provider_id is not ...:
            updates["rerank_provider_id"] = rerank_provider_id
        if dense_weight is not ...:
            updates["dense_weight"] = validate_dense_weight(dense_weight)

        if kb_id not in self.kb_insts:
            return None
        generation = self._restore_generation
        async with self.kb_db.metadata_locks.acquire_lock(kb_id):
            if generation != self._restore_generation:
                raise ValueError("Knowledge base changed. Please retry.")
            current = self.kb_insts.get(kb_id)
            if current is None:
                return None
            kb = await self.kb_db.get_kb_by_id(kb_id)
            weight_only = updates.keys() == {"dense_weight"}
            # A resave can retry an interrupted ownership check using this
            # locked read. A weight-only update must not reopen storage.
            if current.storage_blocked and current.init_error and not weight_only:
                if current.active_operations or not self._owns_storage(
                    kb_id, current, kb
                ):
                    if (
                        current.binding_unverified
                        and self.kb_insts.get(kb_id) is not current
                    ):
                        await self._close_helper(current)
                    raise ValueError("Knowledge base storage is unavailable.")
                if not current.binding_unverified:
                    current.storage_blocked = False
            if (
                kb is None
                or kb.id != current.kb.id
                or self.kb_insts.get(kb_id) is not current
            ):
                return None

            # This locked read resolved the previous save. Keep that snapshot
            # separate in case the next rename also loses its acknowledgement.
            if current.unconfirmed_name is not None:
                current.kb = kb.model_copy(deep=True)
                current.unconfirmed_name = None

            # A resave may need to recover a provider without writing any fields.
            changes = {
                key: value
                for key, value in updates.items()
                if getattr(kb, key) != value
            }
            for key, value in changes.items():
                setattr(kb, key, value)

            replacement = None
            refresh = nullcontext()
            # After an ambiguous switch, even an unchanged resave must bind
            # the providers from the fresh row, never from the blocked helper.
            recovering = current.binding_unverified and not weight_only
            if (
                recovering
                or "embedding_provider_id" in changes
                or "rerank_provider_id" in changes
            ):
                # A failed flush expires ORM attributes. Cleanup still needs the KB ID.
                replacement = self._new_helper(kb.model_copy(deep=True))
                if not recovering:
                    current.block_storage()
            elif not weight_only:
                refresh = current.prepare_embedding_refresh()

            cancelled = None
            published = False
            try:
                if replacement is not None:
                    try:
                        await replacement.initialize()
                    except Exception:
                        logger.exception(
                            "Failed to initialize providers for KB %s", kb_id
                        )
                        if recovering:
                            raise ValueError(
                                "Could not restore the knowledge base binding. Please retry."
                            ) from None
                        return current

                async with self.kb_db.get_db() as session, refresh:
                    if changes:
                        session.add(kb)
                        await session.flush()
                        await session.refresh(kb)
                        session.expunge(kb)

                        kb, cancelled = await self._commit_kb_change(
                            session, kb, changes, current
                        )

                    if self.kb_insts.get(kb_id) is not current:
                        raise ValueError("Knowledge base changed. Please retry.")
                    active = replacement or current
                    active.kb = kb
                    active.unconfirmed_name = None
                    if replacement is not None:
                        self.kb_insts[kb_id] = replacement
                    published = True
                return active
            finally:
                if replacement is not None:
                    if not published and self.kb_insts.get(kb_id) is current:
                        current.storage_blocked = current.binding_unverified
                    await self._close_helper(current if published else replacement)
                if cancelled is not None:
                    raise cancelled

    async def _commit_kb_change(
        self,
        session: AsyncSession,
        kb: KnowledgeBase,
        changes: dict[str, str | int | float | None] | None = None,
        owner: KBHelper | None = None,
    ) -> tuple[KnowledgeBase, asyncio.CancelledError | None]:
        """Finish a settings update or deletion before propagating cancellation."""
        cancelled = None

        def unconfirmed() -> ValueError:
            message = (
                "Knowledge base deletion status unknown. Check before retrying."
                if changes is None
                else "Knowledge base commit status unknown. Retry saving settings."
            )
            if owner is not None:
                owner.unconfirmed_name = kb.kb_name
                if owner.storage_blocked and not owner.active_operations:
                    owner.binding_unverified = True
                    owner.init_error = message
            logger.error("Cannot confirm commit for KB %s", kb.kb_id)
            return ValueError(message)

        async def commit() -> KnowledgeBase:
            nonlocal cancelled
            # Retain the existing connection before COMMIT. A failed session
            # may no longer allow looking it up, even while it holds a write lock.
            connection = await session.connection()
            try:
                await session.commit()
            except (Exception, asyncio.CancelledError) as exc:
                if isinstance(exc, asyncio.CancelledError):
                    cancelled = exc
                # A rejected COMMIT can leave SQLite's transaction open. Discard
                # the connection before another session can reuse it.
                for invalidate in (session.invalidate, connection.invalidate):
                    try:
                        await invalidate()
                    except (Exception, asyncio.CancelledError) as error:
                        if isinstance(error, asyncio.CancelledError):
                            cancelled = error
                        logger.warning(
                            "Invalidation failed for KB %s: %s",
                            kb.kb_id,
                            type(error).__name__,
                        )
                        if not connection.closed and not connection.invalidated:
                            continue
                    break
                else:
                    # Detach before closing so even a rejected SQLite transaction
                    # cannot return to the pool if both invalidations failed.
                    try:
                        await connection.run_sync(lambda conn: conn.detach())
                        await connection.close()
                    except (Exception, asyncio.CancelledError) as error:
                        if isinstance(error, asyncio.CancelledError):
                            cancelled = error
                        raise unconfirmed() from error

                # Each read uses a new session. Retry verification once, never
                # replay the write or infer a rollback from a failed SELECT.
                for _ in range(2):
                    try:
                        stored = await self.kb_db.get_kb_by_id(kb.kb_id)
                    except (Exception, asyncio.CancelledError) as read_error:
                        if isinstance(read_error, asyncio.CancelledError):
                            cancelled = read_error
                        continue
                    if changes is None or (
                        stored is not None
                        and stored.kb_id == kb.kb_id
                        and stored.id == kb.id
                    ):
                        break
                else:
                    raise unconfirmed() from exc
                if changes is None:
                    if stored is not None:
                        raise
                elif any(
                    getattr(stored, key) != value for key, value in changes.items()
                ):
                    raise
                logger.warning(
                    "Confirmed %s commit for KB %s after %s",
                    "deletion" if changes is None else "settings",
                    kb.kb_id,
                    type(exc).__name__,
                )
                return stored if stored is not None else kb
            return kb

        # The caller still owns the metadata lock and any candidate store.
        task = asyncio.create_task(commit())
        while True:
            try:
                result = await asyncio.shield(task)
                return result, cancelled
            except asyncio.CancelledError as exc:
                if task.cancelled():
                    raise
                cancelled = exc
            except Exception:
                if cancelled is not None:
                    raise cancelled
                raise

    async def _close_helper(self, helper: KBHelper) -> bool:
        """Retry incomplete cleanup at shutdown without masking the update result."""
        # Even an unpublished candidate may stay reachable after a failed close.
        helper.storage_blocked = True
        try:
            await helper.terminate()
        except asyncio.CancelledError:
            self._pending_close.add(helper)
            raise
        except Exception:
            self._pending_close.add(helper)
            logger.warning("Failed to close KB %s", helper.kb.kb_id, exc_info=True)
            return False
        return True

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
        unavailable_kbs = []
        for kb_name in kb_names:
            if kb_helper := await self.get_kb_by_name(kb_name):
                if kb_helper.init_error:
                    unavailable_kbs.append((kb_name, kb_helper.init_error))
                    logger.warning(f"知识库 {kb_name} 不可用: {kb_helper.init_error}")
                    continue
                kb_ids.append(kb_helper.kb.kb_id)
                kb_id_helper_map[kb_helper.kb.kb_id] = kb_helper

        # all requested KBs are unavailable
        if not kb_ids and unavailable_kbs:
            errors = "; ".join(f"{n}: {e}" for n, e in unavailable_kbs)
            raise ValueError(f"所有请求的知识库均不可用: {errors}")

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
            if await self._close_helper(kb_helper):
                self._pending_close.discard(kb_helper)
        self.kb_insts.clear()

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
