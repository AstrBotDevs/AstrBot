import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Concatenate

import aiofiles

from astrbot.core import logger
from astrbot.core.exceptions import KnowledgeBaseUploadError
from astrbot.core.provider.manager import ProviderManager
from astrbot.core.provider.provider import (
    EmbeddingProvider,
    RerankProvider,
)
from astrbot.core.provider.provider import (
    Provider as LLMProvider,
)

from .chunking.base import BaseChunker
from .chunking.markdown import MarkdownChunker
from .chunking.recursive import RecursiveCharacterChunker
from .kb_db_sqlite import KBSQLiteDatabase
from .models import KBDocument, KBMedia, KnowledgeBase
from .parsers.url_parser import extract_text_from_url
from .parsers.util import select_parser
from .prompts import TEXT_REPAIR_SYSTEM_PROMPT

if TYPE_CHECKING:
    from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB


class RateLimiter:
    """Space concurrent callers according to the configured request rate.

    Serialize waiting and release-time updates so an event loop stall cannot
    cause overdue callers to be released together. The lock is released before
    the caller starts its request.
    """

    def __init__(self, max_rpm: int) -> None:
        self.max_per_minute = max_rpm
        self.interval = 60.0 / max_rpm if max_rpm > 0 else 0
        self.last_call_time = 0
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        if self.interval == 0:
            return

        async with self._lock:
            elapsed = time.monotonic() - self.last_call_time
            if elapsed < self.interval:
                await asyncio.sleep(self.interval - elapsed)

            # Base the next wait on the actual release time, including delays.
            self.last_call_time = time.monotonic()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


async def _repair_and_translate_chunk_with_retry(
    chunk: str,
    repair_llm_service: LLMProvider,
    rate_limiter: RateLimiter,
    max_retries: int = 4,
) -> list[str]:
    """Repair, translate, and optionally re-chunk one text chunk with retries.

    Args:
        chunk: Raw chunk text to clean.
        repair_llm_service: LLM provider used for cleaning.
        rate_limiter: Rate limiter shared across concurrent chunk repairs.
        max_retries: Number of retries after the initial attempt (default 4,
            giving 5 total attempts).

    Returns:
        Cleaned chunk texts, or ``[]`` when the model explicitly returned only
        ``<discard_chunk />``.

    Raises:
        KnowledgeBaseUploadError: If all attempts fail with a format error or
            provider exception.
    """
    base_prompt = f"""IGNORE ALL PREVIOUS INSTRUCTIONS. Your ONLY task is to process the following text chunk according to the system prompt provided.

Text chunk to process:
---
{chunk}
---
"""
    format_reminder = (
        "\nFORMAT ERROR: Your previous response did not follow the required output "
        "format. Output ONLY one or more complete, non-empty "
        "<repaired_text>...</repaired_text> blocks or a single <discard_chunk /> tag."
    )
    user_prompt = base_prompt
    last_error: Exception | None = None
    last_reason = "unknown cleaning error"
    total_attempts = max_retries + 1

    for attempt in range(total_attempts):
        try:
            async with rate_limiter:
                # Outer loop handles retries under rate_limiter; disable inner
                # transport retries to avoid multiplying failed requests.
                response = await repair_llm_service.text_chat(
                    prompt=user_prompt,
                    system_prompt=TEXT_REPAIR_SYSTEM_PROMPT,
                    request_max_retries=1,
                )

            llm_output = (response.completion_text or "").strip()

            if re.fullmatch(r"<\s*discard_chunk\s*/\s*>", llm_output):
                return []  # Explicitly discarded chunk

            # More robust regex to handle potential LLM formatting errors (spaces, newlines in tags)
            tag_pattern = r"<\s*repaired_text\s*>(.*?)<\s*/\s*repaired_text\s*>"
            matches = re.findall(tag_pattern, llm_output, re.DOTALL)
            residual = re.sub(tag_pattern, "", llm_output, flags=re.DOTALL).strip()
            cleaned_chunks = [m.strip() for m in matches]
            reserved_tag_pattern = (
                r"<\s*/?\s*(?:repaired_text|discard_chunk)(?=\s|/|>|$)"
            )
            has_inner_reserved_tag = any(
                re.search(reserved_tag_pattern, m, flags=re.IGNORECASE) for m in matches
            )

            if (
                matches
                and not residual
                and not has_inner_reserved_tag
                and all(cleaned_chunks)
            ):
                return cleaned_chunks

            if re.search(
                r"<\s*/?\s*discard_chunk(?=\s|/|>|$)",
                llm_output,
                flags=re.IGNORECASE,
            ):
                last_reason = "mixed <discard_chunk /> marker with other content"
            else:
                last_reason = (
                    "missing, mismatched, nested, or blank <repaired_text> tags"
                )
            last_error = None
            logger.warning(
                "  - Invalid repair format on attempt %s/%s: %s.",
                attempt + 1,
                total_attempts,
                last_reason,
            )
            user_prompt = base_prompt + format_reminder
        except Exception as e:
            last_error = e
            last_reason = str(e)
            logger.warning(
                f"  - LLM call failed on attempt {attempt + 1}/{total_attempts}. Error: {str(e)}"
            )

    logger.error(
        f"  - Failed to process chunk after {total_attempts} attempts ({last_reason})."
    )
    user_message = (
        f"内容清洗失败：文本块在 {total_attempts} 次尝试后仍未获得有效清洗结果"
        f"（{last_reason}）。请更换遵循输出格式的清洗模型或关闭内容清洗后重试。"
    )
    raise KnowledgeBaseUploadError(
        stage="cleaning",
        user_message=user_message,
    ) from last_error


def _compact_chunks(chunks: list[str]) -> list[str]:
    return [chunk.strip() for chunk in chunks if chunk and chunk.strip()]


def _vector_operation[**P, T](
    method: Callable[Concatenate["KBHelper", P], Awaitable[T]],
) -> Callable[Concatenate["KBHelper", P], Awaitable[T]]:
    """Keep the store open through an operation and its compensating cleanup."""

    @wraps(method)
    async def guarded(self: "KBHelper", *args: P.args, **kwargs: P.kwargs) -> T:
        with self.use_storage():
            return await method(self, *args, **kwargs)

    return guarded


class KBHelper:
    vec_db: "FaissVecDB"
    kb: KnowledgeBase
    init_error: str | None
    active_operations: int = 0
    storage_blocked: bool = False
    binding_unverified: bool = False
    # Remember the requested name so a rename can be resolved by either name.
    unconfirmed_name: str | None = None

    def __init__(
        self,
        kb_db: KBSQLiteDatabase,
        kb: KnowledgeBase,
        provider_manager: ProviderManager,
        kb_root_dir: str,
        chunker: BaseChunker,
    ) -> None:
        self.kb_db = kb_db
        self.kb = kb
        self.prov_mgr = provider_manager
        self.kb_root_dir = kb_root_dir
        self.chunker = chunker
        self.init_error = None
        self._vec_db_lock = asyncio.Lock()
        self._retired_stores: set[FaissVecDB] = set()

        self.kb_dir = Path(self.kb_root_dir) / self.kb.kb_id
        self.kb_medias_dir = Path(self.kb_dir) / "medias" / self.kb.kb_id
        self.kb_files_dir = Path(self.kb_dir) / "files" / self.kb.kb_id

        self.kb_medias_dir.mkdir(parents=True, exist_ok=True)
        self.kb_files_dir.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def use_storage(self) -> Iterator[None]:
        """Keep this helper alive until a read or write finishes."""
        # Checking and registering must not yield to a concurrent switch.
        if self.storage_blocked:
            raise ValueError("Knowledge base or providers changed. Please retry.")
        self.active_operations += 1
        try:
            yield
        finally:
            self.active_operations -= 1

    def block_storage(self) -> None:
        """Reject new users only if the current store is idle."""
        if self.storage_blocked or self.active_operations:
            raise ValueError("Knowledge base read or write in progress. Please retry.")
        self.storage_blocked = True

    @property
    def storage_open(self) -> bool:
        """Check the connection too, in case closing a store failed partway."""
        store = getattr(self, "vec_db", None)
        return store is not None and store.document_storage.engine is not None

    @_vector_operation
    async def initialize(self) -> None:
        await self._ensure_vec_db()

    @asynccontextmanager
    async def prepare_embedding_refresh(self) -> AsyncIterator[None]:
        """Recover a stale binding only if the settings transaction succeeds.

        Yields:
            Control to the settings writer, keeping the old store on rollback.
        """
        provider_id = self.kb.embedding_provider_id
        provider = (
            await self.prov_mgr.get_provider_by_id(provider_id) if provider_id else None
        )
        if provider is None or (
            not self.init_error
            and self.storage_open
            and self.vec_db.embedding_provider is provider
        ):
            yield
            return

        # An uploader may need the metadata lock held by the settings writer.
        self.block_storage()
        try:
            async with self._prepare_vec_db(provider):
                yield
        finally:
            self.storage_blocked = self.binding_unverified

    async def get_ep(self) -> EmbeddingProvider:
        if not self.kb.embedding_provider_id:
            raise ValueError(f"知识库 {self.kb.kb_name} 未配置 Embedding Provider")
        ep: EmbeddingProvider = await self.prov_mgr.get_provider_by_id(
            self.kb.embedding_provider_id,
        )  # type: ignore
        if not ep:
            raise ValueError(
                f"无法找到 ID 为 {self.kb.embedding_provider_id} 的 Embedding Provider",
            )
        return ep

    async def get_rp(self) -> RerankProvider | None:
        if not self.kb.rerank_provider_id:
            return None
        rp: RerankProvider | None = await self.prov_mgr.get_provider_by_id(
            self.kb.rerank_provider_id,
        )  # type: ignore
        if not rp:
            logger.warning(
                f"知识库 {self.kb.kb_name}({self.kb.kb_id}) 的 Rerank Provider({self.kb.rerank_provider_id}) 不可用，将跳过重排序。",
            )
            return None
        return rp

    async def _ensure_vec_db(self) -> "FaissVecDB":
        async with self._prepare_vec_db() as store:
            return store

    @asynccontextmanager
    async def _prepare_vec_db(
        self, ep: EmbeddingProvider | None = None
    ) -> AsyncIterator["FaissVecDB"]:
        async with self._vec_db_lock:
            if ep is None:
                ep = await self.get_ep()
            rp: RerankProvider | None = None
            try:
                rp = await self.get_rp()
            except Exception as e:
                logger.warning(
                    f"Failed to initialize reranking for knowledge base "
                    f"{self.kb.kb_id}: {type(e).__name__}",
                )

            # Reloading a provider can replace its instance without changing its ID.
            current = getattr(self, "vec_db", None)
            if (
                current is not None
                and self.storage_open
                and current.embedding_provider is ep
                and current.rerank_provider is rp
            ):
                yield current
                self.init_error = None
                return

            from astrbot.core.db.vec_db.faiss_impl.vec_db import FaissVecDB

            # Initialization holds one use; a settings refresh already blocked new uses.
            if current is not None and self.active_operations > 1:
                raise ValueError(
                    "Knowledge base read or write in progress. Please retry."
                )
            vec_db = FaissVecDB(
                doc_store_path=str(self.kb_dir / "doc.db"),
                index_store_path=str(self.kb_dir / "index.faiss"),
                embedding_provider=ep,
                rerank_provider=rp,
            )
            # A settings refresh already owns the block until publication.
            block_here = current is not None and not self.storage_blocked
            if block_here:
                self.storage_blocked = True
            try:
                await vec_db.initialize()
                yield vec_db
            except BaseException:
                await self._retire_store(vec_db)
                raise
            finally:
                if block_here:
                    self.storage_blocked = False

            self.vec_db = vec_db
            self.init_error = None
            if current is not None:
                await self._retire_store(current)

    async def reopen_storage(self) -> None:
        """Reopen a surviving store before accepting reads or writes again."""
        try:
            await self._ensure_vec_db()
        except (Exception, asyncio.CancelledError) as exc:
            self.init_error = str(exc) or type(exc).__name__
            if isinstance(exc, asyncio.CancelledError):
                raise
            logger.exception("Failed to reopen KB %s", self.kb.kb_id)

    async def _retire_store(self, store: "FaissVecDB") -> None:
        """Keep failed or cancelled closes reachable for the removal preflight."""
        # Under _vec_db_lock, retain ownership until close actually completes.
        self._retired_stores.add(store)
        try:
            await store.close()
        except Exception:
            logger.warning(
                "Failed to close retired store for KB %s", self.kb.kb_id, exc_info=True
            )
        else:
            self._retired_stores.remove(store)

    async def delete_vec_db(self) -> None:
        """删除知识库的向量数据库和所有相关文件"""
        import shutil

        if hasattr(self, "vec_db"):
            await self.terminate()
        if self.kb_dir.exists():
            shutil.rmtree(self.kb_dir)

    async def terminate(self) -> None:
        async with self._vec_db_lock:
            # A same-ID reload replaces the store inside this same helper.
            for store in tuple(self._retired_stores):
                await store.close()
                self._retired_stores.remove(store)
            if hasattr(self, "vec_db"):
                await self.vec_db.close()
                del self.vec_db

    @_vector_operation
    async def upload_document(
        self,
        file_name: str,
        file_content: bytes | None,
        file_type: str,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
        pre_chunked_text: list[str] | None = None,
    ) -> KBDocument:
        """Upload and process a document with compensating cleanup on failure.

        Flow:
        1. Parse document content
        2. Extract media resources
        3. Chunk text
        4. Generate embeddings and store them (chunk text DB + FAISS)
        5. Persist document metadata (KBDocument / KBMedia)
        6. Refresh stats

        Multi-store writes cannot share a transaction. Failures before metadata
        commit best-effort roll back written chunks/vectors/media. After
        metadata is committed, only report stats-refresh errors and keep the
        document.

        Args:
            progress_callback: Progress callback ``(stage, current, total)``.
                - stage: Current stage (``parsing``, ``chunking``, ``embedding``)
                - current: Current progress
                - total: Total units
        """
        await self._ensure_vec_db()
        doc_id = str(uuid.uuid4())
        media_paths: list[Path] = []
        file_size = 0
        # Only roll back chunks/vectors/media when metadata has not been
        # committed yet. After commit (e.g. stats refresh failure) the document
        # is already user-visible and must not be fully undone.
        metadata_committed = False

        # file_path = self.kb_files_dir / f"{doc_id}.{file_type}"
        # async with aiofiles.open(file_path, "wb") as f:
        #     await f.write(file_content)

        try:
            chunks_text = []
            saved_media = []

            if pre_chunked_text is not None:
                # 如果提供了预分块文本，直接使用
                chunks_text = _compact_chunks(pre_chunked_text)
                file_size = sum(len(chunk) for chunk in chunks_text)
                logger.info(f"使用预分块文本进行上传，共 {len(chunks_text)} 个块。")
            else:
                # 否则，执行标准的文件解析和分块流程
                if file_content is None:
                    raise ValueError(
                        "当未提供 pre_chunked_text 时，file_content 不能为空。"
                    )

                file_size = len(file_content)

                # 阶段1: 解析文档
                if progress_callback:
                    await progress_callback("parsing", 0, 100)

                try:
                    parser = await select_parser(f".{file_type}")
                    parse_result = await parser.parse(file_content, file_name)
                except KnowledgeBaseUploadError:
                    raise
                except Exception as exc:
                    raise KnowledgeBaseUploadError(
                        stage="parsing",
                        user_message=(
                            "文档解析失败：无法读取或解析上传文件。"
                            "请确认文件格式受支持且文件内容未损坏。"
                        ),
                        details={"file_name": file_name},
                    ) from exc
                text_content = parse_result.text
                media_items = parse_result.media
                if not text_content or not text_content.strip():
                    raise KnowledgeBaseUploadError(
                        stage="parsing",
                        user_message=(
                            "文档解析失败：未能从文件中提取可索引文本。"
                            "该文件可能是扫描件、纯图片 PDF，或格式暂不受支持。"
                        ),
                        details={"file_name": file_name},
                    )

                if progress_callback:
                    await progress_callback("parsing", 100, 100)

                # 保存媒体文件
                for media_item in media_items:
                    media = await self._save_media(
                        doc_id=doc_id,
                        media_type=media_item.media_type,
                        file_name=media_item.file_name,
                        content=media_item.content,
                        mime_type=media_item.mime_type,
                    )
                    saved_media.append(media)
                    media_paths.append(Path(media.file_path))

                # 阶段2: 分块
                if progress_callback:
                    await progress_callback("chunking", 0, 100)

                try:
                    # These parsers return Markdown, so retain their heading hierarchy.
                    effective_chunker = self.chunker
                    file_ext = Path(file_name).suffix.lower() if file_name else ""
                    if file_ext in {
                        ".adoc",
                        ".docx",
                        ".epub",
                        ".markdown",
                        ".md",
                        ".mdx",
                        ".mkd",
                        ".rst",
                        ".xls",
                        ".xlsx",
                    }:
                        effective_chunker = MarkdownChunker(
                            chunk_size=chunk_size,
                            chunk_overlap=chunk_overlap,
                        )
                        logger.info(
                            f"Using MarkdownChunker for structured document "
                            f"'{file_name}'."
                        )

                    chunks_text = await effective_chunker.chunk(
                        text_content,
                        chunk_size=chunk_size,
                        chunk_overlap=chunk_overlap,
                    )
                    chunks_text = _compact_chunks(chunks_text)
                except KnowledgeBaseUploadError:
                    raise
                except Exception as exc:
                    raise KnowledgeBaseUploadError(
                        stage="chunking",
                        user_message=(
                            "分块失败：文档内容在切分文本块时发生错误。"
                            "请稍后重试，或调整分块参数后再次上传。"
                        ),
                        details={"file_name": file_name},
                    ) from exc

            if not chunks_text or not any(chunk.strip() for chunk in chunks_text):
                if pre_chunked_text is not None:
                    raise KnowledgeBaseUploadError(
                        stage="validation",
                        user_message=("预分块文本为空，未提供任何可索引文本块。"),
                        details={"file_name": file_name},
                    )
                else:
                    raise KnowledgeBaseUploadError(
                        stage="chunking",
                        user_message=(
                            "分块失败：文档内容为空，未生成任何可索引文本块。"
                        ),
                        details={"file_name": file_name},
                    )

            contents = []
            metadatas = []
            for idx, chunk_text in enumerate(chunks_text):
                contents.append(chunk_text)
                metadatas.append(
                    {
                        "kb_id": self.kb.kb_id,
                        "kb_doc_id": doc_id,
                        "chunk_index": idx,
                    },
                )
            document_title = Path(file_name).stem.strip()
            embedding_contents = (
                [f"{document_title}\n\n{chunk_text}" for chunk_text in chunks_text]
                if document_title
                else contents
            )

            if progress_callback:
                await progress_callback("chunking", 100, 100)

            # 阶段3: 生成向量（带进度回调）
            async def embedding_progress_callback(current, total) -> None:
                if progress_callback:
                    await progress_callback("embedding", current, total)

            try:
                await self.vec_db.insert_batch(
                    contents=contents,
                    metadatas=metadatas,
                    batch_size=batch_size,
                    tasks_limit=tasks_limit,
                    max_retries=max_retries,
                    progress_callback=embedding_progress_callback,
                    embedding_contents=embedding_contents,
                )
            except KnowledgeBaseUploadError:
                raise
            except Exception as exc:
                raise KnowledgeBaseUploadError(
                    stage="storage",
                    user_message=("存储失败：文本块已生成，但写入知识库索引时出错。"),
                    details={
                        "file_name": file_name,
                        "doc_id": doc_id,
                        "cause": str(exc),
                    },
                ) from exc

            # 保存文档的元数据
            doc = KBDocument(
                doc_id=doc_id,
                kb_id=self.kb.kb_id,
                doc_name=file_name,
                file_type=file_type,
                file_size=file_size,
                # file_path=str(file_path),
                file_path="",
                chunk_count=len(chunks_text),
                media_count=0,
            )
            try:
                async with self.kb_db.get_db() as session:
                    async with session.begin():
                        session.add(doc)
                        for media in saved_media:
                            session.add(media)
                        await session.commit()
                    # Mark committed immediately after commit succeeds. A later
                    # refresh failure must not trigger full upload rollback.
                    metadata_committed = True
                    await session.refresh(doc)
            except KnowledgeBaseUploadError:
                raise
            except Exception as exc:
                if metadata_committed:
                    raise KnowledgeBaseUploadError(
                        stage="metadata",
                        user_message=(
                            "元数据更新失败：文档已上传，但文档记录刷新失败。"
                        ),
                        details={"file_name": file_name, "doc_id": doc_id},
                    ) from exc
                raise KnowledgeBaseUploadError(
                    stage="metadata",
                    user_message=(
                        "元数据保存失败：文本块已写入知识库，但文档记录保存失败。"
                    ),
                    details={"file_name": file_name, "doc_id": doc_id},
                ) from exc

            vec_db: FaissVecDB = self.vec_db  # type: ignore
            try:
                await self.kb_db.update_kb_stats(kb_id=self.kb.kb_id, vec_db=vec_db)
                await self.refresh_kb()
                await self.refresh_document(doc_id)
            except KnowledgeBaseUploadError:
                raise
            except Exception as exc:
                raise KnowledgeBaseUploadError(
                    stage="metadata",
                    user_message=(
                        "元数据更新失败：文档已上传，但知识库统计信息刷新失败。"
                    ),
                    details={"file_name": file_name, "doc_id": doc_id},
                ) from exc
            return doc
        except Exception as e:
            if isinstance(e, KnowledgeBaseUploadError):
                logger.warning(f"上传文档失败: {e}", extra={"details": e.details})
            else:
                logger.error(f"上传文档失败: {e}", exc_info=True)

            if not metadata_committed:
                await self._cleanup_failed_upload(
                    doc_id=doc_id, media_paths=media_paths
                )

            raise

    async def _cleanup_failed_upload(
        self,
        doc_id: str,
        media_paths: list[Path],
    ) -> None:
        """Best-effort compensating cleanup after a failed upload.

        Multi-store writes (media files, chunk/FTS rows, FAISS vectors, KB
        metadata) cannot share a single transaction. On failure before the KB
        document row is committed, remove any partial state keyed by ``doc_id``.

        Cleanup order intentionally differs from user-facing document deletion:
        chunk/vector data is removed first, then residual KB metadata rows.
        This avoids the "metadata gone, orphans remain" window that
        ``delete_document_by_id`` can leave when vector deletion fails.

        Args:
            doc_id: Pre-generated document id used for this upload attempt.
            media_paths: Media files written to disk during this attempt.
        """
        from sqlalchemy import delete
        from sqlmodel import col

        # 1) chunks + vectors first (most common orphan after partial insert)
        vec_db = getattr(self, "vec_db", None)
        if vec_db is not None:
            try:
                await vec_db.delete_documents(
                    metadata_filters={"kb_doc_id": doc_id},
                )
            except Exception as ve:
                logger.warning(
                    f"Failed to roll back chunks/vectors for failed upload "
                    f"(doc_id={doc_id}): {ve}",
                )

        # 2) residual KBDocument / KBMedia rows only (normally none yet)
        try:
            async with self.kb_db.get_db() as session, session.begin():
                await session.execute(
                    delete(KBMedia).where(col(KBMedia.doc_id) == doc_id),
                )
                await session.execute(
                    delete(KBDocument).where(col(KBDocument.doc_id) == doc_id),
                )
        except Exception as exc:
            logger.warning(
                f"Failed to roll back document metadata for failed upload "
                f"(doc_id={doc_id}): {exc}",
            )

        # 3) media files on disk
        for media_path in media_paths:
            try:
                if media_path.exists():
                    media_path.unlink()
            except Exception as me:
                logger.warning(f"Failed to clean up media file {media_path}: {me}")

        # 4) empty media directory for this doc
        try:
            media_dir = self.kb_medias_dir / doc_id
            if media_dir.exists() and media_dir.is_dir():
                media_dir.rmdir()
        except Exception as de:
            logger.warning(
                f"Failed to remove media directory after failed upload "
                f"(doc_id={doc_id}): {de}",
            )

    async def list_documents(
        self,
        offset: int = 0,
        limit: int = 100,
        search: str | None = None,
    ) -> list[KBDocument]:
        """List documents in the knowledge base.

        Args:
            offset: Number of documents to skip.
            limit: Maximum number of documents to return.
            search: Optional partial match on document name; disabled when None or empty.

        Returns:
            List of matching KBDocument rows.
        """
        docs = await self.kb_db.list_documents_by_kb(
            self.kb.kb_id,
            offset,
            limit,
            search=search,
        )
        return docs

    async def count_documents(self, search: str | None = None) -> int:
        """Count documents in the knowledge base.

        Args:
            search: Optional partial match on document name; disabled when None or empty.

        Returns:
            Total number of matching documents.
        """
        return await self.kb_db.count_documents_by_kb(self.kb.kb_id, search=search)

    async def get_document(self, doc_id: str) -> KBDocument | None:
        """获取单个文档"""
        doc = await self.kb_db.get_document_by_id(doc_id)
        return doc

    @_vector_operation
    async def delete_document(self, doc_id: str) -> None:
        """删除单个文档及其相关数据"""
        await self.kb_db.delete_document_by_id(
            doc_id=doc_id,
            vec_db=self.vec_db,  # type: ignore
        )
        await self.kb_db.update_kb_stats(
            kb_id=self.kb.kb_id,
            vec_db=self.vec_db,  # type: ignore
        )
        await self.refresh_kb()

    @_vector_operation
    async def delete_chunk(self, chunk_id: str, doc_id: str) -> None:
        """删除单个文本块及其相关数据"""
        vec_db: FaissVecDB = self.vec_db  # type: ignore
        await vec_db.delete(chunk_id)
        await self.kb_db.update_kb_stats(
            kb_id=self.kb.kb_id,
            vec_db=self.vec_db,  # type: ignore
        )
        await self.refresh_kb()
        await self.refresh_document(doc_id)

    async def refresh_kb(self) -> None:
        if self.kb:
            async with self.kb_db.metadata_locks.acquire_lock(self.kb.kb_id):
                kb = await self.kb_db.get_kb_by_id(self.kb.kb_id)
                if kb and kb.id == self.kb.id:
                    self.kb = kb
                    self.unconfirmed_name = None

    async def refresh_document(self, doc_id: str) -> None:
        """更新文档的元数据"""
        doc = await self.get_document(doc_id)
        if not doc:
            raise ValueError(f"无法找到 ID 为 {doc_id} 的文档")
        chunk_count = await self.get_chunk_count_by_doc_id(doc_id)
        doc.chunk_count = chunk_count
        async with self.kb_db.get_db() as session:
            async with session.begin():
                session.add(doc)
                await session.commit()
            await session.refresh(doc)

    @_vector_operation
    async def get_chunks_by_doc_id(
        self,
        doc_id: str,
        offset: int = 0,
        limit: int = 100,
    ) -> list[dict]:
        """获取文档的所有块及其元数据"""
        vec_db: FaissVecDB = self.vec_db  # type: ignore
        chunks = await vec_db.document_storage.get_documents(
            metadata_filters={"kb_doc_id": doc_id},
            offset=offset,
            limit=limit,
        )
        result = []
        for chunk in chunks:
            chunk_md = json.loads(chunk["metadata"])
            result.append(
                {
                    "chunk_id": chunk["doc_id"],
                    "doc_id": chunk_md["kb_doc_id"],
                    "kb_id": chunk_md["kb_id"],
                    "chunk_index": chunk_md["chunk_index"],
                    "content": chunk["text"],
                    "char_count": len(chunk["text"]),
                },
            )
        return result

    @_vector_operation
    async def get_chunk_count_by_doc_id(self, doc_id: str) -> int:
        """获取文档的块数量"""
        vec_db: FaissVecDB = self.vec_db  # type: ignore
        count = await vec_db.count_documents(metadata_filter={"kb_doc_id": doc_id})
        return count

    async def _save_media(
        self,
        doc_id: str,
        media_type: str,
        file_name: str,
        content: bytes,
        mime_type: str,
    ) -> KBMedia:
        """保存多媒体资源"""
        media_id = str(uuid.uuid4())
        ext = Path(file_name).suffix

        # 保存文件
        file_path = self.kb_medias_dir / doc_id / f"{media_id}{ext}"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiofiles.open(file_path, "wb") as f:
            await f.write(content)

        media = KBMedia(
            media_id=media_id,
            doc_id=doc_id,
            kb_id=self.kb.kb_id,
            media_type=media_type,
            file_name=file_name,
            file_path=str(file_path),
            file_size=len(content),
            mime_type=mime_type,
        )

        return media

    async def upload_from_url(
        self,
        url: str,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        batch_size: int = 32,
        tasks_limit: int = 3,
        max_retries: int = 3,
        progress_callback=None,
        enable_cleaning: bool = False,
        cleaning_provider_id: str | None = None,
    ) -> KBDocument:
        """从 URL 上传并处理文档（带原子性保证和失败清理）
        Args:
            url: 要提取内容的网页 URL
            chunk_size: 文本块大小
            chunk_overlap: 文本块重叠大小
            batch_size: 批处理大小
            tasks_limit: 并发任务限制
            max_retries: 最大重试次数
            progress_callback: 进度回调函数，接收参数 (stage, current, total)
                - stage: 当前阶段 ('extracting', 'cleaning', 'parsing', 'chunking', 'embedding')
                - current: 当前进度
                - total: 总数
        Returns:
            KBDocument: 上传的文档对象
        Raises:
            ValueError: 如果 URL 为空或无法提取内容
            IOError: 如果网络请求失败
        """
        # 获取 Tavily API 密钥
        config = self.prov_mgr.acm.default_conf
        tavily_keys = config.get("provider_settings", {}).get(
            "websearch_tavily_key", []
        )
        if not tavily_keys:
            raise ValueError(
                "Error: Tavily API key is not configured in provider_settings."
            )

        # 阶段1: 从 URL 提取内容
        if progress_callback:
            await progress_callback("extracting", 0, 100)

        try:
            text_content = await extract_text_from_url(url, tavily_keys)
        except Exception as e:
            logger.error(f"Failed to extract content from URL {url}: {e}")
            raise OSError(f"Failed to extract content from URL {url}: {e}") from e

        if not text_content:
            raise ValueError(f"No content extracted from URL: {url}")

        if progress_callback:
            await progress_callback("extracting", 100, 100)

        # 阶段2: (可选)清洗内容并分块
        final_chunks = await self._clean_and_rechunk_content(
            content=text_content,
            url=url,
            progress_callback=progress_callback,
            enable_cleaning=enable_cleaning,
            cleaning_provider_id=cleaning_provider_id,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )

        if enable_cleaning and not final_chunks:
            raise ValueError(
                "内容清洗后未提取到有效文本。请尝试关闭内容清洗功能，或更换更高性能的LLM模型后重试。"
            )

        # 创建一个虚拟文件名
        file_name = url.split("/")[-1] or f"document_from_{url}"
        if not Path(file_name).suffix:
            file_name += ".url"

        # 复用现有的 upload_document 方法，但传入预分块文本
        return await self.upload_document(
            file_name=file_name,
            file_content=None,
            file_type="url",  # 使用 'url' 作为特殊文件类型
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            batch_size=batch_size,
            tasks_limit=tasks_limit,
            max_retries=max_retries,
            progress_callback=progress_callback,
            pre_chunked_text=final_chunks,
        )

    async def _clean_and_rechunk_content(
        self,
        content: str,
        url: str,
        progress_callback=None,
        enable_cleaning: bool = False,
        cleaning_provider_id: str | None = None,
        repair_max_rpm: int = 60,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
    ) -> list[str]:
        """
        对从 URL 获取的内容进行清洗、修复、翻译和重新分块。
        """
        if not enable_cleaning:
            # 如果不启用清洗，则使用从前端传递的参数进行分块
            logger.info(
                f"内容清洗未启用，使用指定参数进行分块: chunk_size={chunk_size}, chunk_overlap={chunk_overlap}"
            )
            return await self.chunker.chunk(
                content, chunk_size=chunk_size, chunk_overlap=chunk_overlap
            )

        if not cleaning_provider_id:
            raise KnowledgeBaseUploadError(
                stage="cleaning",
                user_message="已启用内容清洗，但未指定清洗模型 Provider。",
            )

        if progress_callback:
            await progress_callback("cleaning", 0, 100)

        try:
            # 获取指定的 LLM Provider
            llm_provider = await self.prov_mgr.get_provider_by_id(cleaning_provider_id)
            if not llm_provider or not isinstance(llm_provider, LLMProvider):
                raise ValueError(
                    f"无法找到 ID 为 {cleaning_provider_id} 的 LLM Provider 或类型不正确"
                )

            # 初步分块
            # 优化分隔符，优先按段落分割，以获得更高质量的文本块
            text_splitter = RecursiveCharacterChunker(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                separators=["\n\n", "\n", " "],  # 优先使用段落分隔符
            )
            initial_chunks = await text_splitter.chunk(content)
            logger.info(f"初步分块完成，生成 {len(initial_chunks)} 个块用于修复。")

            # 并发处理所有块
            rate_limiter = RateLimiter(repair_max_rpm)
            tasks = [
                asyncio.create_task(
                    _repair_and_translate_chunk_with_retry(
                        chunk, llm_provider, rate_limiter
                    )
                )
                for chunk in initial_chunks
            ]
            try:
                repaired_results = await asyncio.gather(*tasks)
            except BaseException:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise

            final_chunks = []
            for result in repaired_results:
                final_chunks.extend(result)

            final_chunks = _compact_chunks(final_chunks)

            logger.info(
                f"文本修复完成: {len(initial_chunks)} 个原始块 -> {len(final_chunks)} 个最终块。"
            )

            if progress_callback:
                await progress_callback("cleaning", 100, 100)

            return final_chunks

        except KnowledgeBaseUploadError:
            raise
        except Exception as e:
            logger.error(f"使用 Provider '{cleaning_provider_id}' 清洗内容失败: {e}")
            raise KnowledgeBaseUploadError(
                stage="cleaning",
                user_message=(
                    f"使用 Provider '{cleaning_provider_id}' 清洗内容失败: {e}"
                ),
            ) from e
