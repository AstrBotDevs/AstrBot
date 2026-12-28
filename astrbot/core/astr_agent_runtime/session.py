"""Native execution and steering shared by stored and in-memory conversations."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from astrbot.core.agent.input import ImageInput, format_input_content
from astrbot.core.agent.message import dump_messages
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentSession,
    AgentTurn,
    InputReceipt,
    TurnResult,
    TurnStatus,
)

from .execution import execute_native_loop

if TYPE_CHECKING:
    from astrbot.core.agent.runners.tool_loop_agent_runner import (
        FollowUpTicket,
        ToolLoopAgentRunner,
    )
    from astrbot.core.db import BaseDatabase

    from .in_memory import InMemoryConversation


class NativeAgentSession(AgentSession):
    """Own one queue, native loop and set of steering receipts per session."""

    def __init__(
        self,
        session_id: str,
        *,
        db: BaseDatabase | None = None,
        memory: InMemoryConversation | None = None,
    ) -> None:
        super().__init__(session_id)
        self._db = db
        self.on_close: Callable[[], object] | None = None
        self._memory = memory
        self._runner: ToolLoopAgentRunner[Any] | None = None
        self._max_steps = 0
        self._steering: list[tuple[FollowUpTicket, InputReceipt]] = []

    def prepare(self, runner: ToolLoopAgentRunner[Any], max_steps: int) -> None:
        """Bind a prepared native loop to the current execution slot.

        Args:
            runner: Ready-to-run request with injected tool and hook callbacks.
            max_steps: Maximum number of model steps for this request.
        """
        self._runner = runner
        self._max_steps = max_steps

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        """Run the model and tools without accessing a chat or platform event.

        Args:
            turn: Admitted turn and its ordered output sink.

        Returns:
            The outcome of the native model loop.

        Raises:
            RuntimeError: When a stored turn was not prepared before admission.
        """
        memory = self._memory
        if memory is not None:
            self.prepare(await memory.prepare(turn), memory.max_steps)
        runner = self._runner
        if runner is None:
            raise RuntimeError("A stored conversation requires a prepared request")
        try:
            result = await execute_native_loop(runner, turn, self._max_steps)
            if memory is not None and result.status == TurnStatus.COMPLETED:
                messages = runner.run_context.messages
                if messages and messages[0].role == "system":
                    messages = messages[1:]
                memory.messages = dump_messages(
                    [message for message in messages if not message._no_save]
                )
            return result
        finally:
            self._runner = None

    def settle_steering(self, *, committed: bool) -> None:
        """Confirm only additional inputs that reached durable history.

        Args:
            committed: Whether the writer persisted consumed steering inputs.
        """
        # Cancellation can win before the scheduled loop enters execute_turn.
        self._runner = None
        for ticket, receipt in self._steering:
            if not receipt.done():
                receipt.resolve(ticket.consumed and committed)
        self._steering.clear()

    async def cancel_turn(self, turn: AgentTurn) -> None:
        """Stop this session's current native execution.

        Args:
            turn: Exact execution being cancelled.
        """
        await self.request_stop_turn(turn)

    async def request_stop_turn(self, turn: AgentTurn) -> bool:
        """Stop the native loop and allow the turn to save its history.

        Args:
            turn: Exact execution receiving the stop request.

        Returns:
            Whether the current loop can handle the stop itself.
        """
        if self.active_turn is turn and self._runner is not None:
            self._runner.request_stop()
            return True
        return False

    def steer_turn(self, turn: AgentTurn, input: AgentInput) -> InputReceipt | None:
        """Submit additional input through the runner's safe-boundary mechanism.

        Args:
            turn: Exact active execution.
            input: Additional authorized input.

        Returns:
            Receipt settled after durable consumption, or None if rejected.
        """
        if self._runner is None or self._memory is not None or not input.content:
            return None
        image_urls = [
            part.source for part in input.content if isinstance(part, ImageInput)
        ]
        text_parts = [
            part for part in input.content if not isinstance(part, ImageInput)
        ]
        text = format_input_content(text_parts)
        if not text.strip() and not image_urls:
            return None
        ticket = self._runner.follow_up(
            message_text=text,
            temp_text=input.temporary_text,
            image_urls=image_urls,
        )
        if ticket is None:
            return None
        receipt = InputReceipt()
        self._steering.append((ticket, receipt))
        return receipt

    async def history(self) -> list[dict]:
        """Read the committed history owned by this session.

        Returns:
            Detached canonical model messages.
        """
        if self._memory is not None:
            return deepcopy(self._memory.messages)
        if self._db is None:
            return []
        conversation = await self._db.get_conversation_by_id(self.id)
        return (conversation.content or []) if conversation is not None else []

    async def close(self) -> None:
        """Stop pending work before releasing private messages and tools."""
        await super().close()
        self._memory = None
        if self.on_close is not None:
            self.on_close()
            self.on_close = None
