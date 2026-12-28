"""Host authorization for agent inputs and legacy tool contexts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.astr_agent_context import AstrAgentContext
    from astrbot.core.platform.astr_message_event import AstrMessageEvent


class AgentRole(str, Enum):
    """The currently supported caller roles."""

    MEMBER = "member"
    ADMIN = "admin"


@dataclass(frozen=True)
class AgentPermissions:
    """Trusted authorization supplied for one input, never shared across callers."""

    role: AgentRole = AgentRole.MEMBER

    @classmethod
    def from_event(cls, event: AstrMessageEvent) -> AgentPermissions:
        """Capture the effective role without allowing an API-key privilege upgrade.

        Args:
            event: Event after Core has resolved caller permissions.

        Returns:
            An immutable authorization value for this input.
        """
        admin = (
            getattr(event, "role", "member") == "admin"
            and getattr(event, "get_extra", lambda key: None)(
                "_api_key_allow_admin_role"
            )
            is not False
        )
        return cls(AgentRole.ADMIN if admin else AgentRole.MEMBER)

    @property
    def is_admin(self) -> bool:
        """Whether this input is authorized as an AstrBot administrator."""
        return self.role == AgentRole.ADMIN


def get_agent_permissions(
    context: ContextWrapper[AstrAgentContext],
) -> AgentPermissions:
    """Resolve input authorization for native and legacy SDK tool contexts.

    Args:
        context: Tool ContextWrapper, with optional captured runtime permissions.

    Returns:
        Explicit input permissions, or the effective event role for legacy callers.
    """
    owner = context.context
    permissions = getattr(owner, "permissions", None)
    if isinstance(permissions, AgentPermissions):
        return permissions
    return AgentPermissions.from_event(owner.event)
