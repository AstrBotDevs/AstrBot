"""Effective permissions for a local workspace binding."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from astrbot.core.config.default import DEFAULT_SHELL_BLOCKLIST

if TYPE_CHECKING:
    from astrbot.core.agent_permissions import Principal
    from astrbot.core.skills.skill_manager import SkillInfo


@dataclass(frozen=True)
class LocalPermissionPolicy:
    """Resolved Local computer permissions for one caller.

    Args:
        allow_execution: Whether Shell and Python execution is allowed.
        allow_network: Whether the execution environment may use the network.
        filesystem_scope: Host or workspace access, or none to disable Local tools.
        shell_command_mode: How to filter newly started Shell commands.
        shell_commands: The active role's blocklist or allowlist.
        execution_disabled_reason: Isolation failure that disabled execution, if any.
    """

    allow_execution: bool
    allow_network: bool
    filesystem_scope: Literal["none", "workspace", "host"]
    # List edits apply to new commands without invalidating existing sessions.
    shell_command_mode: str = field(default="blocklist", compare=False)
    shell_commands: tuple[str, ...] = field(
        default=tuple(DEFAULT_SHELL_BLOCKLIST), compare=False
    )
    execution_disabled_reason: str | None = None

    @property
    def requires_sandbox(self) -> bool:
        """Return whether execution needs operating-system isolation."""
        return self.allow_execution and (
            not self.allow_network or self.filesystem_scope != "host"
        )


@dataclass(frozen=True)
class LocalAccess:
    """Keep identity and permission revalidation scoped to a single caller."""

    policy: LocalPermissionPolicy
    owner_id: str
    creator_id: str | Principal | None
    creator_is_admin: bool
    permission_check: Callable[[], bool]
    plugin_skills: list[SkillInfo] | None = None
    write_check: Callable[[], bool] | None = None
    launch_check: Callable[[], bool] | None = None
