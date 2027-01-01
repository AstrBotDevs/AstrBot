"""Resolve the computer and permissions for one native agent input."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from astrbot.core import logger
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import get_agent_permissions
from astrbot.core.computer import Computer, computer_client
from astrbot.core.computer.process_sandbox import (
    get_process_sandbox_status,
)
from astrbot.core.config.default import get_local_permission_defaults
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
    cfg = context.context.context.get_config(
        umo=context.context.event.unified_msg_origin
    )
    provider_settings = cfg.get("provider_settings", {})
    runtime = str(provider_settings.get("computer_use_runtime", "none"))
    return runtime == "local"


def _configured_local_policy(
    context: ContextWrapper[AstrAgentContext],
    *,
    role: Literal["member", "admin"] | None = None,
) -> LocalPermissionPolicy:
    """Resolve file permissions without probing or starting a process sandbox."""
    cfg = context.context.context.get_config(
        umo=context.context.event.unified_msg_origin
    )
    provider_settings = cfg.get("provider_settings", {})
    role = (
        "admin"
        if (role or get_agent_permissions(context).role) == "admin"
        else "member"
    )
    defaults = get_local_permission_defaults()[role]

    permissions = provider_settings.get("computer_use_local_permissions")
    role_policy = permissions.get(role) if isinstance(permissions, dict) else None
    if not isinstance(role_policy, dict):
        role_policy = {}
        if role == "member" and not isinstance(permissions, dict):
            defaults["allow_execution"] = not provider_settings.get(
                "computer_use_require_admin",
                True,
            )

    filesystem_scope = role_policy.get("filesystem_scope", defaults["filesystem_scope"])
    if filesystem_scope not in {"none", "workspace", "host"}:
        filesystem_scope = defaults["filesystem_scope"]
    allow_execution = (
        filesystem_scope != "none"
        and role_policy.get("allow_execution", defaults["allow_execution"]) is True
    )
    allow_network = (
        allow_execution
        and role_policy.get("allow_network", defaults["allow_network"]) is True
    )
    mode = role_policy.get("shell_command_mode", "blocklist")
    commands = []
    filter_error = None
    if mode in ("blocklist", "allowlist"):
        key = f"shell_command_{mode}"
        commands = role_policy.get(key, defaults[key])
        if not isinstance(commands, list) or not all(
            isinstance(item, str) and item.strip() for item in commands
        ):
            filter_error = f"{key}: expected a list of non-empty strings"
    elif mode != "none":
        filter_error = "shell_command_mode: expected blocklist, allowlist or none"
    if filter_error:
        logger.warning(
            "Invalid computer_use_local_permissions.%s.%s. Using the default shell blocklist.",
            role,
            filter_error,
        )
        mode = "blocklist"
        commands = defaults["shell_command_blocklist"]
    return LocalPermissionPolicy(
        allow_execution=allow_execution,
        allow_network=allow_network,
        filesystem_scope=filesystem_scope,
        shell_command_mode=mode,
        shell_commands=tuple(item.strip() for item in commands),
    )


def get_local_permission_policy(
    context: ContextWrapper[AstrAgentContext],
    *,
    role: Literal["member", "admin"] | None = None,
) -> LocalPermissionPolicy:
    """Resolve the Local permission policy for the caller's role.

    Args:
        context: Tool call context.
        role: Role policy to inspect, or None to use the caller's role.

    Returns:
        Normalized policy. If required isolation is unavailable, execution is
        disabled without widening file access or changing the saved policy.
        Unknown roles use the member policy.
    """
    policy = _configured_local_policy(context, role=role)
    if policy.requires_sandbox and is_local_runtime(context):
        sandbox = get_process_sandbox_status()
        if sandbox["status"] != "detected":
            role = (
                "admin"
                if (role or get_agent_permissions(context).role) == "admin"
                else "member"
            )
            backend = sandbox.get("backend") or "Local process isolation"
            reason = {
                "missing": f"{backend} is not installed",
                "unsupported": "Local process isolation is not supported on this platform",
                "unavailable": f"{backend} failed its startup probe",
            }.get(sandbox["status"], "Local process isolation is unavailable")
            if sandbox.get("error"):
                reason += f": {sandbox['error']}"
            if sandbox["status"] == "unsupported":
                recovery = "Run AstrBot in an environment that supports Local process isolation."
            elif sandbox["status"] == "missing" and backend == "bubblewrap":
                recovery = (
                    "Install bubblewrap on the AstrBot host, then restart AstrBot."
                )
            elif backend == "seatbelt":
                recovery = (
                    "Restore macOS Seatbelt (`sandbox-exec`) availability, "
                    "then restart AstrBot."
                )
            else:
                recovery = f"Fix the {backend} startup failure shown above, then restart AstrBot."
            permission_changes = []
            if policy.filesystem_scope != "host":
                permission_changes.append(
                    "set file access scope to `Entire environment`"
                )
            if not policy.allow_network:
                permission_changes.append(
                    "turn `Execute code` off and on again "
                    "(this also enables execution network access)"
                )
            return LocalPermissionPolicy(
                allow_execution=False,
                allow_network=False,
                filesystem_scope=policy.filesystem_scope,
                execution_disabled_reason=(
                    "The Agent Computer Use runtime is the local environment (`local`). "
                    f"The current user role is `{role}`; its configured Local permission "
                    "policy is: code execution enabled, execution network access "
                    f"{'enabled' if policy.allow_network else 'disabled'}, "
                    f"file access scope `{policy.filesystem_scope}`. "
                    "These restrictions require Local process isolation, "
                    f"but {reason}. Code execution is blocked. "
                    "Ask an AstrBot administrator to choose:\n"
                    f"1. Keep the configured restrictions: {recovery}\n"
                    "2. Allow execution without Local isolation: "
                    f"{' and '.join(permission_changes)} for this role in AstrBot "
                    "WebUI -> Config -> AI -> Capabilities -> Agent Computer Use -> "
                    "Local Permission Policies. (Warning: this permits code execution "
                    "with access to the entire environment and network, without isolation)."
                ),
            )
    return policy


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
    ):
        return (
            "error: Permission denied. Local computer tools are disabled for this "
            "user role. Enable Local computer access for this role in AstrBot "
            "WebUI -> Config -> AI -> Capabilities -> Agent Computer Use -> "
            "Local Permission Policies."
        )
    return None


def check_admin_permission(
    context: ContextWrapper[AstrAgentContext], operation_name: str
) -> str | None:
    cfg = context.context.context.get_config(
        umo=context.context.event.unified_msg_origin
    )
    provider_settings = cfg.get("provider_settings", {})
    require_admin = provider_settings.get("computer_use_require_admin", True)
    if require_admin and get_agent_permissions(context).role != "admin":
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
            "AstrBot WebUI -> Config -> AI -> Capabilities -> "
            "Agent Computer Use -> Local Permission Policies"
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
    event = context.context.event
    host = context.context.context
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

    @asynccontextmanager
    async def files() -> AsyncIterator[WorkspaceStorage]:
        computer = await bind_computer_for_context(context)
        async with computer.workspace.open_storage() as storage:
            yield storage

    async def acquire(operation: str) -> WorkspaceBinding:
        policy, error = check_local_execution_permission(context, operation)
        if error:
            raise PermissionError(error)
        computer = await bind_computer_for_context(context, local_policy=policy)
        if policy is None and (error := check_admin_permission(context, operation)):
            raise PermissionError(error)
        if computer.binding is None:
            raise PermissionError("Computer execution is disabled.")
        return computer.binding

    return Computer(Workspace(files), _acquire=acquire)
