"""Events for programmatic agent turns, with or without a chat target."""

from __future__ import annotations

import copy
import uuid
from collections.abc import AsyncGenerator, Sequence
from typing import TYPE_CHECKING, Literal

from astrbot.core.agent.input import ImageInput, InputComponent, PlainInput
from astrbot.core.message.components import File, Image, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import (
    AstrMessageEvent,
    streaming_response_event,
)
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata

if TYPE_CHECKING:
    from mcp.types import CallToolResult

    from astrbot.core.agent.runtime import AgentSessionRef, Principal
    from astrbot.core.star.context import Context

WakeupSource = Literal["cron", "background_task", "plugin"]


class AgentWakeupEvent(AstrMessageEvent):
    """Adapt a programmatic user turn to the existing message-event interface."""

    event_kind = "agent_wakeup"
    trace_name = "AgentWakeupEvent"

    def __init__(
        self,
        *,
        context: Context,
        session: MessageSession | None,
        platform_meta: PlatformMetadata | None,
        prompt: str,
        source: WakeupSource,
        source_id: str | None = None,
        role: str = "member",
        principal: Principal | None = None,
        agent_session: AgentSessionRef | None = None,
        tool_result: tuple[str, CallToolResult] | None = None,
        source_event: AstrMessageEvent | None = None,
        targetless: bool = False,
    ) -> None:
        """Create a wakeup without changing the target session's identity.

        Args:
            context: Services used to deliver messages to the target session.
            session: Target chat session, absent for independent plugin agents.
            platform_meta: Metadata for the target session, if present.
            prompt: Current user input, including any trigger instructions.
            source: Mechanism that triggered the turn, independent of its platform.
            source_id: Cron job ID, background task ID, or invoking plugin ID.
            role: Caller permission role already resolved by the framework.
            principal: Host-resolved owner of resources used during this wakeup.
            agent_session: Explicit runtime conversation, independent of UMO selection.
            tool_result: Tool name and typed output to prepare in the receiving runner.
            source_event: Original caller identity and restrictions for background work.
            targetless: Whether this wakeup runs in an internal session with no delivery adapter.

        Raises:
            ValueError: If the source or target platform identity is invalid.
        """
        if source not in ("cron", "background_task", "plugin"):
            raise ValueError(f"Unsupported agent wakeup source: {source!r}")
        if session is None:
            if (
                not targetless
                or source != "plugin"
                or agent_session is None
                or platform_meta is not None
                or source_event is not None
            ):
                raise ValueError(
                    "Only independent plugin agents can omit a chat target."
                )
        elif platform_meta is None or platform_meta.id != session.platform_id:
            raise ValueError("Wakeup platform metadata must match the target session.")
        self.source = source
        self.source_id = source_id
        self.agent_principal = principal
        if principal is None and source_event is not None:
            self.agent_principal = getattr(source_event, "agent_principal", None)
        self.agent_session = agent_session
        self.tool_result = tool_result
        self.targetless = targetless

        message = AstrBotMessage()
        message.type = session.message_type if session else MessageType.OTHER_MESSAGE
        message.self_id = "astrbot"
        message.session_id = session.session_id if session else ""
        message.message_id = uuid.uuid4().hex
        message.sender = MessageMember(user_id=message.session_id, nickname="System")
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
            message.session_id,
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
        # Wakeups must never infer a new target from the caller.
        self.set_extra("_session_resolved", True)
        self.set_extra("_role_resolved", True)
        self.set_extra("enable_streaming", False)

    def set_input_components(self, content: Sequence[InputComponent]) -> None:
        """Expose the ordered programmatic input as typed message components.

        Args:
            content: Validated text, image, and file inputs owned by the Host.
        """
        self.message_obj.message = []
        for part in content:
            if isinstance(part, PlainInput):
                self.message_obj.message.append(Plain(part.text))
            elif isinstance(part, ImageInput):
                self.message_obj.message.append(
                    Image.fromFileSystem(part.path)
                    if part.path is not None
                    else Image.fromURL(part.source)
                )
            else:
                self.message_obj.message.append(
                    File(
                        name=part.text or "attachment",
                        file=part.path or "",
                        url=part.url or "",
                    )
                )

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
        buffer: MessageChain | None = None
        async for chain in generator:
            if not chain.chain:
                continue
            if buffer is None:
                buffer = chain
            else:
                buffer.chain.extend(chain.chain)
        if buffer is not None:
            buffer.squash_plain()
            await self.send(buffer)
