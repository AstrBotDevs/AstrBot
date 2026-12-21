"""File access for a single workspace, independent of execution."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from .storage import LocalWorkspaceStorage, WorkspaceStorage


class Workspace:
    """A file-only view over fixed storage or a caller-scoped storage resolver.

    Args:
        storage: Direct backend or an async resolver. A resolver is called on
            each operation so permission changes apply to retained handles.
    """

    def __init__(
        self,
        storage: WorkspaceStorage
        | Callable[[], AbstractAsyncContextManager[WorkspaceStorage]],
    ) -> None:
        self._storage = storage

    @classmethod
    def local(cls, root: Path) -> Workspace:
        """Open a directory for scoped file access without starting a provider."""
        return cls(LocalWorkspaceStorage(root))

    @asynccontextmanager
    async def open_storage(self) -> AsyncIterator[WorkspaceStorage]:
        """Keep storage authorization and the provider lease for one operation."""
        if callable(self._storage):
            async with self._storage() as storage:
                yield storage
        else:
            yield self._storage

    async def read(
        self, path: str, *, offset: int | None = None, limit: int | None = None
    ) -> str:
        """Read a window of text, starting at a zero-based line offset."""
        async with self.open_storage() as storage:
            return await storage.read(path, offset=offset, limit=limit)

    async def write(self, path: str, content: str) -> str:
        """Write UTF-8 text and return the resolved path."""
        async with self.open_storage() as storage:
            return await storage.write(path, content)

    async def edit(
        self, path: str, old: str, new: str, *, replace_all: bool = False
    ) -> int:
        """Replace literal text and return the number of replacements."""
        async with self.open_storage() as storage:
            return await storage.edit(path, old, new, replace_all=replace_all)

    async def search(
        self,
        pattern: str,
        path: str | None = None,
        *,
        glob: str | None = None,
        after_context: int | None = None,
        before_context: int | None = None,
    ) -> str:
        """Search accessible files, optionally including neighboring lines."""
        async with self.open_storage() as storage:
            return await storage.search(
                pattern,
                path,
                glob=glob,
                after_context=after_context,
                before_context=before_context,
            )
