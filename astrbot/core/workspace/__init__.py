"""Workspace file access, execution bindings and session/project resolution.

Use `Workspace.local(root)` for project files without an execution environment.
`bind_workspace` selects a direct local directory with a caller policy, or a
running provider's own filesystem and working directory. Neither operation
copies files between machines.

For a trusted, dedicated remote task, pass the local workspace to
`bind_transfer` with explicit inputs and outputs. The returned computer's
`workspace` sees the authoritative files. `computer.exec` uses the remote
copy and `computer.fs` provides the execution environment's filesystem.
After foreground commands finish, call `computer.binding.commit()` and then
`computer.binding.release()`. Keep the binding for retries on a transfer error or
explicitly abandon pending outputs with `computer.binding.release(discard=True)`.
Computer startup, shutdown and volume deletion remain the provider's concern.
"""

from .bridge import WorkspaceBinding, WorkspaceBridge
from .manager import bind_transfer, bind_workspace
from .permissions import LocalAccess, LocalPermissionPolicy
from .resolver import (
    API_KEY_USERNAME_PREFIX,
    WORKSPACE_TYPE_CUSTOM,
    WORKSPACE_TYPE_PROJECT,
    WORKSPACE_TYPE_SESSION,
    WORKSPACE_TYPES,
    default_workspace_root,
    normalize_project_workspace_type,
    normalize_umo_for_workspace,
    normalize_workspace_path,
    parse_webchat_umo,
    project_workspace_root,
    resolve_project_workspace_root,
    resolve_session_root,
    resolve_workspace_root_for_umo,
    workspace_path_to_root,
)
from .storage import LocalWorkspaceStorage, WorkspaceStorage
from .workspace import Workspace

__all__ = [
    "API_KEY_USERNAME_PREFIX",
    "WORKSPACE_TYPES",
    "WORKSPACE_TYPE_CUSTOM",
    "WORKSPACE_TYPE_PROJECT",
    "WORKSPACE_TYPE_SESSION",
    "LocalAccess",
    "LocalPermissionPolicy",
    "LocalWorkspaceStorage",
    "Workspace",
    "WorkspaceBinding",
    "WorkspaceBridge",
    "WorkspaceStorage",
    "bind_transfer",
    "bind_workspace",
    "default_workspace_root",
    "normalize_project_workspace_type",
    "normalize_umo_for_workspace",
    "normalize_workspace_path",
    "parse_webchat_umo",
    "project_workspace_root",
    "resolve_project_workspace_root",
    "resolve_session_root",
    "resolve_workspace_root_for_umo",
    "workspace_path_to_root",
]
