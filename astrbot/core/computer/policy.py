"""Role policies shared by Core and every runtime."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from astrbot.core import logger
from astrbot.core.config.default import get_local_permission_defaults
from astrbot.core.workspace.permissions import LocalPermissionPolicy

from .process_sandbox import get_process_sandbox_status

WorkspaceAccess = Literal["off", "read_only", "read_write"]


def workspace_access(settings: dict, role: str) -> WorkspaceAccess:
    """Read the workspace grant, preserving only existing Local access on upgrade."""
    roles = settings.get("computer_use_local_permissions", {})
    policy = roles.get(role, {}) if isinstance(roles, dict) else {}
    if not isinstance(policy, dict):
        return "off"
    if (
        "workspace_access" not in policy
        and settings.get("computer_use_runtime") == "local"
    ):
        return (
            "read_write"
            if policy.get("filesystem_scope", "workspace") in ("host", "workspace")
            else "off"
        )
    mode = policy.get("workspace_access")
    return mode if mode in ("read_write", "read_only") else "off"


def sandbox_execution(settings: dict, role: str) -> bool:
    """Require independent workspace and execution grants even without a mount."""
    return (
        workspace_access(settings, role) == "read_write"
        and settings["computer_use_local_permissions"][role].get(
            "allow_sandbox_execution"
        )
        is True
        and (role == "admin" or not settings.get("computer_use_require_admin", True))
    )


def configured_local_policy(
    provider_settings: dict, role: str
) -> LocalPermissionPolicy:
    """Resolve file and execution limits without starting a process sandbox."""
    role = "admin" if role == "admin" else "member"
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

    if "workspace_access" in role_policy:
        # A workspace grant alone can never grant code or network access.
        defaults["allow_execution"] = defaults["allow_network"] = False
    filesystem_scope = role_policy.get("filesystem_scope", defaults["filesystem_scope"])
    if filesystem_scope not in {"none", "workspace", "host"}:
        filesystem_scope = defaults["filesystem_scope"]
    allow_execution = (
        filesystem_scope != "none"
        and workspace_access(provider_settings, role) == "read_write"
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


def execution_policy(
    settings: dict, role: str, probe: Callable = get_process_sandbox_status
) -> LocalPermissionPolicy:
    """Apply platform isolation limits to the configured Local policy."""
    role = "admin" if role == "admin" else "member"
    policy = configured_local_policy(settings, role)
    if policy.requires_sandbox and settings.get("computer_use_runtime") == "local":
        sandbox = probe()
        if sandbox["status"] != "detected":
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
                    "WebUI -> Config -> AI -> Common Settings -> Agent Computer Use -> "
                    "Workspace and execution permissions. (Warning: this permits code execution "
                    "with access to the entire environment and network, without isolation)."
                ),
            )
    return policy
