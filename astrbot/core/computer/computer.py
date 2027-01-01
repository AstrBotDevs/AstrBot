"""Caller-scoped access to a workspace and an optional execution provider."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .controls import Browser, Keyboard, Mouse, Screen

if TYPE_CHECKING:
    from astrbot.core.workspace import LocalAccess, Workspace, WorkspaceBinding


@dataclass(frozen=True)
class Computer:
    """Logical computer with independent storage and execution lifetimes.

    Args:
        workspace: Authoritative files, accessible even without execution.
        binding: Prepared attachment for a fixed execution environment.
        _acquire: Resolve an authorized binding for each context operation.
    """

    workspace: Workspace
    binding: WorkspaceBinding | None = None
    _acquire: Callable[[str], Awaitable[WorkspaceBinding]] | None = field(
        default=None, repr=False, kw_only=True
    )

    @property
    def fs(self) -> Workspace:
        """Return the execution filesystem, preserving all local access limits.

        Direct bindings share the workspace. For a transfer, provider paths
        belong to the sandbox and can differ from the persistent files.
        """
        if self.binding is not None and self.binding.staged:
            return self.binding.provider_files()
        return self.workspace

    @property
    def browser(self) -> Browser:
        """Access browser operations when the provider supports them."""
        return Browser(self)

    @property
    def screen(self) -> Screen:
        """Capture the provider's desktop."""
        return Screen(self)

    @property
    def mouse(self) -> Mouse:
        """Access the provider's pointing device."""
        return Mouse(self)

    @property
    def keyboard(self) -> Keyboard:
        """Access the provider's keyboard."""
        return Keyboard(self)

    async def _execution(self, operation: str, capability: str) -> WorkspaceBinding:
        binding = await self._acquire(operation) if self._acquire else self.binding
        if binding is None or binding.released:
            raise RuntimeError("Computer has no active execution binding.")
        if not binding.supports(capability):
            raise RuntimeError(f"Computer does not support {capability}.")
        if binding.staged and capability != "shell":
            raise RuntimeError(f"Cannot use {capability} in a transfer task directory.")
        return binding

    @staticmethod
    def _local_options(
        binding: WorkspaceBinding, access: LocalAccess
    ) -> dict[str, Any]:
        from astrbot.core.workspace.storage import (
            read_allowed_roots,
            write_allowed_roots,
        )

        policy = access.policy
        if not policy.allow_execution or policy.filesystem_scope == "none":
            raise PermissionError("Local execution is disabled.")
        if not binding.workdir:
            raise ValueError("Local execution requires a workspace directory.")
        root = Path(binding.workdir)
        root.mkdir(parents=True, exist_ok=True)
        options: dict[str, Any] = {
            "cwd": str(root),
            "sandboxed": policy.requires_sandbox,
            "allow_network": policy.allow_network,
            "filesystem_scope": policy.filesystem_scope,
        }
        if policy.filesystem_scope == "workspace":
            options["readable_roots"] = read_allowed_roots(root, access.plugin_skills)
            options["writable_roots"] = write_allowed_roots(
                root, include_installed_skills=access.creator_is_admin
            )
        return options

    async def exec(
        self,
        command: str,
        *,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
        background: bool = False,
        yield_time_ms: int = 10_000,
    ) -> dict[str, Any]:
        """Run a command in the bound directory, preserving provider session semantics.

        Args:
            command: Command for the provider's shell.
            env: Extra environment variables for this invocation.
            timeout: Hard timeout in seconds, subject to local isolation limits.
            background: Return without waiting for completion.
            yield_time_ms: Initial wait for a managed local session.

        Returns:
            Provider output, including any live session identifier.
        """
        from .providers.local import LocalShellComponent

        binding = await self._execution("Shell execution", "shell")
        if binding.staged:
            if background:
                raise ValueError("A transfer requires a foreground command.")
            async with binding.operation():
                return await binding.provider.shell.exec(
                    command,
                    cwd=binding.workdir,
                    background=False,
                    env=dict(env or {}),
                    timeout=timeout or 300,
                )
        shell = binding.provider.shell
        access = binding.local_access
        if access is None:
            if isinstance(shell, LocalShellComponent):
                raise PermissionError("Local shell requires a local execution policy.")
            return await shell.exec(
                command,
                cwd=binding.workdir,
                background=background,
                env=dict(env or {}),
                timeout=timeout or 300,
            )
        if not isinstance(shell, LocalShellComponent):
            raise RuntimeError("local shell component is unavailable.")
        if not access.creator_id:
            raise PermissionError("sender identity is unavailable.")
        return await shell.exec_managed(
            command,
            owner_id=access.owner_id,
            creator_id=access.creator_id,
            creator_is_admin=access.creator_is_admin,
            permission_check=access.permission_check,
            command_mode=access.policy.shell_command_mode,
            commands=access.policy.shell_commands,
            env=dict(env or {}),
            timeout=min(timeout or 300, 300)
            if access.policy.requires_sandbox
            else timeout,
            yield_time_ms=0 if background else yield_time_ms,
            **self._local_options(binding, access),
        )

    async def python(
        self, code: str, *, timeout: int = 30, silent: bool = False
    ) -> dict[str, Any]:
        """Run Python using the local policy or the provider's own kernel.

        Args:
            code: Source to execute.
            timeout: Effective tool timeout in seconds.
            silent: Whether to suppress output.

        Returns:
            The provider's Python result, including any rich output.
        """
        from .providers.local import LocalPythonComponent

        binding = await self._execution("Python execution", "python")
        component = binding.provider.python
        access = binding.local_access
        if access is None:
            if isinstance(component, LocalPythonComponent):
                raise PermissionError("Local Python requires a local execution policy.")
            return await component.exec(code, timeout=timeout, silent=silent)
        if not isinstance(component, LocalPythonComponent):
            raise RuntimeError("local Python component is unavailable.")
        return await component.exec(
            code,
            timeout=min(timeout, 300) if access.policy.requires_sandbox else timeout,
            silent=silent,
            **self._local_options(binding, access),
        )
