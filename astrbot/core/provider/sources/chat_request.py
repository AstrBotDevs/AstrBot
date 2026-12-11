"""Wrap each upstream chat attempt with usage accounting."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import wraps
from inspect import isawaitable, signature
from time import monotonic
from typing import TYPE_CHECKING, Any

from astrbot import logger
from astrbot.core import db_helper
from astrbot.core.config.runtime import current_message_config
from astrbot.core.db.po import ChatRequestStat
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.provider.entities import LLMResponse, TokenUsage
from astrbot.core.provider.usage_context import chat_request_kind
from astrbot.core.utils.async_generator import iterate_in_task
from astrbot.core.utils.plugin_scope import current_plugin_id

from .request_retry import retry_provider_request_context

if TYPE_CHECKING:
    from astrbot.core.provider.provider import Provider


@dataclass
class ChatAttempt:
    """Usage snapshots collected during one request."""

    started: float = field(default_factory=monotonic)
    usage: TokenUsage | None = None
    time_to_first_token: float | None = None
    status: str = "completed"
    terminal_response: bool = False

    def mark_first_token(self) -> None:
        """Record the latency of the first streamed output."""
        if self.time_to_first_token is None:
            self.time_to_first_token = monotonic() - self.started


@dataclass
class _AdapterObservation:
    provider: "Provider"
    task: asyncio.Task
    native_attempt: bool = False


_adapter_observation: ContextVar[_AdapterObservation | None] = ContextVar(
    "chat_adapter_observation", default=None
)


def _request_metadata(
    provider: "Provider",
    model: str | None,
    conversation_id: str | None,
    granularity: str,
) -> dict[str, Any]:
    event = current_message_event.get()
    plugin_id = current_plugin_id.get()
    wakeup = getattr(event, "event_kind", None) == "agent_wakeup"
    origin = (
        "wakeup"
        if wakeup
        else "plugin"
        if plugin_id
        else "chat"
        if event
        else "detached"
    )
    trace = getattr(event, "trace", None)
    return {
        "provider_id": provider.provider_config.get("id") or "default",
        "provider_source_id": provider.provider_config.get("provider_source_id")
        or None,
        "provider_model": model or "",
        "conversation_id": conversation_id
        or getattr(getattr(event, "agent_session", None), "session_id", None),
        "umo": getattr(event, "unified_msg_origin", None),
        "plugin_id": plugin_id,
        "trace_id": getattr(trace, "trace_id", None) or getattr(trace, "span_id", None),
        "origin_type": origin,
        "request_kind": chat_request_kind.get() or origin,
        "granularity": granularity,
    }


def _enqueue_usage(
    metadata: dict[str, Any], started_at: datetime, request: ChatAttempt
) -> None:
    usage = request.usage
    try:
        db_helper.chat_usage_writer.enqueue(
            ChatRequestStat(
                **metadata,
                created_at=started_at,
                status=request.status,
                token_input_other=usage.input_other if usage is not None else None,
                token_input_cached=usage.input_cached if usage is not None else None,
                token_output=usage.output if usage is not None else None,
                duration=monotonic() - request.started,
                time_to_first_token=request.time_to_first_token,
            )
        )
    except Exception:
        logger.warning("Could not enqueue a chat usage record.", exc_info=True)


def instrument_chat_adapter(provider: "Provider") -> None:
    """Record one adapter-level call when no native transport attempt was observed."""
    if getattr(provider, "_chat_usage_instrumented", False):
        return
    text_chat = provider.text_chat
    text_chat_stream = provider.text_chat_stream

    def metadata(call, args, kwargs):
        try:
            bound = signature(call).bind_partial(*args, **kwargs).arguments
        except (TypeError, ValueError):
            bound = kwargs
        model = kwargs.get("model") or bound.get("model")
        if not model:
            try:
                model = provider.get_model()
            except Exception:
                model = None
        conversation = kwargs.get("conversation_id") or bound.get("conversation_id")
        return _request_metadata(provider, model, conversation, "adapter")

    @asynccontextmanager
    async def observe(call, args, kwargs):
        task = asyncio.current_task()
        assert task is not None
        started_at = datetime.now(UTC)
        recorded = ChatAttempt()
        details = metadata(call, args, kwargs)
        observation = _AdapterObservation(provider, task)
        token = _adapter_observation.set(observation)
        try:
            yield recorded
        except (asyncio.CancelledError, GeneratorExit):
            if not recorded.terminal_response:
                recorded.status = "aborted"
            raise
        except Exception:
            recorded.status = "error"
            raise
        finally:
            _adapter_observation.reset(token)
            if not observation.native_attempt:
                _enqueue_usage(details, started_at, recorded)

    def tracking_current_adapter() -> bool:
        active = _adapter_observation.get()
        return (
            active is not None
            and active.provider is provider
            and active.task is asyncio.current_task()
        )

    def collect_usage(request: ChatAttempt, value: LLMResponse) -> None:
        if not isinstance(value, LLMResponse):
            return
        if value.usage is not None:
            request.usage = value.usage
        if not value.is_chunk:
            request.terminal_response = True
        if value.role == "err":
            request.status = "error"
        if value.completion_text or value.reasoning_content:
            request.mark_first_token()

    @wraps(text_chat)
    async def record_text(*args, **kwargs):
        if tracking_current_adapter():
            return await text_chat(*args, **kwargs)
        async with observe(text_chat, args, kwargs) as request:
            result = await text_chat(*args, **kwargs)
            collect_usage(request, result)
            return result

    @wraps(text_chat_stream)
    async def record_stream(*args, **kwargs):
        # Owning the original iterator in one task keeps its usage and cleanup
        # private to this stream even when the consumer advances it elsewhere.
        async def run():
            async with observe(text_chat_stream, args, kwargs) as request:
                async with aclosing(text_chat_stream(*args, **kwargs)) as replies:
                    async for reply in replies:
                        collect_usage(request, reply)
                        yield reply

        async with aclosing(iterate_in_task(run())) as replies:
            async for reply in replies:
                yield reply

    provider.text_chat = record_text  # type: ignore[method-assign]
    provider.text_chat_stream = record_stream  # type: ignore[method-assign]
    provider._chat_usage_instrumented = True


@asynccontextmanager
async def chat_request[T](
    provider: "Provider",
    label: str,
    model: str,
    factory: Callable[[], Awaitable[T] | AbstractAsyncContextManager[T]],
    *,
    conversation_id: str | None,
    max_attempts: int | None,
    streaming: bool = False,
) -> AsyncIterator[tuple[T, ChatAttempt]]:
    """Track each attempt, including failed opens and interrupted streams.

    Args:
        provider: Chat adapter issuing the request.
        label: Provider name used in retry logs.
        model: Model sent to the upstream API.
        factory: One SDK call or a context manager that opens one stream.
        conversation_id: Explicit conversation attribution when provided.
        max_attempts: Transport retry limit.
        streaming: Whether to close the returned stream when the consumer exits.

    Yields:
        The SDK response and its record for the adapter to fill from usage metadata.
    """
    metadata = _request_metadata(provider, model, conversation_id, "transport")
    if max_attempts is None:
        scope = current_message_config.get()
        if scope is not None and scope.active:
            agent = scope.config.get("agent")
            agent_cfg = agent.get("config") if isinstance(agent, dict) else None
            model_cfg = agent_cfg.get("model") if isinstance(agent_cfg, dict) else None
            if isinstance(model_cfg, dict):
                max_attempts = model_cfg.get("request_max_retries")

    @asynccontextmanager
    async def attempt():
        active = _adapter_observation.get()
        if active is not None and active.provider is provider:
            active.native_attempt = True
        request = ChatAttempt()
        created_at = datetime.now(UTC)
        try:
            async with AsyncExitStack() as stack:
                response = factory()
                if isawaitable(response):
                    response = await response
                if isinstance(response, AbstractAsyncContextManager):
                    response = await stack.enter_async_context(response)
                elif streaming and hasattr(response, "aclose"):
                    await stack.enter_async_context(aclosing(response))
                yield response, request
        except (asyncio.CancelledError, GeneratorExit):
            request.status = "aborted"
            raise
        except Exception:
            request.status = "error"
            raise
        finally:
            _enqueue_usage(metadata, created_at, request)

    async with retry_provider_request_context(
        label, attempt, max_attempts=max_attempts
    ) as result:
        yield result
