"""Commit history for the native agent runtime."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.cas_store import offload_messages_for_history
from astrbot.core.agent.message import (
    Message,
    dump_messages,
)
from astrbot.core.agent.response import AgentStats
from astrbot.core.provider.entities import LLMResponse, ProviderRequest

if TYPE_CHECKING:
    from astrbot.core.agent.conversation_events import ConversationEventWriter


class ConversationHistoryObserver:
    """Adapt mutable host context to staged events at plugin boundaries."""

    def __init__(
        self, writer: ConversationEventWriter, request: ProviderRequest | None = None
    ):
        """Bind one execution's persistence and its legacy request context.

        Args:
            writer: Revision-bound event writer owned by the host.
            request: Request used before a native runtime context is available.
        """
        self.writer = writer
        self.request = request
        self.runtime_context = None

    def __call__(self, origin: str) -> None:
        """Stage context changes without exposing host objects to persistence.

        Args:
            origin: Attribution for changes observed at this boundary.
        """
        if self.writer.closed:
            return
        if self.runtime_context is not None:
            messages = self.runtime_context.messages
            body = (
                messages[1:] if messages and messages[0].role == "system" else messages
            )
            history = dump_messages(
                [message for message in body if not message._no_save],
                include_temporary=True,
                include_cas_source=True,
            )
        elif self.request is not None and self.request.conversation is not None:
            history = [
                message
                for message in self.request.contexts
                if not (isinstance(message, dict) and message.get("_no_save"))
            ]
        else:
            return
        self.writer.stage_history(history, origin=origin)


async def save_agent_history(
    *,
    req: ProviderRequest,
    llm_response: LLMResponse | None,
    all_messages: list[Message],
    runner_stats: AgentStats | None,
    commit: Callable[[list[dict], int | None], Awaitable[None]],
    user_aborted: bool = False,
    writer: ConversationEventWriter | None = None,
) -> bool:
    """Commit native history after a settled or user-aborted execution.

    Args:
        req: Prepared native request with its bound conversation.
        llm_response: Final native response, when one exists.
        all_messages: Runner-owned messages, inspected only inside the runtime.
        runner_stats: Execution statistics used for token accounting.
        commit: Storage writer for this session's canonical history.
        user_aborted: Whether partial output belongs to an explicit cancellation.
        writer: Revision-bound writer for event-backed history.

    Returns:
        Whether history was successfully committed.
    """
    if not req or not req.conversation:
        return False

    messages_to_save: list[Message] = []
    skipped_initial_system = False
    for message in all_messages:
        if message.role == "system" and not skipped_initial_system:
            skipped_initial_system = True
            continue
        if message._no_save:
            continue
        messages_to_save.append(message)

    message_to_save = offload_messages_for_history(
        dump_messages(
            messages_to_save,
            include_temporary=False,
            include_cas_source=True,
        )
    )
    if not user_aborted and (llm_response is None or llm_response.role != "assistant"):
        if writer is not None and writer.turn_id:
            await writer.save_history(message_to_save)
            return True
        if llm_response is None and req.tool_calls_result:
            token_usage = req.conversation.token_usage
            await commit(message_to_save, token_usage)
            return True
        return False

    if llm_response and llm_response.role != "assistant":
        if not user_aborted:
            return False
        llm_response = LLMResponse(
            role="assistant",
            completion_text=llm_response.completion_text or "",
        )
    elif llm_response is None:
        llm_response = LLMResponse(role="assistant", completion_text="")

    has_result_content = bool(
        llm_response.result_chain
        and llm_response.result_chain.get_plain_text(with_other_comps_mark=True)
    )
    if (
        not llm_response.completion_text
        and not has_result_content
        and not req.tool_calls_result
        and not user_aborted
    ):
        logger.debug("The LLM response is empty; not saving a record.")
        return False

    token_usage = None
    if runner_stats:
        token_usage = llm_response.context_token_usage
        if token_usage is None and llm_response.usage:
            token_usage = llm_response.usage.total

    if writer is None:
        await commit(message_to_save, token_usage)
    else:
        await writer.save_history(message_to_save, token_usage=token_usage)
    return True
