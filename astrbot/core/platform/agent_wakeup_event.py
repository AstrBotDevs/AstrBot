"""Events for programmatic main-agent wakeups targeting an existing session."""

from __future__ import annotations

import copy
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    streaming_response_event,
)
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.streaming import collect_stream

if TYPE_CHECKING:
    from mcp.types import CallToolResult

    from astrbot.core.agent.runtime import AgentSessionRef
    from astrbot.core.star.context import Context
    from astrbot.core.star.star import StarMetadata

WakeupSource = Literal["cron", "background_task", "plugin"]


@dataclass(frozen=True, slots=True)
class ContinuationOwner:
    """Pin a registration across reloads, including in-place instance replacement."""

    plugin: StarMetadata
    instance: object | None

    @property
    def active(self) -> bool:
        """Return whether this registration still belongs to the same live plugin."""
        from astrbot.core.star.star import star_map

        return (
            self.plugin.activated
            and (self.instance is not None or self.plugin.initialized)
            and self.plugin.module_path is not None
            and star_map.get(self.plugin.module_path) is self.plugin
            and self.plugin.star_cls is self.instance
        )


class AgentWakeupEvent(AstrMessageEvent):
    """Adapt a programmatic user turn to the existing message-event interface."""

    event_kind = "agent_wakeup"
    trace_name = "AgentWakeupEvent"

    def __init__(
        self,
        *,
        context: Context,
        session: MessageSession,
        platform_meta: PlatformMetadata,
        prompt: str,
        source: WakeupSource,
        source_id: str | None = None,
        role: str = "member",
        agent_session: AgentSessionRef | None = None,
        tool_result: tuple[str, CallToolResult] | None = None,
        source_event: AstrMessageEvent | None = None,
        targetless: bool = False,
    ) -> None:
        """Create a wakeup without changing the target session's identity.

        Args:
            context: Services used to deliver messages to the target session.
            session: Session whose current conversation will receive the turn.
            platform_meta: Target platform metadata, resolved before construction.
            prompt: Current user input, including any trigger instructions.
            source: Mechanism that triggered the turn, independent of its platform.
            source_id: Cron job ID, background task ID, or invoking plugin ID.
            role: Caller permission role already resolved by the framework.
            agent_session: Explicit runtime conversation, independent of UMO selection.
            tool_result: Tool name and typed output to prepare in the receiving runner.
            source_event: Original caller identity and restrictions for background work.
            targetless: Whether this wakeup runs in an internal session with no delivery adapter.

        Raises:
            ValueError: If the source or target platform identity is invalid.
        """
        if source not in ("cron", "background_task", "plugin"):
            raise ValueError(f"Unsupported agent wakeup source: {source!r}")
        if platform_meta.id != session.platform_id:
            raise ValueError("Wakeup platform metadata must match the target session.")
        self.source = source
        self.source_id = source_id
        self.agent_session = agent_session
        self.tool_result = tool_result
        self.targetless = targetless

        message = AstrBotMessage()
        message.type = session.message_type
        message.self_id = "astrbot"
        message.session_id = session.session_id
        message.message_id = uuid.uuid4().hex
        message.sender = MessageMember(user_id=session.session_id, nickname="System")
        if source_event is not None:
            message.sender = copy.copy(source_event.message_obj.sender)
            message.self_id = source_event.message_obj.self_id
            message.group = copy.copy(source_event.message_obj.group)
        message.message = [Plain(prompt)]
        message.message_str = prompt
        message.raw_message = prompt

        metadata: dict[str, str] = {"source": source}
        if source_id is not None:
            metadata["source_id"] = source_id
        super().__init__(
            prompt,
            message,
            platform_meta,
            session.session_id,
            event_metadata=metadata,
        )
        self.session = session
        self.context_obj = context
        self.role = role
        if source_event is not None:
            self.plugins_name = copy.copy(source_event.plugins_name)
            self.set_extra(
                "_api_key_allow_admin_role",
                source_event.get_extra("_api_key_allow_admin_role"),
            )
        self.is_at_or_wake_command = True
        self.is_wake = True
        # The supplied UMO is already the final target, including any isolation.
        self.set_extra("_session_resolved", True)
        self.set_extra("_role_resolved", True)
        self.set_extra("enable_streaming", False)

    async def react(self, emoji: str) -> None:
        """Ignore reactions: a wakeup has no inbound message to react to.

        The default implementation sends the emoji as a message, which marks
        the event as having sent and makes ProcessStage skip the agent turn.

        Args:
            emoji: Emoji the pre-ack path asked to react with.
        """
        return

    async def send(self, message: MessageChain) -> None:
        """Deliver through the target session and account only for successful sends.

        Args:
            message: Message chain to deliver.
        """
        if message is None or self.targetless:
            return
        # The outer event.send records delivery; suppress its nested public send.
        token = streaming_response_event.set(self)
        try:
            sent = await self.context_obj.send_message(self.session, message)
        finally:
            streaming_response_event.reset(token)
        if sent:
            await super().send(message)

    async def send_streaming(
        self, generator: AsyncGenerator[MessageChain], use_fallback: bool = False
    ) -> None:
        """Buffer streaming output and deliver it as one complete message.

        Args:
            generator: Stream of message chains to deliver.
            use_fallback: Compatibility argument; wakeups always buffer the stream.
        """
        message = await collect_stream(generator)
        if message is not None:
            await self.send(message)
