import asyncio
import math
import weakref

from pydantic import Field
from pydantic.dataclasses import dataclass

from astrbot.api import logger
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool, ToolExecResult
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.knowledge_base.kb_helper import KBHelper
from astrbot.core.star.context import Context

_AUTOMATIC_SEARCH_SECONDS = 3.0
_AUTOMATIC_SEARCH_MIN_SECONDS = 1.0
_AUTOMATIC_SEARCH_MAX_SECONDS = 30.0


class _TurnQueryCache:
    """Turn-scoped cache deduplicating identical completed KB queries."""

    __slots__ = ("completed", "in_flight")

    def __init__(self) -> None:
        self.completed: dict[tuple[tuple, str, int, int, float], str | None] = {}
        self.in_flight: dict[tuple[tuple, str, int, int, float], asyncio.Event] = {}


_TURN_QUERY_CACHES: weakref.WeakKeyDictionary[object, _TurnQueryCache] = (
    weakref.WeakKeyDictionary()
)


def normalize_kb_auto_timeout_seconds(value: object) -> float:
    """Return a finite automatic KB timeout clamped to [1.0, 30.0] seconds.

    Args:
        value: Configured ``kb_auto_timeout_seconds`` value.

    Returns:
        Timeout in seconds, defaulting to ``3.0`` for missing or invalid inputs.
    """
    if value is None or isinstance(value, bool):
        return _AUTOMATIC_SEARCH_SECONDS
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return _AUTOMATIC_SEARCH_SECONDS
    if not isinstance(value, (int, float, str)):
        return _AUTOMATIC_SEARCH_SECONDS
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return _AUTOMATIC_SEARCH_SECONDS
    if not math.isfinite(parsed):
        return _AUTOMATIC_SEARCH_SECONDS
    return max(
        _AUTOMATIC_SEARCH_MIN_SECONDS,
        min(_AUTOMATIC_SEARCH_MAX_SECONDS, parsed),
    )


def _normalize_dedup_query(query: str) -> str:
    return " ".join(query.split()).casefold()


def _get_turn_cache(turn_scope: object | None) -> _TurnQueryCache | None:
    if turn_scope is None:
        return None
    try:
        cache = _TURN_QUERY_CACHES.get(turn_scope)
        if cache is None:
            cache = _TurnQueryCache()
            _TURN_QUERY_CACHES[turn_scope] = cache
        return cache
    except TypeError:
        return None


def _is_turn_stopped(turn_scope: object | None) -> bool:
    event = getattr(turn_scope, "_event", turn_scope)
    is_stopped = getattr(event, "is_stopped", None)
    return bool(callable(is_stopped) and is_stopped())


def check_all_kb(kb_list: list[KBHelper | None]) -> bool:
    """检查是否所有的知识库都为空

    Args:
        kb_list: 知识库实例列表，可能包含 None（未找到的知识库）

    Returns:
        bool: True 表示所有知识库都为空或未找到
    """
    # 检查是否有未找到的知识库（None）
    none_count = sum(1 for kb in kb_list if kb is None)
    if none_count > 0:
        logger.warning(
            f"[知识库] {none_count}/{len(kb_list)} 个知识库未找到或未加载，"
            "请检查配置中的知识库名称或 ID 是否正确"
        )

    # 检查是否所有非 None 的知识库都为空
    return not any(
        kb and (kb.kb.doc_count != 0 or kb.kb.chunk_count != 0) for kb in kb_list
    )


async def retrieve_knowledge_base(
    query: str,
    umo: str,
    context: Context,
    *,
    automatic: bool = False,
    auto_timeout_seconds: float | None = None,
    turn_scope: object | None = None,
) -> str | None:
    """Retrieve knowledge base context for the given query.

    Args:
        query: Search query text.
        umo: Unified message origin identifying session KB configuration.
        context: Host context providing the KB manager and session config.
        automatic: Apply ``kb_auto_timeout_seconds`` deadline during automatic
            pre-turn retrieval only.
        auto_timeout_seconds: Optional timeout override (in seconds) for
            automatic retrieval. Defaults to the session
            ``kb_auto_timeout_seconds`` setting (3.0s, clamped to 1.0–30.0s).
        turn_scope: Optional weak-referenceable turn handle (such as the
            active event) used to deduplicate identical same-turn queries.

    Returns:
        Formatted knowledge-base context string, or None when no results match.
    """
    kb_mgr = context.kb_manager
    config = context.get_config(umo=umo)

    kb_names = config.get("kb_names", [])
    top_k = config.get("kb_final_top_k", 5)

    top_k_fusion = config.get("kb_fusion_top_k", 20)
    dense_weight = config.get("kb_dense_weight", 0.9)
    if not kb_names:
        return None

    timeout_seconds = normalize_kb_auto_timeout_seconds(
        config.get("kb_auto_timeout_seconds")
        if auto_timeout_seconds is None
        else auto_timeout_seconds
    )

    turn_cache = _get_turn_cache(turn_scope)
    cache_key: tuple[tuple, str, int, int, float] | None = None
    in_flight_event: asyncio.Event | None = None

    if turn_cache is not None:
        normalized_query = _normalize_dedup_query(query)
        if normalized_query:
            cache_key = (
                tuple(kb_names),
                normalized_query,
                int(top_k),
                int(top_k_fusion),
                float(dense_weight),
            )
            while True:
                if cache_key in turn_cache.completed:
                    logger.debug(
                        "[知识库] 同轮重复查询命中缓存，跳过重复检索 (umo=%s)",
                        umo,
                    )
                    return turn_cache.completed[cache_key]
                waiter = turn_cache.in_flight.get(cache_key)
                if waiter is None:
                    in_flight_event = asyncio.Event()
                    turn_cache.in_flight[cache_key] = in_flight_event
                    break
                if automatic:
                    try:
                        async with asyncio.timeout(timeout_seconds):
                            await waiter.wait()
                    except TimeoutError:
                        logger.warning(
                            "[知识库] 自动检索等待同轮并发查询超过 %.1fs 限时 (umo=%s)",
                            timeout_seconds,
                            umo,
                        )
                        return None
                else:
                    await waiter.wait()

    try:
        budget = asyncio.timeout(timeout_seconds if automatic else None)
        try:
            async with budget:
                all_kbs = [await kb_mgr.get_kb_by_name(kb) for kb in kb_names]
                if check_all_kb(all_kbs):
                    logger.debug("所配置的所有知识库全为空，跳过检索过程")
                    if (
                        turn_cache is not None
                        and cache_key is not None
                        and not _is_turn_stopped(turn_scope)
                    ):
                        turn_cache.completed[cache_key] = None
                    return None

                logger.debug(
                    f"[知识库] 开始检索知识库，数量: {len(kb_names)}, top_k={top_k}"
                )
                kb_context = await kb_mgr.retrieve(
                    query=query,
                    kb_names=kb_names,
                    top_k_fusion=top_k_fusion,
                    top_m_final=top_k,
                    dense_weight=dense_weight,
                )
        except TimeoutError:
            if not budget.expired():
                raise
            logger.warning(
                "[知识库] 自动检索超过 %.1fs 限时，已跳过本轮自动注入 (umo=%s)",
                timeout_seconds,
                umo,
            )
            return None

        if not kb_context:
            if (
                turn_cache is not None
                and cache_key is not None
                and not _is_turn_stopped(turn_scope)
            ):
                turn_cache.completed[cache_key] = None
            return None

        formatted = kb_context.get("context_text", "")
        result = formatted or None
        if result:
            results = kb_context.get("results", [])
            logger.debug(f"[知识库] 为会话 {umo} 注入了 {len(results)} 条相关知识块")
        if (
            turn_cache is not None
            and cache_key is not None
            and not _is_turn_stopped(turn_scope)
        ):
            turn_cache.completed[cache_key] = result
        return result
    finally:
        if (
            turn_cache is not None
            and cache_key is not None
            and in_flight_event is not None
        ):
            if turn_cache.in_flight.get(cache_key) is in_flight_event:
                turn_cache.in_flight.pop(cache_key, None)
            in_flight_event.set()


@dataclass
class KnowledgeBaseQueryTool(FunctionTool[AstrAgentContext]):
    name: str = "astr_kb_search"
    description: str = (
        "Query the knowledge base for facts or relevant context. "
        "Use this tool when the user's question requires factual information, "
        "definitions, background knowledge, or previously indexed content. "
        "Only send short keywords or a concise question as the query."
    )
    parameters: dict = Field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "A concise keyword query for the knowledge base.",
                },
            },
            "required": ["query"],
        }
    )

    async def call(
        self, context: ContextWrapper[AstrAgentContext], **kwargs
    ) -> ToolExecResult:
        query = kwargs.get("query", "")
        if not isinstance(query, str) or not query.strip():
            return "error: Query parameter is empty."
        result = await retrieve_knowledge_base(
            query=query,
            umo=context.context.event.unified_msg_origin,
            context=context.context.context,
            turn_scope=context.context.event,
        )
        if not result:
            return "No relevant knowledge found."
        return result


__all__ = [
    "KnowledgeBaseQueryTool",
    "check_all_kb",
    "normalize_kb_auto_timeout_seconds",
    "retrieve_knowledge_base",
]
