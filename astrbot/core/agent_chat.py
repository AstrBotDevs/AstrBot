"""Chat-only policy retained by Core while a runtime executes a turn."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import Context, copy_context
from dataclasses import dataclass, field

from astrbot.core.agent.events import OutputReady, TurnStatus
from astrbot.core.agent.output import ReasoningOutput
from astrbot.core.agent.runtime import AgentInput, AgentTurn, InputReceipt, TurnResult
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    current_message_event,
    streaming_response_event,
)
from astrbot.core.provider.sources.chat_request import ChatOrigin, current_chat_origin


@contextmanager
def bind_chat_event(event: AstrMessageEvent | None) -> Iterator[None]:
    """Scope an already managed event without owning registration or cleanup.

    Args:
        event: The source for a Core callback, or None at a runtime boundary.

    Yields:
        Control with the requested binding, restoring the caller even on cancellation.
    """
    token = current_message_event.set(event)
    streaming = streaming_response_event.get()
    stream_token = (
        streaming_response_event.set(None) if streaming is not event else None
    )
    try:
        yield
    finally:
        if stream_token is not None:
            streaming_response_event.reset(stream_token)
        current_message_event.reset(token)


def chat_execution_context(umo: str, conversation_id: str) -> Context:
    """Keep tracing and usage attribution without inheriting a live chat event.

    Args:
        umo: Origin of the chat request.
        conversation_id: Conversation that owns the model usage.

    Returns:
        A detached task context for native chat or on-demand compression.
    """
    with bind_chat_event(None):
        scope = copy_context()
    scope.run(current_chat_origin.set, ChatOrigin(umo, conversation_id))
    return scope


@dataclass(frozen=True, slots=True)
class ActiveChat:
    """Bind a runtime handle to its source on the Core side only."""

    turn: AgentTurn
    event: AstrMessageEvent
    send_to_user: bool
    _steering_key: object = field(default_factory=object, init=False, repr=False)

    async def execute(self, *, context: Context | None = None) -> TurnResult:
        """Reserve steering for inputs admitted through this chat.

        Args:
            context: Runtime execution scope without the live event.

        Returns:
            The result before chat presentation.
        """
        return await self.turn.execute(context=context, steering_key=self._steering_key)

    def steer(
        self, input: AgentInput, source: AstrMessageEvent, *, send_to_user: bool = True
    ) -> InputReceipt | None:
        """Verify chat policy before the runtime checks the effective permissions.

        Args:
            input: Additional content with independently resolved permissions.
            source: Chat in which the additional input was submitted.
            send_to_user: Whether the input permits automatic delivery.

        Returns:
            A receipt for accepted steering, or None to queue a new turn.
        """
        if (
            self.event.unified_msg_origin != source.unified_msg_origin
            or self.send_to_user != send_to_user
            or self.event.plugins_name != source.plugins_name
        ):
            return None
        with bind_chat_event(None):
            return self.turn.steer(input, key=self._steering_key)

    def publish_reply(self, result: TurnResult) -> None:
        """Record a visible reply exactly once before the turn settles.

        Args:
            result: Final result after the runtime has committed its history.
        """
        if result.status != TurnStatus.COMPLETED:
            return
        content = tuple(
            part for part in result.content if not isinstance(part, ReasoningOutput)
        )
        if content:
            self.turn.emit(
                OutputReady(
                    target_umo=self.event.unified_msg_origin,
                    source="reply",
                    content=content,
                )
            )
