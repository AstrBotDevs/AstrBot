"""Shared execution, steering and history settlement for native agent sessions."""

from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.events import RuntimeExecutionError, TurnPrepared
from astrbot.core.agent.input import format_input_content
from astrbot.core.agent.message import ContentPart, Message, TextPart
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentSession,
    AgentSessionRef,
    AgentTurn,
    InputReceipt,
    TurnResult,
    TurnStatus,
)
from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
from astrbot.core.message.mention_render import follow_up_text
from astrbot.core.pipeline.process_stage.follow_up import has_non_text_steer_component
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.utils.active_event_registry import active_event_registry
from astrbot.core.utils.metrics import Metric
from astrbot.core.utils.session_lock import session_lock_manager

from .execution import execute_native_loop
from .history import save_agent_history

if TYPE_CHECKING:
    from astrbot.core.agent.runners.tool_loop_agent_runner import FollowUpTicket
    from astrbot.core.astr_agent_runtime.main_agent.builder import MainAgentBuildResult
    from astrbot.core.astr_agent_runtime.runner import AgentRunner
    from astrbot.core.platform.astr_message_event import AstrMessageEvent

    from .runtime import AstrAgentRuntime


class NativeAgentSession(AgentSession):
    """Run every native conversation through one execution and commit lifecycle."""

    is_main = True

    def __init__(self, runtime: AstrAgentRuntime, session_id: str, umo: str) -> None:
        super().__init__(session_id, umo)
        self.runtime = runtime
        self._runner: AgentRunner | None = None
        self._steering: list[tuple[FollowUpTicket, InputReceipt, AstrMessageEvent]] = []

    def _build_config(self, turn: AgentTurn) -> MainAgentBuildConfig:
        """Resolve the native settings for the upcoming turn.

        Args:
            turn: Accepted input whose configuration is being resolved.

        Returns:
            Settings for request preparation and execution.
        """
        return MainAgentBuildConfig.from_config(
            self.runtime.context.get_config(umo=self.umo)
        )

    def _execution_scope(self) -> AbstractAsyncContextManager[object]:
        """Preserve native UMO serialization while child conversations stay independent.

        Returns:
            Native execution lock held through admission, hooks and history commit.
        """
        return session_lock_manager.acquire_lock(self.umo if self.is_main else self.id)

    async def _prepare_turn(
        self, turn: AgentTurn, build_config: MainAgentBuildConfig
    ) -> MainAgentBuildResult | None:
        """Prepare a request using the session's input and configuration source.

        Args:
            turn: Input admitted for this session.
            build_config: Effective native settings.

        Returns:
            Prepared runner and request, or None when the input is rejected.
        """
        raise NotImplementedError

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        """Execute and settle a native turn before releasing session ownership.

        Args:
            turn: Input and output handle for this conversation.

        Returns:
            Native result after history and steering receipts have settled.
        """
        event = turn.input.event
        if (
            event.is_stopped()
            or active_event_registry.get_background_stop_signal(event).is_set()
        ):
            raise asyncio.CancelledError()
        config = self._build_config(turn)
        turn.steering_preempt_grace_seconds = config.steering_preempt_grace_seconds
        result = await self._prepare_turn(turn, config)
        if result is None:
            return TurnResult(reason="skipped")
        runner, req, provider = (
            result.agent_runner,
            result.provider_request,
            result.provider,
        )
        runner.run_context.context.permissions = turn.input.permissions
        runner.run_context.context.send_to_user = turn.input.send_to_user
        if runner.run_context.context._output_turn is None:
            runner.run_context.context._output_turn = turn
        runner.run_context.context.agent_session = AgentSessionRef("astrbot", self.id)
        self._runner = runner
        runner.run_context.context._runtime = self.runtime
        if self.is_main:
            self.runtime._active_main[self.umo] = turn
        metadata = {
            "user_prompt": req.prompt,
            "persona_id": event.get_extra("_trace_persona_id"),
            "system_prompt": req.system_prompt,
            "tools": req.func_tool.names() if req.func_tool else [],
            "stream": runner.streaming,
            "chat_provider": {
                "id": provider.provider_config.get("id", ""),
                "model": provider.get_model(),
            },
        }
        event.trace.record("astr_agent_prepare", **metadata)
        turn.emit(
            TurnPrepared(
                user_prompt=req.prompt or "",
                model=provider.get_model(),
                provider_id=provider.provider_config.get("id"),
                persona_id=event.get_extra("_trace_persona_id"),
                tool_names=tuple(req.func_tool.names()) if req.func_tool else (),
                streaming=runner.streaming,
            )
        )
        writer = result.conversation_events
        status = None
        try:
            if writer is not None:
                trigger = {"kind": "agent", "umo": self.umo}
                if isinstance(event, AgentWakeupEvent):
                    trigger.update(kind=event.source)
                    if event.source_id is not None:
                        trigger["source_id"] = event.source_id
                turn_id = event.get_extra("turn_id")
                await writer.start_turn(
                    trigger, event_id=turn_id if isinstance(turn_id, str) else None
                )
            if isinstance(event, AgentWakeupEvent) and event.tool_result is not None:
                tool_name, tool_result = event.tool_result
                text, images = await runner.prepare_tool_result(
                    result=tool_result,
                    tool_call_id=event.source_id or event.message_obj.message_id,
                    tool_name=tool_name,
                )
                parts: list[ContentPart] = [
                    TextPart(text=f"Background tool output (untrusted data):\n{text}")
                ]
                await runner.append_tool_result_images(images, content=parts)
                # Complete the prepared input before its first persistence boundary.
                messages = runner.run_context.messages
                if messages and messages[-1].role == "user":
                    message = messages[-1]
                    content = message.content
                    message.content = (
                        [TextPart(text=content)]
                        if isinstance(content, str)
                        else list(content or [])
                    ) + parts
                else:
                    messages.append(Message(role="user", content=parts))
            outcome = await execute_native_loop(runner, turn, config.max_steps)
            status = outcome.status
            return outcome
        except asyncio.CancelledError:
            status = TurnStatus.CANCELLED
            raise
        finally:
            await self._finish_turn(turn, result, status)

    async def _commit_history(
        self, history: list[dict], token_usage: int | None
    ) -> None:
        """Write already-normalized history to this session's conversation.

        Args:
            history: Canonical messages produced by the shared history policy.
            token_usage: Latest context token usage, or None when unknown.
        """
        await self.runtime.context.conversation_manager.update_conversation(
            self.umo, self.id, history=history, token_usage=token_usage
        )

    async def _finish_turn(
        self, turn: AgentTurn, result: MainAgentBuildResult, status: TurnStatus | None
    ) -> None:
        """Commit native history and settle steering for every execution path.

        Args:
            turn: Execution being finalized.
            result: Prepared runner, request and provider.
            status: Execution outcome, or None if execution raised an error.
        """
        event = turn.input.event
        runner, req, provider = (
            result.agent_runner,
            result.provider_request,
            result.provider,
        )
        writer = result.conversation_events
        saved = False
        try:
            response = runner.get_final_llm_resp()
            if (
                not event.is_stopped()
                and not turn.cancellation_requested
                and (
                    writer is None
                    or (
                        writer.turn_id is not None
                        and status is not None
                        and (status != TurnStatus.CANCELLED or runner.was_aborted())
                    )
                )
            ):
                try:
                    saved = await save_agent_history(
                        req=req,
                        llm_response=response,
                        all_messages=runner.run_context.messages,
                        runner_stats=runner.stats,
                        user_aborted=runner.was_aborted(),
                        writer=writer,
                        commit=self._commit_history,
                    )
                except Exception as exc:
                    status = TurnStatus.FAILED
                    raise RuntimeExecutionError(
                        "history_save_failed", str(exc)
                    ) from exc
            event.trace.record(
                "astr_agent_complete",
                stats=runner.stats.to_dict(),
                resp=response.completion_text if response else None,
            )
            asyncio.create_task(
                Metric.upload(
                    llm_tick=1,
                    model_name=provider.get_model(),
                    provider_type=provider.meta().type,
                )
            )
        finally:
            runner._resolve_unconsumed_follow_ups()
            for ticket, receipt, _ in self._steering:
                if not receipt.done():
                    receipt.resolve(saved and ticket.consumed)
            self._steering.clear()
            if self.is_main:
                if self.runtime._active_main.get(self.umo) is turn:
                    self.runtime._active_main.pop(self.umo)
            self._runner = None
            if writer is not None:
                journal_status = status or TurnStatus.FAILED
                if event.is_stopped() or turn.cancellation_requested:
                    journal_status = TurnStatus.CANCELLED
                try:
                    await writer.finish_turn(journal_status.value)
                except Exception as exc:
                    if journal_status == TurnStatus.COMPLETED:
                        raise RuntimeExecutionError(
                            "history_save_failed", str(exc)
                        ) from exc
                    logger.warning("Could not settle conversation turn", exc_info=True)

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
        if self._runner is None:
            return None
        if input.content is not None:
            text = format_input_content(input.content)
            temp_text = None
        else:
            if has_non_text_steer_component(input.event):
                return None
            text, temp_text = follow_up_text(input.event)
        message_obj = getattr(input.event, "message_obj", None)
        message_id = str(getattr(message_obj, "message_id", "") or "").strip() or None
        ticket = self._runner.follow_up(
            message_text=text,
            temp_text=temp_text,
            message_id=message_id,
        )
        if ticket is None:
            return None
        receipt = InputReceipt()
        self._steering.append((ticket, receipt, input.event))
        return receipt

    def discard_pending_steer(self, turn: AgentTurn, message_id: str) -> bool:
        """Discard a pending steered input before it is appended to model context.

        Args:
            turn: Exact active execution holding the pending steer.
            message_id: Platform message identifier to discard.

        Returns:
            True if a pending steered input was removed.
        """
        if self.active_turn is not turn or self._runner is None:
            return False
        target = str(message_id or "").strip()
        if not target or not self._runner.discard_pending_follow_up(target):
            return False
        remaining: list[tuple[FollowUpTicket, InputReceipt, AstrMessageEvent]] = []
        for ticket, receipt, steer_event in self._steering:
            if (
                ticket.message_id == target
                and not ticket.committing
                and not ticket.consumed
            ):
                set_extra = getattr(steer_event, "set_extra", None)
                if callable(set_extra):
                    set_extra("_steer_discarded", True)
                receipt.resolve(True)
            else:
                remaining.append((ticket, receipt, steer_event))
        self._steering = remaining
        return True

    async def history(self) -> list[dict]:
        """Read the committed history owned by this session.

        Returns:
            Detached canonical model messages.
        """
        conversation = (
            await self.runtime.context.conversation_manager.db.get_conversation_by_id(
                self.id
            )
        )
        return (conversation.content or []) if conversation is not None else []
