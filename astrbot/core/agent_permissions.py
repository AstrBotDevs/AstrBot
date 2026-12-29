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


class PrincipalType(str, Enum):
    """Kinds of identities authorized to own Agent resources."""

    USER = "user"
    PLUGIN = "plugin"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class Principal:
    """Host-resolved identity, independent of the message that triggered a turn."""

    type: PrincipalType
    id: str

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("A principal requires a nonempty ID")
        object.__setattr__(self, "type", PrincipalType(self.type))


@dataclass(frozen=True)
class AgentPermissions:
    """Trusted authorization supplied for one input, never shared across callers."""

    role: AgentRole = AgentRole.MEMBER
    principal: Principal | None = None

    def __post_init__(self) -> None:
        if self.principal and self.principal.type == PrincipalType.PLUGIN:
            object.__setattr__(self, "role", AgentRole.MEMBER)

    @property
    def resource_owner(self) -> str | Principal | None:
        """Keep raw user IDs compatible with Shell and disjoint from non-user owners."""
        if self.principal and self.principal.type == PrincipalType.USER:
            return self.principal.id
        return self.principal

    @property
    def scope_principal(self) -> Principal | None:
        """Keep human turns shared within a conversation, isolating other owners."""
        if self.principal and self.principal.type != PrincipalType.USER:
            return self.principal
        return None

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
        principal = getattr(event, "agent_principal", None)
        if not isinstance(principal, Principal):
            sender = getattr(event, "get_sender_id", lambda: None)()
            principal = (
                Principal(PrincipalType.USER, sender)
                if isinstance(sender, str) and sender
                else None
            )
        return cls(AgentRole.ADMIN if admin else AgentRole.MEMBER, principal)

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
        if permissions.principal is None:
            # Legacy in-process callers can still supply only a role.
            principal = AgentPermissions.from_event(owner.event).principal
            return AgentPermissions(permissions.role, principal)
        return permissions
    return AgentPermissions.from_event(owner.event)
