"""Effective permissions for a local workspace binding."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class LocalPermissionPolicy:
    """Resolved Local computer permissions for one caller.

    Args:
        allow_execution: Whether Shell and Python execution is allowed.
        allow_network: Whether the execution environment may use the network.
        filesystem_scope: Host or workspace access, or none to disable Local tools.
        execution_disabled_reason: Isolation failure that disabled execution, if any.
    """

    allow_execution: bool
    allow_network: bool
    filesystem_scope: Literal["none", "workspace", "host"]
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
    creator_id: str
    creator_is_admin: bool
    permission_check: Callable[[], bool]
