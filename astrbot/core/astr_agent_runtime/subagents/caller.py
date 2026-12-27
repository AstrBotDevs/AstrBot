"""Ownership and host services for a delegated input, separate from its runtime."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from astrbot.core.agent.runtime import AgentInput, AgentPermissions
from astrbot.core.agent_input import ChatTurnHost

if TYPE_CHECKING:
    from astrbot.core.agent.input import InputComponent
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.star.context import Context

    from .store import AgentScope


@dataclass
class AgentCaller:
    """Current owner, services, and permissions supplied to an agent runtime."""

    context: Context
    event: AstrMessageEvent
    scope: AgentScope
    tools: ToolSet
    agent_context: AstrAgentContext
    limits: dict = field(default_factory=dict)

    def build_input(
        self,
        content: list[InputComponent],
        permissions: AgentPermissions | None = None,
    ) -> AgentInput:
        """Attach the authorized caller capabilities to portable turn content.

        Args:
            content: Explicit task, follow-up, or result message.
            permissions: Captured task permissions, or None for the current caller.

        Returns:
            Runtime input without native caller or event references.
        """
        return AgentInput(
            sender_id=self.event.get_sender_id(),
            permissions=permissions
            or self.agent_context.permissions
            or AgentPermissions.from_event(self.event),
            content=content,
            plugin_tools=self.agent_context.plugin_tools,
            plugin_skills=self.agent_context.plugin_skills,
        )

    def owner_metadata(self) -> dict:
        """Snapshot only the information required for safe result wakeups.

        Returns:
            Serializable sender, group, plugin, and role information.
        """
        return {
            "sender_id": str(self.event.get_sender_id()),
            "sender_name": self.event.message_obj.sender.nickname,
            "group_id": self.event.get_group_id(),
            "plugins_name": copy.copy(self.event.plugins_name),
            "was_admin": (
                self.agent_context.permissions
                or AgentPermissions.from_event(self.event)
            ).is_admin,
        }


@dataclass(frozen=True, kw_only=True)
class DelegatedTurnHost(ChatTurnHost):
    """Host services and ownership for one accepted delegated turn."""

    caller: AgentCaller
    sequence: int = 1
