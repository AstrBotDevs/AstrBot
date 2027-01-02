from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
    from astrbot.core.workspace import LocalAccess

from .components import (
    BrowserComponent,
    FileSystemComponent,
    GUIComponent,
    PythonComponent,
    ShellComponent,
)


class ComputerBooter:
    provider_name: ClassVar[str]

    # Services implemented by the adapter independently of the guest profile.
    services: frozenset[str] = frozenset()

    @property
    def fs(self) -> FileSystemComponent:
        raise NotImplementedError("FileSystemComponent is unavailable.")

    @property
    def python(self) -> PythonComponent:
        raise NotImplementedError("PythonComponent is unavailable.")

    @property
    def shell(self) -> ShellComponent:
        raise NotImplementedError("ShellComponent is unavailable.")

    @property
    def capabilities(self) -> tuple[str, ...] | None:
        """Sandbox capabilities (e.g. ('python', 'shell', 'filesystem', 'browser')).

        None indicates an unknown profile. Running adapters must declare the
        operations they provide. Unknown capabilities never grant access.
        """
        return None

    @property
    def browser(self) -> BrowserComponent | None:
        return None

    @property
    def gui(self) -> GUIComponent | None:
        return None

    async def boot(self, session_id: str) -> None:
        raise NotImplementedError("Provider must implement boot().")

    async def shutdown(self) -> None:
        """Shut down the computer sandbox.

        Use discard when temporary execution state may also be removed.
        """
        ...

    async def upload_file(self, path: str, file_name: str) -> dict:
        """Upload file to the computer.

        Should return a dict with `success` (bool) and `file_path` (str) keys.
        """
        raise NotImplementedError("File upload is unavailable.")

    async def download_file(self, remote_path: str, local_path: str) -> None:
        """Download file from the computer."""
        raise NotImplementedError("File download is unavailable.")

    async def available(self) -> bool:
        """Check if the computer is available."""
        raise NotImplementedError("Session health checks are unavailable.")

    async def discard(self) -> None:
        """Reclaim a failed or stale environment without deleting persisted files."""
        await self.shutdown()

    async def get_workspace_status(self, session_id: str) -> dict[str, Any]:
        """Return optional session status metadata.

        Args:
            session_id: Session UMO identifier.

        Returns:
            Metadata dict with optional ``profile``, ``sandbox_id``, and ``workspace_id`` keys.
        """
        _ = session_id
        return {}

    async def reset_workspace(self, session_id: str) -> str | None:
        """Delete any persisted workspace for *session_id*.

        Args:
            session_id: Session UMO identifier.

        Returns:
            Removed workspace identifier if one existed, otherwise ``None``.
        """
        _ = session_id
        return None


def session_capabilities(provider: ComputerBooter) -> frozenset[str]:
    """Return only operations declared by a running environment and its adapter."""
    profile = getattr(provider, "capabilities", None) or ()
    return frozenset(profile).union(getattr(provider, "services", ()))


class Execution(Protocol):
    """An execution view bound to one caller and working directory."""

    async def exec(
        self,
        command: str,
        *,
        env: dict[str, str],
        timeout: int | None,
        background: bool,
        yield_time_ms: int,
    ) -> dict[str, Any]: ...

    async def python(
        self, code: str, *, timeout: int, silent: bool
    ) -> dict[str, Any]: ...


class HostComputer(ComputerBooter, ABC):
    """Trusted adapter that enforces host policy. Never inferred from a capability string."""

    async def retire_invalid_sessions(self) -> None:
        """Detach revoked processes when the host provides managed sessions."""

    async def release_owner(self, owner_id: str) -> None:
        """Release managed processes for one runtime and message origin."""

    @abstractmethod
    def bind_execution(self, workdir: str, access: LocalAccess) -> Execution:
        """Apply the caller's host policy without mutating the shared provider."""


class HostComponent:
    """Mark host components that must never run via unscoped sandbox execution."""


@dataclass(frozen=True)
class SandboxExecution:
    """Run operations inside a provider-owned directory."""

    provider: ComputerBooter
    workdir: str | None

    async def exec(
        self,
        command: str,
        *,
        env: dict[str, str],
        timeout: int | None,
        background: bool,
        yield_time_ms: int,
    ) -> dict[str, Any]:
        """Use the sandbox shell with provider-relative paths."""
        shell = self.provider.shell
        if isinstance(shell, HostComponent):
            raise PermissionError("A host shell requires a host execution policy.")
        options: dict[str, Any] = {}
        if "shell_session" in session_capabilities(self.provider):
            options["yield_time_ms"] = yield_time_ms
        return await shell.exec(
            command,
            cwd=self.workdir,
            background=background,
            env=env,
            timeout=timeout or 300,
            **options,
        )

    async def python(self, code: str, *, timeout: int, silent: bool) -> dict[str, Any]:
        """Use the provider's Python environment."""
        component = self.provider.python
        if isinstance(component, HostComponent):
            raise PermissionError("Host Python requires a host execution policy.")
        return await component.exec(code, timeout=timeout, silent=silent)
