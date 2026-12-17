"""Wrap each upstream chat attempt with usage accounting."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from dataclasses import dataclass, field
from datetime import UTC, datetime
from inspect import isawaitable
from time import monotonic
from typing import TYPE_CHECKING

from astrbot.core import db_helper, logger
from astrbot.core.config.runtime import current_message_config
from astrbot.core.db.po import ChatRequestStat
from astrbot.core.platform.astr_message_event import current_message_event
from astrbot.core.provider.entities import TokenUsage
from astrbot.core.provider.wire_profile import measure_wire_profile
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

    def mark_first_token(self) -> None:
        """Record the latency of the first streamed output."""
        if self.time_to_first_token is None:
            self.time_to_first_token = monotonic() - self.started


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
    wire_messages: Sequence[object] | str | None = None,
    wire_tools: Sequence[object] | None = None,
    wire_system: object = None,
    cached_content: str | None = None,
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
    event = current_message_event.get()
    umo = getattr(event, "unified_msg_origin", None)
    conversation_id = conversation_id or getattr(
        getattr(event, "agent_session", None), "session_id", None
    )
    provider_id = provider.provider_config.get("id") or "default"
    plugin_id = current_plugin_id.get()
    profile = None
    if wire_messages is not None:
        try:
            persona = (
                event.get_extra("_trace_persona_id") if event is not None else None
            )
            profile_scope = (
                (
                    provider_id,
                    model,
                    plugin_id,
                    umo,
                    conversation_id,
                    getattr(event, "role", None),
                    persona,
                )
                if (umo or conversation_id)
                else (
                    plugin_id,
                    provider_id,
                    model,
                )
            )
            profile = measure_wire_profile(
                wire_messages,
                wire_tools,
                wire_system,
                cached_content=cached_content,
                scope=profile_scope,
            )
        except Exception as exc:
            # An unrecognized extension payload must not prevent a model call.
            logger.debug("Request profile unavailable (%s)", type(exc).__name__)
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
            usage = request.usage
            record = ChatRequestStat(
                created_at=created_at,
                provider_id=provider_id,
                provider_model=model,
                conversation_id=conversation_id,
                umo=umo,
                plugin_id=plugin_id,
                status=request.status,
                token_input_other=usage.input_other if usage is not None else None,
                token_input_cached=usage.input_cached if usage is not None else None,
                token_output=usage.output if usage is not None else None,
                duration=monotonic() - request.started,
                time_to_first_token=request.time_to_first_token,
                wire_profile=profile,
            )
            db_helper.chat_usage_writer.enqueue(record)

    async with retry_provider_request_context(
        label, attempt, max_attempts=max_attempts
    ) as result:
        yield result
