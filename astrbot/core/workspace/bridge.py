"""Bind storage to an existing Computer without taking ownership of its lifetime."""

from __future__ import annotations

from asyncio import Lock
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from .storage import ComputerWorkspaceStorage
from .workspace import Workspace

if TYPE_CHECKING:
    from astrbot.core.computer.base import ComputerBooter

    from .permissions import LocalAccess


class WorkspaceBridge(Protocol):
    """A planned attachment. Each instance belongs to one binding."""

    async def prepare(self, computer: ComputerBooter) -> str | None:
        """Return the execution directory, or None for the provider's default."""
        ...

    async def commit(self) -> None:
        """Persist declared outputs, raising on conflict or incomplete transfer."""
        ...

    async def release(self, *, discard: bool = False) -> None:
        """Release only resources owned by this attachment."""
        ...


@dataclass(frozen=True)
class SharedBridge:
    """Direct local access or a workspace already mounted by the provider.

    A provider's default directory is opaque to the host. Never pass a host
    path to a remote shell, even when the two machines use the same OS.
    """

    root: Path | None

    async def prepare(self, computer: ComputerBooter) -> str | None:
        """Use a resolved local directory or leave the remote cwd unchanged."""
        return str(self.root) if self.root is not None else None

    async def commit(self) -> None:
        """Writes are already visible through the same filesystem."""

    async def release(self, *, discard: bool = False) -> None:
        """Leave the directory, provider session and any persistent volume intact."""


@dataclass
class WorkspaceBinding:
    """A prepared attachment, independent of the Computer's lifetime."""

    provider: ComputerBooter
    bridge: WorkspaceBridge
    workdir: str | None
    local_access: LocalAccess | None = None
    lease: Lock | None = field(default=None, repr=False)
    released: bool = field(default=False, init=False)
    _sealed: bool = field(default=False, init=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)

    @property
    def staged(self) -> bool:
        """Return whether this binding owns a temporary working copy."""
        return self.lease is not None

    def supports(self, capability: str) -> bool:
        """Check provider capabilities, allowing providers without introspection."""
        capabilities = getattr(self.provider, "capabilities", None)
        return capabilities is None or capability in capabilities

    def provider_files(self) -> Workspace:
        """Expose the remote filesystem only while its binding is usable."""
        if self.local_access is not None:
            raise PermissionError("Local files require scoped workspace storage.")

        @asynccontextmanager
        async def resolve() -> AsyncIterator[ComputerWorkspaceStorage]:
            async with self.operation():
                if not self.supports("filesystem"):
                    raise RuntimeError("Computer does not support filesystem access.")
                yield ComputerWorkspaceStorage(self.provider.fs)

        return Workspace(resolve)

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[None]:
        """Prevent commit or cleanup while a file operation or command runs."""
        async with self._lock:
            if self.released or self._sealed:
                raise RuntimeError("Workspace binding is no longer writable.")
            yield

    async def commit(self) -> None:
        """Confirm persistence separately from command completion."""
        async with self._lock:
            if self.released:
                raise RuntimeError("Workspace binding has been released.")
            # A retry can fetch only the remaining outputs. Never let another
            # command overwrite the working copy once publication has started.
            if self.staged:
                self._sealed = True
            await self.bridge.commit()

    async def release(self, *, discard: bool = False) -> None:
        """Detach the workspace, keeping pending outputs unless explicitly discarded."""
        async with self._lock:
            if not self.released:
                await self.bridge.release(discard=discard)
                if self.lease is not None:
                    self.lease.release()
                self.released = True
