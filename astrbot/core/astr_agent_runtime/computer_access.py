"""Resolve the computer and permissions for one native agent input."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import get_agent_permissions
from astrbot.core.computer import Computer, computer_client
from astrbot.core.computer.policy import (
    configured_local_policy,
    execution_policy,
    sandbox_execution,
    workspace_access,
)
from astrbot.core.computer.process_sandbox import (
    get_process_sandbox_status,
)
from astrbot.core.execution_services import ExecutionContext
from astrbot.core.workspace import (
    LocalAccess,
    LocalPermissionPolicy,
    Workspace,
    WorkspaceBinding,
    WorkspaceStorage,
    bind_workspace,
    resolve_session_root,
)

if TYPE_CHECKING:
    from astrbot.core.computer.base import ComputerBooter
    from astrbot.core.star.context import Context

    from .context import AstrAgentContext

LOCAL_NETWORK_POLICY_NOTICE = (
    "Local execution policy: Network access is disabled for local Shell/Python execution. "
    "Do not retry the same network operation with another command, Python, "
    "HTTP/HTTPS, or disabled certificate verification; these do not change the policy. "
    "Local offline operations are still allowed."
)


async def get_booter(context: Context, session_id: str) -> ComputerBooter:
    """Provision agent skills once when the configured environment starts."""
    from astrbot.core.skills.sandbox_sync import sync_skills_to_sandbox

    return await computer_client.get_booter(
        context, session_id, initialize=sync_skills_to_sandbox
    )


async def workspace_root_for_context(
    context: ContextWrapper[AstrAgentContext],
) -> Path:
    """Resolve the workspace root for a tool call context.

    Args:
        context: Tool call context.

    Returns:
        Workspace root used as cwd.
    """
    umo = context.context.event.unified_msg_origin
    db = getattr(context.context.context, "_db", None)
    return await resolve_session_root(umo, db)


def is_local_runtime(context: ContextWrapper[AstrAgentContext]) -> bool:
    return _settings(context).get("computer_use_runtime") == "local"


def _settings(context: ContextWrapper[AstrAgentContext]) -> dict:
    execution = getattr(context.context, "execution", None)
    if isinstance(execution, ExecutionContext):
        return execution._authorization(context.context.event.unified_msg_origin)[0]
    return context.context.context.get_config(
        umo=context.context.event.unified_msg_origin
    ).get("provider_settings", {})


def _configured_local_policy(
    context: ContextWrapper[AstrAgentContext],
    *,
    role: Literal["member", "admin"] | None = None,
) -> LocalPermissionPolicy:
    return configured_local_policy(
        _settings(context), role or get_agent_permissions(context).role
    )


def get_local_permission_policy(
    context: ContextWrapper[AstrAgentContext],
    *,
    role: Literal["member", "admin"] | None = None,
) -> LocalPermissionPolicy:
    """Describe the effective Local policy for native tool diagnostics."""
    return execution_policy(
        _settings(context),
        role or get_agent_permissions(context).role,
        get_process_sandbox_status,
    )


def check_local_file_permission(
    context: ContextWrapper[AstrAgentContext],
) -> str | None:
    """Reject file tools when Local access is disabled for the caller's role.

    Args:
        context: Tool call context.

    Returns:
        A permission error, or None when the file tool may proceed.
    """
    if (
        is_local_runtime(context)
        and _configured_local_policy(context).filesystem_scope == "none"
        and workspace_access(_settings(context), get_agent_permissions(context).role)
        == "off"
    ):
        return (
            "error: Permission denied. Local computer tools are disabled for this "
            "user role. Enable Local computer access for this role in AstrBot "
            "WebUI -> Config -> AI -> Common Settings -> Agent Computer Use -> "
            "Workspace and execution permissions."
        )
    return None


def check_admin_permission(
    context: ContextWrapper[AstrAgentContext], operation_name: str
) -> str | None:
    require_admin = _settings(context).get("computer_use_require_admin", True)
    execution = getattr(context.context, "execution", None)
    permissions = (
        execution.permissions
        if isinstance(execution, ExecutionContext)
        else get_agent_permissions(context)
    )
    if require_admin and not permissions.is_admin:
        return (
            f"error: Permission denied. {operation_name} is only allowed for admin users. "
            "Tell user to add their user ID under `AstrBot WebUI -> Config -> "
            "Access Control -> Administrators -> Administrator IDs` in the "
            "profile used by this bot if they need this feature. "
            f"User's ID is: {context.context.event.get_sender_id()}. User's ID can be found by using /sid command."
        )
    return None


def check_local_execution_permission(
    context: ContextWrapper[AstrAgentContext],
    operation_name: str,
) -> tuple[LocalPermissionPolicy | None, str | None]:
    """Resolve whether an execution tool needs an operating-system sandbox.

    Args:
        context: Tool call context.
        operation_name: User-facing name included in permission errors.

    Returns:
        Resolved Local policy and an optional error. Non-Local runtimes return
        no policy because their existing administrator gate is unchanged.
    """
    if not is_local_runtime(context):
        return None, check_admin_permission(context, operation_name)
    policy = get_local_permission_policy(context)
    if not policy.allow_execution:
        if policy.execution_disabled_reason:
            return policy, (
                f"error: Local isolation unavailable. {operation_name} was blocked. "
                f"{policy.execution_disabled_reason}"
            )
        if policy.filesystem_scope == "none":
            return policy, check_local_file_permission(context)
        role = "admin" if get_agent_permissions(context).role == "admin" else "member"
        policy_location = (
            "AstrBot WebUI -> Config -> AI -> Common Settings -> "
            "Agent Computer Use -> Workspace and execution permissions"
        )
        instructions = (
            "Ask an AstrBot administrator to enable "
            f"`Execute code` for this role in {policy_location}."
        )
        if (
            role != "admin"
            and get_local_permission_policy(context, role="admin").allow_execution
        ):
            sender_id = context.context.event.get_sender_id()
            identity = (
                f" (the user id is: `{sender_id}`)"
                if sender_id
                else " (obtain the ID with /sid)"
            )
            instructions = (
                "Ask an AstrBot administrator to either:\n"
                f"1. Add this user's ID{identity} under AstrBot WebUI -> Config -> "
                "Access Control -> Administrators -> Administrator IDs.\n"
                f"2. Enable `Execute code` for members in {policy_location}."
            )
        return policy, (
            f"error: Permission denied. {operation_name} is disabled by the "
            f"Local permission policy for this user role ({role}). {instructions}"
        )
    if (
        policy.requires_sandbox
        and sys.platform == "win32"
        and policy.filesystem_scope == "host"
    ):
        return policy, (
            "error: Windows Local isolation supports workspace scope only. "
            "Host access with networking disabled is unavailable."
        )
    return policy, None


async def bind_computer_for_context(
    context: ContextWrapper[AstrAgentContext],
    *,
    local_policy: LocalPermissionPolicy | None = None,
) -> Computer:
    """Bind a caller's current file and execution view after tool authorization.

    Args:
        context: Agent invocation and identity.
        local_policy: Already checked execution policy for Local Shell/Python.

    Returns:
        A bound computer. File-only local access does not start a provider.
    """
    execution = getattr(context.context, "execution", None)
    if isinstance(execution, ExecutionContext):
        execution._authorization(context.context.event.unified_msg_origin)
        return await execution._files()
    event = context.context.event
    host = context.context.context
    settings = _settings(context)
    role = get_agent_permissions(context).role
    if settings.get("computer_use_runtime") == "none":
        if workspace_access(settings, role) == "off":
            raise PermissionError("Workspace access is disabled.")
        from astrbot.core.workspace import LocalWorkspaceStorage

        root = await workspace_root_for_context(context)
        return Computer(
            Workspace(
                LocalWorkspaceStorage(
                    root,
                    permission_check=lambda: (
                        workspace_access(_settings(context), role) != "off"
                    ),
                    write_check=lambda: (
                        workspace_access(_settings(context), role) == "read_write"
                    ),
                )
            )
        )
    umo = event.unified_msg_origin
    if not is_local_runtime(context):
        if local_policy is not None:
            raise PermissionError("Local execution settings changed.")
        settings = host.get_config(umo=umo).get("provider_settings", {})
        runtime = settings.get("computer_use_runtime")
        provider_name = settings.get("sandbox", {}).get("booter")
        provider = await get_booter(host, umo)
        current = host.get_config(umo=umo).get("provider_settings", {})
        if (
            event.unified_msg_origin != umo
            or current.get("computer_use_runtime") != runtime
            or current.get("sandbox", {}).get("booter") != provider_name
        ):
            raise PermissionError("Computer settings changed. Retry the operation.")
        return await bind_workspace(provider)

    if workspace_access(settings, role) == "off":
        raise PermissionError("Workspace access is disabled.")
    policy = local_policy or _configured_local_policy(context)
    if policy.filesystem_scope == "none":
        raise PermissionError("Local workspace access is disabled.")
    permissions = get_agent_permissions(context)
    is_admin = permissions.is_admin
    sender = permissions.resource_owner

    def unchanged() -> bool:
        return (
            event.unified_msg_origin == umo
            and is_local_runtime(context)
            and workspace_access(_settings(context), role) != "off"
            and get_agent_permissions(context) == permissions
            and _configured_local_policy(context) == policy
        )

    def still_authorized() -> bool:
        return unchanged() and (
            not is_admin or str(sender) in host.get_config(umo=umo).get("admins_id", [])
        )

    # Project lookup and provider acquisition can yield during a policy update.
    root = await workspace_root_for_context(context)
    if not unchanged():
        raise PermissionError(
            "Local workspace permissions changed. Retry the operation."
        )
    provider = None
    if local_policy is not None:
        provider = await get_booter(host, umo)
        if not unchanged():
            raise PermissionError(
                "Local execution permissions changed. Retry the operation."
            )
    access = LocalAccess(
        policy,
        umo,
        sender,
        is_admin,
        still_authorized,
        plugin_skills=getattr(context.context, "plugin_skills", None),
        write_check=lambda: workspace_access(_settings(context), role) == "read_write",
    )
    return await bind_workspace(provider, root=root, access=access)


def computer_for_context(context: ContextWrapper[AstrAgentContext]) -> Computer:
    """Create a computer for one input without opening files or booting a sandbox.

    Args:
        context: Agent invocation holding the current caller and authorization.

    Returns:
        A logical computer that resolves the workspace and execution policy
        separately on each operation.
    """

    execution = getattr(context.context, "execution", None)
    if isinstance(execution, ExecutionContext):
        execution._authorization(context.context.event.unified_msg_origin)
        return execution.computer

    @asynccontextmanager
    async def files() -> AsyncIterator[WorkspaceStorage]:
        computer = await bind_computer_for_context(context)
        async with computer.workspace.open_storage() as storage:
            yield storage

    async def acquire(operation: str, capability: str) -> WorkspaceBinding:
        policy, error = check_local_execution_permission(context, operation)
        if error:
            raise PermissionError(error)
        if (
            capability in {"python", "shell", "shell_session"}
            and policy is None
            and not sandbox_execution(
                _settings(context), get_agent_permissions(context).role
            )
        ):
            raise PermissionError(
                "Execution requires read-write workspace and sandbox execution permissions."
            )
        computer = await bind_computer_for_context(context, local_policy=policy)
        if policy is None and (error := check_admin_permission(context, operation)):
            raise PermissionError(error)
        if computer.binding is None:
            raise PermissionError("Computer execution is disabled.")
        return computer.binding

    return Computer(Workspace(files), _acquire=acquire)
