"""Coordinate dense and sparse retrieval, rank fusion, and optional reranking."""

import re
import time
import weakref
from contextlib import ExitStack
from dataclasses import dataclass

from astrbot import logger
from astrbot.core.db.vec_db.base import BaseVecDB, Result
from astrbot.core.knowledge_base.kb_db_sqlite import KBSQLiteDatabase
from astrbot.core.knowledge_base.models import validate_dense_weight
from astrbot.core.knowledge_base.retrieval.rank_fusion import RankFusion
from astrbot.core.knowledge_base.retrieval.sparse_retriever import SparseRetriever
from astrbot.core.provider.provider import RerankProvider

from ..kb_helper import KBHelper

RERANK_AUTH_BILLING_STATUS_CODES = frozenset({401, 402, 403})
DEFAULT_RERANK_AUTH_COOLDOWN_SECONDS = 300.0
DEFAULT_RERANK_AUTH_MAX_COOLDOWN_SECONDS = 1800.0

_HTTP_STATUS_TEXT_RE = re.compile(
    r"\b(?:HTTP\s*|status[_\s]*code[:=\s]*)([1-5][0-9]{2})\b",
    re.IGNORECASE,
)


@dataclass
class _RerankCooldownState:
    open_until: float
    cooldown_seconds: float
    status_code: int
    provider_ref: weakref.ReferenceType[object] | None
    provider_ref_id: int

    def matches_provider(self, provider: object) -> bool:
        """Check whether this cooldown state belongs to the given provider instance.

        Args:
            provider: Rerank provider instance to compare against.

        Returns:
            True if the cooldown state tracks the same provider instance.
        """
        if self.provider_ref is not None:
            return self.provider_ref() is provider
        return self.provider_ref_id == id(provider)


def _extract_http_status(exc: BaseException) -> int | None:
    """Extract an HTTP status code from an exception or its cause/context chain.

    Args:
        exc: Exception raised by a rerank provider call.

    Returns:
        The extracted HTTP status code (100-599), or None if unavailable.
    """
    seen: set[int] = set()
    text_status = None
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for attr in ("status", "status_code"):
            raw = getattr(current, attr, None)
            if isinstance(raw, int) and not isinstance(raw, bool) and 100 <= raw <= 599:
                return raw
        response = getattr(current, "response", None)
        if response is not None:
            for attr in ("status_code", "status"):
                raw = getattr(response, attr, None)
                if (
                    isinstance(raw, int)
                    and not isinstance(raw, bool)
                    and 100 <= raw <= 599
                ):
                    return raw
        # A wrapper's status text must not hide an auth error in the cause.
        for match in _HTTP_STATUS_TEXT_RE.finditer(str(current)):
            code = int(match.group(1))
            if code in RERANK_AUTH_BILLING_STATUS_CODES:
                return code
            if text_status is None:
                text_status = code
        current = current.__cause__ or current.__context__
    return text_status


def _resolve_rerank_provider_id(
    rerank_provider: RerankProvider, explicit_id: str | None = None
) -> str:
    """Resolve a stable identifier for a rerank provider instance.

    Args:
        rerank_provider: Rerank provider instance.
        explicit_id: Optional configured provider ID from the knowledge base.

    Returns:
        A string identifier used as the cooldown key.
    """
    if explicit_id:
        return str(explicit_id)
    meta_fn = getattr(rerank_provider, "meta", None)
    if callable(meta_fn):
        try:
            meta = meta_fn()
            meta_id = getattr(meta, "id", None)
            if meta_id:
                return str(meta_id)
        except Exception:
            pass
    provider_config = getattr(rerank_provider, "provider_config", None)
    if isinstance(provider_config, dict) and provider_config.get("id"):
        return str(provider_config["id"])
    return f"{type(rerank_provider).__name__}@{id(rerank_provider)}"


@dataclass
class RetrievalResult:
    """A ranked chunk with its source document and knowledge base."""

    chunk_id: str
    doc_id: str
    doc_name: str
    kb_id: str
    kb_name: str
    content: str
    score: float
    metadata: dict


class RetrievalManager:
    """Combine vector and keyword matches across knowledge bases."""

    def __init__(
        self,
        sparse_retriever: SparseRetriever,
        rank_fusion: RankFusion,
        kb_db: KBSQLiteDatabase,
        *,
        rerank_auth_cooldown_seconds: float = DEFAULT_RERANK_AUTH_COOLDOWN_SECONDS,
        rerank_auth_max_cooldown_seconds: float = DEFAULT_RERANK_AUTH_MAX_COOLDOWN_SECONDS,
    ) -> None:
        """Configure retrieval and the cooldown for reranker failures.

        Args:
            sparse_retriever: Retrieves chunks by keyword.
            rank_fusion: Combines dense and sparse rankings.
            kb_db: Database for document and knowledge base metadata.
            rerank_auth_cooldown_seconds: Initial cooldown in seconds after a
                reranker returns HTTP 401, 402, or 403.
            rerank_auth_max_cooldown_seconds: Maximum cooldown in seconds for
                consecutive authentication or billing failures.
        """
        self.sparse_retriever = sparse_retriever
        self.rank_fusion = rank_fusion
        self.kb_db = kb_db
        self._rerank_auth_cooldown_seconds = max(
            1.0, float(rerank_auth_cooldown_seconds)
        )
        self._rerank_auth_max_cooldown_seconds = max(
            self._rerank_auth_cooldown_seconds,
            float(rerank_auth_max_cooldown_seconds),
        )
        self._rerank_cooldowns: dict[str, _RerankCooldownState] = {}

    def _is_rerank_in_cooldown(
        self, provider_id: str, rerank_provider: RerankProvider, now: float
    ) -> float:
        """Return remaining cooldown seconds (>0) if the provider circuit is open.

        Args:
            provider_id: Resolved rerank provider identifier.
            rerank_provider: Active rerank provider instance.
            now: Current monotonic timestamp in seconds.

        Returns:
            Remaining cooldown seconds, or 0.0 if the provider is not in cooldown.
        """
        state = self._rerank_cooldowns.get(provider_id)
        if state is None:
            return 0.0
        # If the provider instance was reloaded (e.g., API key updated in WebUI),
        # reset the circuit immediately so fixed credentials take effect right away.
        if not state.matches_provider(rerank_provider):
            self._rerank_cooldowns.pop(provider_id, None)
            return 0.0
        remaining = state.open_until - now
        if remaining > 0:
            return remaining
        return 0.0

    def _record_rerank_auth_failure(
        self,
        provider_id: str,
        rerank_provider: RerankProvider,
        status_code: int,
        now: float,
    ) -> float:
        """Open or extend the recoverable cooldown circuit for auth/billing HTTP errors.

        Args:
            provider_id: Resolved rerank provider identifier.
            rerank_provider: Failing rerank provider instance.
            status_code: HTTP 401, 402, or 403 status code returned by the provider.
            now: Current monotonic timestamp in seconds.

        Returns:
            The applied cooldown duration in seconds.
        """
        prev = self._rerank_cooldowns.get(provider_id)
        if prev is not None and prev.matches_provider(rerank_provider):
            cooldown = min(
                self._rerank_auth_max_cooldown_seconds,
                prev.cooldown_seconds * 2.0,
            )
        else:
            cooldown = self._rerank_auth_cooldown_seconds
        try:
            provider_ref: weakref.ReferenceType[object] | None = weakref.ref(
                rerank_provider
            )
        except TypeError:
            provider_ref = None
        self._rerank_cooldowns[provider_id] = _RerankCooldownState(
            open_until=now + cooldown,
            cooldown_seconds=cooldown,
            status_code=status_code,
            provider_ref=provider_ref,
            provider_ref_id=id(rerank_provider),
        )
        return cooldown

    def _record_rerank_success(self, provider_id: str) -> None:
        """Clear cooldown state when a rerank provider succeeds again.

        Args:
            provider_id: Resolved rerank provider identifier.
        """
        if self._rerank_cooldowns.pop(provider_id, None) is not None:
            logger.info(
                f"Rerank provider '{provider_id}' recovered after cooldown probe; re-enabling rerank."
            )

    async def retrieve(
        self,
        query: str,
        kb_ids: list[str],
        kb_id_helper_map: dict[str, KBHelper],
        top_k_fusion: int = 20,
        top_m_final: int = 5,
        dense_weight: float | None = None,
    ) -> list[RetrievalResult]:
        """Retrieve and rank chunks across the requested knowledge bases.

        Combine vector similarity and BM25 scores, then rerank the fused
        candidates when a provider is available. Keep the fused ranking if
        reranking fails or the provider is in cooldown.

        Args:
            query: Text to search for.
            kb_ids: Knowledge bases to search.
            kb_id_helper_map: Retrieval source for each knowledge base.
            top_k_fusion: Maximum number of candidates to retain after fusion.
            top_m_final: Maximum number of results to return.
            dense_weight: Request default for knowledge bases without an override.

        Returns:
            Ranked chunks with document and knowledge base metadata.
        """
        if not kb_ids:
            return []

        # Keep both searches and the metadata read on the same live stores.
        with ExitStack() as stores:
            kb_options: dict = {}
            kb_weights: dict[str, float] = {}
            new_kb_ids = []
            busy_kbs = []
            for kb_id in kb_ids:
                kb_helper = kb_id_helper_map.get(kb_id)
                if kb_helper is None:
                    logger.warning("Skipping missing knowledge base %s", kb_id)
                    continue
                # No await between this check and acquiring the read guard.
                if kb_helper.storage_blocked:
                    busy_kbs.append(kb_helper.kb.kb_name)
                    logger.warning("Skipping busy knowledge base %s", kb_id)
                    continue
                stores.enter_context(kb_helper.use_storage())
                new_kb_ids.append(kb_id)
                kb = kb_helper.kb
                try:
                    weight = validate_dense_weight(kb.dense_weight)
                except ValueError:
                    logger.warning(
                        "Invalid dense_weight for KB %s, using the request default",
                        kb_id,
                    )
                else:
                    if weight is not None:
                        kb_weights[kb_id] = weight
                kb_options[kb_id] = {
                    "top_k_dense": kb.top_k_dense or 50,
                    "top_k_sparse": kb.top_k_sparse or 50,
                    "top_m_final": kb.top_m_final or 5,
                    "vec_db": kb_helper.vec_db,
                    "rerank_provider_id": kb.rerank_provider_id,
                }

            if not new_kb_ids:
                if busy_kbs:
                    raise ValueError(
                        f"所有请求的知识库均不可用: {', '.join(busy_kbs)} 正忙，请稍后重试"
                    )
                return []
            kb_ids = new_kb_ids

            # 1. Search each vector index.
            time_start = time.time()
            dense_results = await self._dense_retrieve(
                query=query,
                kb_ids=kb_ids,
                kb_options=kb_options,
            )
            time_end = time.time()
            logger.debug(
                f"Dense retrieval across {len(kb_ids)} bases took {time_end - time_start:.2f}s and returned {len(dense_results)} results.",
            )

            # 2. Retrieve keyword matches where supported.
            time_start = time.time()
            sparse_results = await self.sparse_retriever.retrieve(
                query=query,
                kb_ids=kb_ids,
                kb_options=kb_options,
            )
            time_end = time.time()
            logger.debug(
                f"Sparse retrieval across {len(kb_ids)} bases took {time_end - time_start:.2f}s and returned {len(sparse_results)} results.",
            )

            # 3. Combine dense and sparse scores.
            time_start = time.time()
            fused_results = await self.rank_fusion.fuse(
                dense_results=dense_results,
                sparse_results=sparse_results,
                top_k=top_k_fusion,
                dense_weight=dense_weight,
                kb_weights=kb_weights,
            )
            time_end = time.time()
            logger.debug(
                f"Rank fusion took {time_end - time_start:.2f}s and returned {len(fused_results)} results.",
            )

            # 4. Fetch metadata for all matched documents in one batch.
            doc_ids = {fr.doc_id for fr in fused_results}
            metadata_map = await self.kb_db.get_documents_with_metadata_batch(doc_ids)

        retrieval_results = []
        for fr in fused_results:
            metadata_dict = metadata_map.get(fr.doc_id)
            if metadata_dict:
                retrieval_results.append(
                    RetrievalResult(
                        chunk_id=fr.chunk_id,
                        doc_id=fr.doc_id,
                        doc_name=metadata_dict["document"].doc_name,
                        kb_id=fr.kb_id,
                        kb_name=metadata_dict["knowledge_base"].kb_name,
                        content=fr.content,
                        score=fr.score,
                        metadata={
                            "chunk_index": fr.chunk_index,
                            "char_count": len(fr.content),
                        },
                    ),
                )

        # 5. Rerank the fused results.
        # Resolve the rerank provider by ID on every retrieval. Vector stores
        # cache the instance they were built with, so a provider reload would
        # otherwise keep reranking through the terminated instance and its
        # pre-reload endpoint, key and model.
        first_rerank = None
        first_rerank_provider_id = None
        for kb_id in kb_ids:
            try:
                rerank_provider = await kb_id_helper_map[kb_id].get_rp()
            except Exception as e:
                logger.warning(
                    f"Failed to resolve rerank provider for knowledge base {kb_id}: "
                    f"{type(e).__name__}"
                )
                continue
            if rerank_provider is not None:
                first_rerank = rerank_provider
                first_rerank_provider_id = kb_options.get(kb_id, {}).get(
                    "rerank_provider_id"
                )
                break
        if first_rerank and retrieval_results:
            provider_id = _resolve_rerank_provider_id(
                first_rerank, first_rerank_provider_id
            )
            now = time.monotonic()
            remaining = self._is_rerank_in_cooldown(provider_id, first_rerank, now)
            if remaining > 0:
                logger.debug(
                    f"Rerank provider '{provider_id}' is in auth/billing cooldown "
                    f"(~{int(remaining)}s remaining); skipping rerank and using fused results."
                )
            else:
                try:
                    retrieval_results = await self._rerank(
                        query=query,
                        results=retrieval_results,
                        top_k=top_m_final,
                        rerank_provider=first_rerank,
                    )
                    self._record_rerank_success(provider_id)
                except Exception as e:
                    status_code = _extract_http_status(e)
                    if status_code in RERANK_AUTH_BILLING_STATUS_CODES:
                        cooldown = self._record_rerank_auth_failure(
                            provider_id, first_rerank, status_code, time.monotonic()
                        )
                        logger.warning(
                            f"Rerank provider '{provider_id}' returned HTTP {status_code} "
                            f"(auth/billing error); entering {int(cooldown)}s cooldown "
                            f"and falling back to fused results: {type(e).__name__}"
                        )
                    else:
                        status = f", HTTP {status_code}" if status_code else ""
                        logger.warning(
                            f"Rerank provider '{provider_id}' failed "
                            f"({type(e).__name__}{status}), using fused results."
                        )

        return retrieval_results[:top_m_final]

    async def _dense_retrieve(
        self,
        query: str,
        kb_ids: list[str],
        kb_options: dict,
    ) -> list[Result]:
        """Combine dense hits from the requested knowledge bases.

        Args:
            query: Text to search for.
            kb_ids: Knowledge bases to search.
            kb_options: Retrieval settings and vector store for each knowledge base.

        Returns:
            Hits sorted by descending similarity.
        """
        all_results: list[Result] = []
        for kb_id in kb_ids:
            if kb_id not in kb_options:
                continue
            try:
                vec_db: BaseVecDB = kb_options[kb_id]["vec_db"]
                dense_k = int(kb_options[kb_id]["top_k_dense"])
                vec_results = await vec_db.retrieve(
                    query=query,
                    top_k=dense_k,
                    fetch_k=dense_k * 2,
                    rerank=False,  # Rerank once after fusion across all bases.
                    metadata_filters={"kb_id": kb_id},
                )

                all_results.extend(vec_results)
            except Exception as e:
                logger.error(
                    f"知识库 {kb_id} 稠密检索失败: {type(e).__name__}: {e}",
                    exc_info=True,
                )

        all_results.sort(key=lambda x: x.similarity, reverse=True)
        return all_results

    async def _rerank(
        self,
        query: str,
        results: list[RetrievalResult],
        top_k: int,
        rerank_provider: RerankProvider,
    ) -> list[RetrievalResult]:
        """Rerank fused candidates using the provider's relevance scores.

        Args:
            query: Text to search for.
            results: Candidates from rank fusion.
            top_k: Maximum number of reranked results to return.
            rerank_provider: Provider that scores each chunk against the query.

        Returns:
            Candidates in descending order of relevance.
        """
        if not results:
            return []

        # Preserve candidate order so the provider's indices map back to results.
        docs = [r.content for r in results]

        rerank_results = await rerank_provider.rerank(
            query=query,
            documents=docs,
        )

        # Replace fusion scores with the provider's relevance scores.
        reranked_list = []
        for rerank_result in rerank_results:
            idx = rerank_result.index
            if idx < len(results):
                result = results[idx]
                result.score = rerank_result.relevance_score
                reranked_list.append(result)

        reranked_list.sort(key=lambda x: x.score, reverse=True)

        return reranked_list[:top_k]
