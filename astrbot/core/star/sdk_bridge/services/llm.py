from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.llm import (
    ChatChunk,
    ChatResponse,
    ChatToolCall,
    ProviderInfo,
    ProviderKind,
    RerankResult,
)

from astrbot.core.agent.delta_buffer import (
    DEFAULT_BATCHING,
    Batching,
    DeltaBuffer,
    validate_batching,
)
from astrbot.core.utils.llm_metadata import LLM_METADATAS

from ..convert import to_core_context_message, to_umo_string

if TYPE_CHECKING:
    from astrbot.core.provider.entities import LLMResponse
    from astrbot.core.provider.provider import Provider
    from astrbot.core.star.context import Context

    from .tools import ToolRegisterService

_KIND_TO_PROVIDER_TYPE = {
    ProviderKind.CHAT: "CHAT_COMPLETION",
    ProviderKind.EMBEDDING: "EMBEDDING",
    ProviderKind.RERANK: "RERANK",
    ProviderKind.DECISION: "DECISION",
    ProviderKind.SPEECH_TO_TEXT: "SPEECH_TO_TEXT",
    ProviderKind.TEXT_TO_SPEECH: "TEXT_TO_SPEECH",
}


async def _resolve_provider(
    manager: Any,
    payload: dict[str, Any],
    *,
    default_kind: ProviderKind,
) -> Any:
    """Resolve a provider by explicit ID or the session's default."""
    provider_id = payload.get("provider_id")
    if provider_id:
        provider = await manager.get_provider_by_id(str(provider_id))
        if provider is None:
            raise NotFound(f"provider not found: {provider_id}")
        return provider
    kind = _parse_kind(payload, default=default_kind)
    umo = payload.get("umo")
    from astrbot.core.provider.entities import ProviderType as CoreProviderType

    try:
        return await manager.get_using_provider_async(
            provider_type=CoreProviderType[_KIND_TO_PROVIDER_TYPE[kind]],
            umo=to_umo_string(umo) if umo is not None else None,
        )
    except ValueError:
        if kind not in (ProviderKind.RERANK, ProviderKind.EMBEDDING):
            raise
        return next(iter(getattr(manager, f"{kind.value}_provider_insts", ())), None)


class RerankService:
    """Rank documents with a Host rerank provider."""

    capability_id = "models.rerank"

    def __init__(self, context: Context) -> None:
        self._context = context

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        if operation != "rerank":
            raise NotFound(f"unknown rerank operation: {operation}")
        query = payload.get("query")
        documents = payload.get("documents")
        top_n = payload.get("top_n")
        if not isinstance(query, str) or not query.strip():
            raise InvalidRequest("query must be a nonempty string")
        if (
            not isinstance(documents, (list, tuple))
            or not documents
            or not all(isinstance(doc, str) for doc in documents)
        ):
            raise InvalidRequest("documents must be a nonempty list of strings")
        if top_n is not None and (type(top_n) is not int or top_n < 1):
            raise InvalidRequest("top_n must be a positive integer")
        provider = await _resolve_provider(
            self._context.provider_manager,
            {"provider_id": payload.get("provider_id")},
            default_kind=ProviderKind.RERANK,
        )
        if provider is None or provider.meta().provider_type.name != "RERANK":
            raise NotFound("no matching rerank provider available")
        ranked = await provider.rerank(query, list(documents), top_n=top_n)
        return {
            "results": [
                RerankResult(item.index, item.relevance_score) for item in ranked
            ]
        }


class ModelInspectService:
    """Expose provider metadata without granting access to inference."""

    capability_id = "models.inspect"

    def __init__(self, context: Context) -> None:
        self._context = context

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Read the selected provider or list providers for a model kind.

        Args:
            operation: Either current_provider or list_providers.
            payload: Provider kind and optional session for provider selection.

        Returns:
            Public metadata for the matching providers.

        Raises:
            NotFound: The operation is outside the inspection API.
            InvalidRequest: The provider kind is missing or invalid.
        """
        if operation == "current_provider":
            provider = await _resolve_provider(
                self._context.provider_manager,
                payload,
                default_kind=ProviderKind.CHAT,
            )
            return {
                "provider": (
                    _to_provider_info(provider) if provider is not None else None
                ),
            }
        if operation == "list_providers":
            kind = _parse_kind(payload)
            manager = self._context.provider_manager
            insts = {
                ProviderKind.CHAT: "provider_insts",
                ProviderKind.EMBEDDING: "embedding_provider_insts",
                ProviderKind.RERANK: "rerank_provider_insts",
                ProviderKind.DECISION: "decision_provider_insts",
                ProviderKind.SPEECH_TO_TEXT: "stt_provider_insts",
                ProviderKind.TEXT_TO_SPEECH: "tts_provider_insts",
            }[kind]
            return {
                "providers": [
                    _to_provider_info(provider) for provider in getattr(manager, insts)
                ],
            }
        raise NotFound(f"unknown model inspection operation: {operation}")


class LLMGenerateService:
    """Serve the models.chat capability through the AstrBot provider manager."""

    capability_id = "models.chat"

    def __init__(
        self, context: Context, tools: ToolRegisterService, store: Any = None
    ) -> None:
        """Initialize the service.

        Args:
            context: AstrBot star context with the provider manager.
            tools: Tool registrations for the calling plugin.
            store: Optional asset store for content part resolution.
        """
        self._context = context
        self._store = store
        self._tools = tools

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve one-shot and streaming chat completions."""
        if operation not in ("generate", "generate_stream"):
            raise NotFound(f"unknown llm operation: {operation}")

        tools = self._tools.resolve(payload.get("tools"))
        kwargs = await _text_chat_kwargs(
            payload,
            resolve_asset=self._store.resolve_input if self._store else None,
        )
        if tools is not None:
            kwargs["func_tool"] = tools
        provider = await self._resolve_chat_provider(payload)
        if operation == "generate_stream":
            try:
                batching = validate_batching(payload.get("batching", DEFAULT_BATCHING))
            except ValueError as exc:
                raise InvalidRequest(str(exc)) from exc
            return self._stream(provider, kwargs, batching)

        response = await provider.text_chat(**kwargs)
        return {
            "response": ChatResponse(
                content=response.completion_text or "",
                reasoning_content=response.reasoning_content or None,
                tool_calls=_chat_tool_calls(response),
            ),
        }

    @staticmethod
    async def _stream(
        provider: Provider, kwargs: dict[str, Any], batching: Batching
    ) -> AsyncIterator[ChatChunk]:
        """Stream deltas followed by any complete tool calls.

        Args:
            provider: Chat provider selected for this request.
            kwargs: Provider inputs including any authorized tools.
            batching: Profile for coalescing adjacent text and reasoning.

        Yields:
            Ordered chat increments with tool calls in a separate final chunk.
        """
        buffer = DeltaBuffer(batching)
        stream = provider.text_chat_stream(**kwargs)
        if inspect.isawaitable(stream):
            stream = await stream
        iterator = aiter(stream)
        ready: asyncio.Queue[ChatChunk | None] = asyncio.Queue()
        resume = asyncio.Event()
        resume.set()

        def publish(text: str, reasoning: bool) -> None:
            resume.clear()
            ready.put_nowait(ChatChunk("", text) if reasoning else ChatChunk(text))

        async def produce() -> tuple[ChatToolCall, ...]:
            # Keep the provider in one task, including its async context managers.
            # A timer can deliver the pending tail during a slow upstream read.
            sent_text = sent_reasoning = False
            calls: tuple[ChatToolCall, ...] = ()
            try:
                async for response in iterator:
                    text = response.completion_text
                    reasoning = response.reasoning_content
                    if response.is_chunk:
                        sent_text |= bool(text)
                        sent_reasoning |= bool(reasoning)
                    else:
                        # Tool names in live deltas can be previews without arguments.
                        calls = _chat_tool_calls(response)
                        # Providers normally finish with an aggregate response.
                        # Keep channels supplied only in that final response.
                        if sent_text:
                            text = ""
                        if sent_reasoning:
                            reasoning = None
                    if reasoning:
                        buffer.push(reasoning, publish, reasoning=True)
                    if text:
                        buffer.push(text, publish, reasoning=False)
                    # Let the RPC window control demand, including the first ACK.
                    await resume.wait()
                return calls
            finally:
                buffer.finish()
                ready.put_nowait(None)
                if close := getattr(iterator, "aclose", None):
                    await close()

        producer = asyncio.create_task(produce())
        try:
            while (chunk := await ready.get()) is not None:
                yield chunk
                if ready.empty():
                    resume.set()
            # The producer flushes pending text before closing the queue.
            if calls := await producer:
                yield ChatChunk(delta="", tool_calls=calls)
        finally:
            if not producer.done():
                producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)

    async def _resolve_chat_provider(self, payload: dict[str, Any]) -> Any:
        """Resolve the chat provider for generate operations."""
        provider = await _resolve_provider(
            self._context.provider_manager,
            payload,
            default_kind=ProviderKind.CHAT,
        )
        if provider is None:
            raise NotFound("no chat provider available")
        return provider


def _chat_tool_calls(response: LLMResponse) -> tuple[ChatToolCall, ...]:
    """Convert the provider's final calls without exposing partial arguments.

    Args:
        response: Aggregated provider response for a completion.

    Returns:
        Complete calls in provider order. A truncated response or a failed
        argument parse can leave placeholder arguments in the provider result.
    """
    if response.is_truncated:
        return ()
    return tuple(
        ChatToolCall(
            id=call_id,
            name=name,
            arguments=arguments,
            extra_content=response.tools_call_extra_content.get(call_id),
        )
        for call_id, name, arguments in zip(
            response.tools_call_ids,
            response.tools_call_name,
            response.tools_call_args,
            strict=True,
        )
        if call_id not in response.tools_call_errors
    )


def _parse_kind(
    payload: dict[str, Any],
    *,
    default: ProviderKind | None = None,
) -> ProviderKind:
    """Parse the provider kind field."""
    raw = payload.get("kind")
    if raw is None:
        if default is not None:
            return default
        raise InvalidRequest("kind is required")
    try:
        return ProviderKind(str(raw))
    except ValueError as exc:
        raise InvalidRequest(f"unknown provider kind: {raw}") from exc


def _to_provider_info(provider: Any) -> ProviderInfo:
    """Read only public metadata without probing the provider.

    Args:
        provider: An initialized Core provider instance.

    Returns:
        A snapshot shared by provider listing and current-provider queries.
    """
    meta = provider.meta()
    kind = next(
        (
            kind
            for kind, name in _KIND_TO_PROVIDER_TYPE.items()
            if name == meta.provider_type.name
        ),
        ProviderKind.CHAT,
    )
    modalities: tuple[str, ...] = ()
    dimension = max_context_tokens = max_output_tokens = None
    if kind is ProviderKind.CHAT:
        config = provider.provider_config
        declared = config.get("modalities")
        if isinstance(declared, list):
            modalities = tuple(item for item in declared if isinstance(item, str))
        # Match the runner's explicit context limit before consulting the cache.
        model_info = LLM_METADATAS.get(meta.model) if meta.model else None
        limits = (model_info.get("limit") or {}) if model_info else {}
        context = config.get("max_context_tokens")
        if type(context) is not int or context <= 0:
            context = limits.get("context")
        if type(context) is int and context > 0:
            max_context_tokens = context
        output = limits.get("output")
        if type(output) is int and output > 0:
            max_output_tokens = output
    elif kind is ProviderKind.EMBEDDING:
        try:
            size = provider.get_dim()
        except (ValueError, TypeError, NotImplementedError):
            size = None
        if type(size) is int and size > 0:
            dimension = size
    return ProviderInfo(
        id=str(meta.id),
        kind=kind,
        model=meta.model,
        provider_type=str(meta.type),
        modalities=modalities,
        dimension=dimension,
        max_context_tokens=max_context_tokens,
        max_output_tokens=max_output_tokens,
    )


async def _text_chat_kwargs(
    payload: dict[str, Any],
    *,
    resolve_asset: Any = None,
) -> dict[str, Any]:
    """Build provider.text_chat kwargs from the operation payload."""
    kwargs: dict[str, Any] = {}
    prompt = payload.get("prompt")
    if prompt is not None:
        kwargs["prompt"] = str(prompt)
    messages = payload.get("messages")
    if messages:
        kwargs["contexts"] = [
            await to_core_context_message(message, resolve_asset=resolve_asset)
            for message in messages
        ]
    system_prompt = payload.get("system_prompt")
    if system_prompt is not None:
        kwargs["system_prompt"] = str(system_prompt)
    return kwargs
