"""Choose an execution view without changing the authoritative workspace."""

from __future__ import annotations

from asyncio import AbstractEventLoop, Lock, get_running_loop
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from astrbot.core.computer import Computer
from astrbot.core.computer.base import HostComputer, session_capabilities

from .bridge import SharedBridge, WorkspaceBinding
from .storage import LocalWorkspaceStorage
from .transfer import TransferBridge
from .workspace import Workspace

if TYPE_CHECKING:
    from astrbot.core.computer.base import ComputerBooter

    from .permissions import LocalAccess


# A remote transfer can remain pending across a disconnect. Do not queue another
# job behind it indefinitely. Local edits remain possible and cause a conflict
# if the task later tries to overwrite a newer version.
_transfers: WeakValueDictionary[tuple[AbstractEventLoop, Path], Lock] = (
    WeakValueDictionary()
)


async def bind_workspace(
    computer: ComputerBooter | None,
    *,
    root: Path | None = None,
    access: LocalAccess | None = None,
) -> Computer:
    """Bind the same file view to file operations and command execution.

    Args:
        computer: Running environment, or None for files only.
        root: Host workspace directory for local execution only.
        access: Caller identity and local permission limits, required with root.

    Returns:
        A computer using a local directory or the provider's own workspace.

    Raises:
        PermissionError: The local policy does not match the execution environment.
        ValueError: A provider-owned workspace has no computer.
    """
    workspace = None
    if access is not None:
        if root is None or access.policy.filesystem_scope == "none":
            raise PermissionError("Local workspace access is disabled.")
        if computer is not None and not isinstance(computer, HostComputer):
            raise PermissionError("Cannot bind a host directory to a remote computer.")
        storage = LocalWorkspaceStorage(
            root,
            restricted=access.policy.filesystem_scope == "workspace",
            include_agent_roots=True,
            plugin_skills=access.plugin_skills,
            include_installed_skills=access.creator_is_admin,
            permission_check=access.permission_check,
            write_check=access.write_check,
        )
        workspace = Workspace(storage)
        if computer is None:
            return Computer(workspace)
        root = storage.root
    elif root is not None or isinstance(computer, HostComputer):
        raise PermissionError("Local workspace access requires an explicit policy.")
    if computer is None:
        raise ValueError("A provider workspace requires a computer.")
    bridge = SharedBridge(root)
    workdir = await bridge.prepare(computer)
    binding = WorkspaceBinding(computer, bridge, workdir, access)
    return Computer(workspace or binding.provider_files(), binding)


async def bind_transfer(
    workspace: Workspace,
    computer: ComputerBooter,
    *,
    inputs: tuple[str, ...],
    outputs: tuple[str, ...],
) -> Computer:
    """Stage selected files for a dedicated sandbox with a relative shell cwd.

    Args:
        workspace: Local view that retains ownership of project files.
        computer: Dedicated remote environment supporting isolated task directories.
        inputs: Explicitly approved workspace-relative files to send.
        outputs: Files to retrieve when the caller commits the binding.

    Returns:
        A computer using a remote working copy. Run foreground commands,
        commit, then release.
        Failed commits can be retried without rerunning the command.

    Raises:
        ValueError: The storage or execution environment is incompatible.
        RuntimeError: Another writable transfer is still active.
    """
    async with workspace.open_storage() as storage:
        if not isinstance(storage, LocalWorkspaceStorage):
            raise ValueError("Task transfer requires a local workspace.")
        root = storage.root
    capabilities = session_capabilities(computer)
    if isinstance(computer, HostComputer) or "workspace_transfer" not in capabilities:
        raise ValueError("Computer does not support isolated task transfers.")
    if not {"shell", "filesystem", "upload", "download"}.issubset(capabilities):
        raise ValueError("Task transfers require shell and filesystem capabilities.")
    plan = TransferBridge.plan(
        root, inputs=inputs, outputs=outputs, check_access=storage.check_access
    )
    lease = _transfers.setdefault((get_running_loop(), root), Lock())
    if lease.locked():
        raise RuntimeError("A workspace transfer is already active.")
    await lease.acquire()
    try:
        storage.check_access(write=bool(outputs))
        if not root.exists():
            storage.check_access(write=True)
            root.mkdir(parents=True, exist_ok=True)
        workdir = await plan.prepare(computer)
        binding = WorkspaceBinding(computer, plan, workdir, lease=lease)
        return Computer(workspace, binding)
    except BaseException:
        lease.release()
        raise
