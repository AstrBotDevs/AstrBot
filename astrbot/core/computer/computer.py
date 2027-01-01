"""Caller-scoped access to a workspace and an optional execution provider."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .controls import Browser, Keyboard, Mouse, Screen

if TYPE_CHECKING:
    from astrbot.core.workspace import Workspace, WorkspaceBinding

    from .components.shell import ShellSessions
    from .components.skills import SkillLifecycle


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

    async def upload_file(self, local_path: str, remote_path: str) -> dict[str, Any]:
        """Transfer a caller-approved file to a sandbox with upload support."""
        binding = await self._execution("File upload/download", "upload")
        if binding.local_access is not None or not binding.supports("filesystem"):
            raise PermissionError("File upload requires a sandbox filesystem.")
        return await binding.provider.upload_file(local_path, remote_path)

    async def download_file(self, remote_path: str, local_path: str) -> None:
        """Copy a sandbox file to an approved host destination."""
        binding = await self._execution("File upload/download", "download")
        if binding.local_access is not None or not binding.supports("filesystem"):
            raise PermissionError("File download requires a sandbox filesystem.")
        await binding.provider.download_file(remote_path, local_path)

    async def sandbox_sessions(self) -> ShellSessions:
        """Resolve managed sessions after checking the caller and current provider."""
        from .components.shell import ShellSessions

        binding = await self._execution("Shell session management", "shell_session")
        if (
            binding.local_access is not None
            or not binding.supports("shell")
            or not isinstance(binding.provider.shell, ShellSessions)
        ):
            raise RuntimeError("Shell sessions are unavailable.")
        return binding.provider.shell

    async def skill_lifecycle(self) -> SkillLifecycle:
        """Resolve the current caller's skill authoring service for one operation."""
        binding = await self._execution(
            "Using skill lifecycle tools", "skill_lifecycle"
        )
        service = binding.provider.skill_lifecycle
        if service is None:
            raise RuntimeError("Skill lifecycle operations are unavailable.")
        return service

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
        binding = await self._execution("Shell execution", "shell")
        if binding.staged and background:
            raise ValueError("A transfer requires a foreground command.")
        async with binding.operation() if binding.staged else nullcontext():
            return await binding.execution.exec(
                command,
                env=dict(env or {}),
                timeout=timeout,
                background=background,
                yield_time_ms=yield_time_ms,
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
        binding = await self._execution("Python execution", "python")
        return await binding.execution.python(code, timeout=timeout, silent=silent)
