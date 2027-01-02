"""Scoped file access for local workspaces and provider-owned filesystems."""

from __future__ import annotations

import os
import stat
from asyncio import (
    AbstractEventLoop,
    CancelledError,
    Lock,
    create_task,
    get_running_loop,
    shield,
    to_thread,
)
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Protocol
from weakref import WeakValueDictionary

from astrbot.core.computer.components import FileSystemComponent
from astrbot.core.computer.file_read_utils import (
    detect_text_encoding,
    read_local_text_range_sync,
)
from astrbot.core.computer.local_file_security import open_file_in_allowed_roots
from astrbot.core.computer.process_sandbox import get_process_sandbox_status
from astrbot.core.skills.skill_manager import SkillInfo, iter_plugin_skill_roots
from astrbot.core.utils.astrbot_path import (
    get_astrbot_builtin_plugin_path,
    get_astrbot_plugin_path,
    get_astrbot_skills_path,
    get_astrbot_system_tmp_path,
    get_astrbot_temp_path,
)

_write_locks: WeakValueDictionary[tuple[AbstractEventLoop, Path], Lock] = (
    WeakValueDictionary()
)


async def complete_file_io[T](operation: Coroutine[Any, Any, T]) -> T:
    """Keep locks and checked descriptors alive until a file operation exits.

    Cancelling an asyncio waiter does not stop a worker thread. Defer cancellation
    of the caller until the worker can no longer use its descriptors or paths.

    Args:
        operation: Local file operation about to enter a worker thread.

    Returns:
        The operation's result if the caller was not cancelled.
    """
    worker = create_task(operation)
    cancellation = None
    while not worker.done():
        try:
            await shield(worker)
        except CancelledError as exc:
            cancellation = exc
    result = worker.result()
    if cancellation is not None:
        raise cancellation
    return result


def workspace_write_lock(root: Path) -> Lock:
    """Serialize local edits and transfer commits in the same event loop.

    Args:
        root: Workspace directory, shared by all sessions using a project.

    Returns:
        The in-process lock for this directory. It is discarded after its last
        user releases the reference.
    """
    key = (get_running_loop(), root.resolve(strict=False))
    return _write_locks.setdefault(key, Lock())


class WorkspaceStorage(Protocol):
    """File operations shared by the caller's workspace and its execution view."""

    def resolve(self, path: str, *, write: bool = False) -> str:
        """Resolve a path in the storage namespace and check its scope."""
        ...

    async def read(
        self, path: str, *, offset: int | None = None, limit: int | None = None
    ) -> str:
        """Read text from a zero-based line offset."""
        ...

    async def write(self, path: str, content: str) -> str:
        """Write UTF-8 text and return the resolved path."""
        ...

    async def edit(
        self, path: str, old: str, new: str, *, replace_all: bool = False
    ) -> int:
        """Replace literal text and return the number of replacements."""
        ...

    async def search(
        self,
        pattern: str,
        path: str | None = None,
        *,
        glob: str | None = None,
        after_context: int | None = None,
        before_context: int | None = None,
    ) -> str:
        """Search the selected file or directory in the current access scope."""
        ...


def read_allowed_roots(
    root: Path, plugin_skills: list[SkillInfo] | None = None
) -> tuple[Path, ...]:
    """Resolve readable directories without granting access to SDK cache parents.

    Args:
        root: Local session or project directory.
        plugin_skills: Session-authorized contributions, or None for legacy callers.

    Returns:
        Readable roots for file tools and sandboxed local execution.
    """
    skill_roots = [
        directory.resolve(strict=False)
        for _, _, directory in iter_plugin_skill_roots(
            Path(get_astrbot_plugin_path()), plugin_skills
        )
    ]
    builtin = Path(get_astrbot_builtin_plugin_path())
    if builtin.is_dir():
        skill_roots.extend(
            (plugin / "skills").resolve(strict=False)
            for plugin in builtin.iterdir()
            if plugin.is_dir() and (plugin / "skills").is_dir()
        )
    return (
        Path(get_astrbot_skills_path()).resolve(strict=False),
        *skill_roots,
        *write_allowed_roots(root),
    )


def write_allowed_roots(
    root: Path, *, include_installed_skills: bool = False
) -> tuple[Path, ...]:
    """Return agent-writable directories, including installed Skills for admins."""
    roots = (
        root,
        Path(get_astrbot_system_tmp_path()).resolve(strict=False),
        Path(get_astrbot_temp_path()).resolve(strict=False),
    )
    if include_installed_skills:
        return (Path(get_astrbot_skills_path()).resolve(strict=False), *roots)
    return roots


def _check_result(result: dict[str, Any], operation: str) -> None:
    if not result.get("success"):
        detail = str(result.get("error") or "").strip()
        raise OSError(detail or f"unknown filesystem {operation} error")


class _ComponentStorage:
    """Shared operations over a filesystem component without owning its lifecycle."""

    def __init__(
        self,
        component: FileSystemComponent,
        *,
        validate: Callable[[], None] | None = None,
        validate_search: Callable[[], None] | None = None,
    ) -> None:
        self._component = component
        self._validate = validate
        self._validate_search = validate_search

    def resolve(self, path: str, *, write: bool = False) -> str:
        """Keep remote absolute paths, separators and relative paths intact."""
        if self._validate:
            self._validate()
        path = path.strip()
        if not path:
            raise ValueError("`path` must be a non-empty string.")
        return path

    @contextmanager
    def _open(
        self, path: str, access: Literal["read", "write", "edit"]
    ) -> Iterator[tuple[str, int | None]]:
        yield self.resolve(path, write=access != "read"), None

    async def write(self, path: str, content: str) -> str:
        """Write UTF-8 text within this storage's permitted scope."""
        with self._open(path, "write") as (target, fd):
            options: dict[str, Any] = {} if fd is None else {"file_descriptor": fd}
            result = await self._component.write_file(
                path=target, content=content, mode="w", encoding="utf-8", **options
            )
        _check_result(result, "write")
        return target

    async def edit(
        self, path: str, old: str, new: str, *, replace_all: bool = False
    ) -> int:
        """Replace literal text, returning zero when there is no match."""
        with self._open(path, "edit") as (target, fd):
            options: dict[str, Any] = {} if fd is None else {"file_descriptor": fd}
            result = await self._component.edit_file(
                path=target,
                old_string=old,
                new_string=new,
                replace_all=replace_all,
                encoding="utf-8",
                **options,
            )
        if not result.get("success") and result.get("replacements") == 0:
            return 0
        _check_result(result, "edit")
        return int(result.get("replacements") or 0)

    def _search_targets(self, path: str | None) -> Iterator[tuple[str, str | None]]:
        yield self.resolve(path if path and path.strip() else "."), None

    async def search(
        self,
        pattern: str,
        path: str | None = None,
        *,
        glob: str | None = None,
        after_context: int | None = None,
        before_context: int | None = None,
    ) -> str:
        """Search each permitted root, applying process isolation when available."""
        if self._validate_search:
            self._validate_search()
        contents = []
        for target, sandbox_root in self._search_targets(path):
            options: dict[str, Any] = {}
            if sandbox_root is not None:
                options.update(sandboxed=True, sandbox_root=sandbox_root)
            result = await self._component.search_files(
                pattern=pattern,
                path=target,
                glob=glob,
                after_context=after_context,
                before_context=before_context,
                **options,
            )
            _check_result(result, "search")
            contents.append(str(result.get("content") or ""))
        return "".join(contents)


class ComputerWorkspaceStorage(_ComponentStorage):
    """Access the workspace mounted by a remote computer provider."""

    async def read(
        self, path: str, *, offset: int | None = None, limit: int | None = None
    ) -> str:
        """Read text with the filesystem component's native line window."""
        result = await self._component.read_file(
            path=self.resolve(path), offset=offset, limit=limit
        )
        _check_result(result, "read")
        return str(result.get("content") or "")


class LocalWorkspaceStorage(_ComponentStorage):
    """Local filesystem scoped to one root unless explicitly granted other access.

    Args:
        root: Trusted workspace directory.
        restricted: Enforce allowed roots and descriptor-based access.
        include_agent_roots: Grant the agent's Skills and temporary directories.
        plugin_skills: Session-authorized plugin Skill contributions.
        include_installed_skills: Allow updates to installed Skills in agent mode.
        component: Local filesystem component, independent of execution sessions.
    """

    def __init__(
        self,
        root: Path,
        *,
        restricted: bool = True,
        include_agent_roots: bool = False,
        plugin_skills: list[SkillInfo] | None = None,
        include_installed_skills: bool = False,
        component: FileSystemComponent | None = None,
        permission_check: Callable[[], bool] | None = None,
        write_check: Callable[[], bool] | None = None,
    ) -> None:
        if component is None:
            from astrbot.core.computer.host_files import LocalFileSystemComponent

            component = LocalFileSystemComponent()
        super().__init__(component)
        self.root = root.resolve(strict=False)
        self.restricted = restricted
        self._include_agent_roots = include_agent_roots
        self._plugin_skills = plugin_skills
        self._include_installed_skills = include_installed_skills
        self._permission_check = permission_check
        self._write_check = write_check

    def check_access(self, write: bool = False) -> None:
        """Recheck a caller's authorization after waiting for a write lease."""
        if self._permission_check is not None and not self._permission_check():
            raise PermissionError("Local workspace permissions changed.")
        if write and self._write_check is not None and not self._write_check():
            raise PermissionError("Workspace is read-only.")

    def _roots(self, *, write: bool) -> tuple[Path, ...]:
        if not self._include_agent_roots:
            return (self.root,)
        if write:
            return write_allowed_roots(
                self.root, include_installed_skills=self._include_installed_skills
            )
        return read_allowed_roots(self.root, self._plugin_skills)

    def _checked_path(self, path: str, roots: tuple[Path, ...], *, write: bool) -> Path:
        self.check_access(write)
        candidate = Path(super().resolve(path)).expanduser()
        resolved = (self.root / candidate).resolve(strict=False)
        if not self.restricted:
            return resolved
        if not any(resolved.is_relative_to(root) for root in roots):
            labels = []
            if self._include_agent_roots:
                if not write or self._include_installed_skills:
                    labels.append("data/skills")
                if not write:
                    labels.extend(
                        ["data/plugins/*/skills", "astrbot/builtin_stars/*/skills"]
                    )
                labels.extend([get_astrbot_system_tmp_path(), get_astrbot_temp_path()])
            labels.append(str(self.root))
            access = "Write" if write else "Read"
            raise PermissionError(
                f"{access} access is restricted for this user. "
                f"Allowed directories: {', '.join(labels)}. Blocked path: {resolved}."
            )
        try:
            info = resolved.stat()
        except FileNotFoundError:
            return resolved
        except OSError as exc:
            raise PermissionError(
                "Access denied: unable to inspect restricted path link count. "
                f"Blocked path: {resolved}."
            ) from exc
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise PermissionError(
                "Access denied: file has multiple hard links and may alias content "
                "outside allowed directories. "
                f"Link count: {info.st_nlink}. Blocked path: {resolved}."
            )
        return resolved

    def resolve(self, path: str, *, write: bool = False) -> str:
        """Resolve an input relative to the workspace and validate the access scope."""
        roots = self._roots(write=write) if self.restricted else ()
        return str(self._checked_path(path, roots, write=write))

    @contextmanager
    def _open(
        self, path: str, access: Literal["read", "write", "edit"]
    ) -> Iterator[tuple[str, int | None]]:
        write = access != "read"
        roots = self._roots(write=write) if self.restricted else ()
        target = self._checked_path(path, roots, write=write)
        if access == "read" and target.is_dir():
            raise IsADirectoryError(str(target))
        if not self.restricted:
            yield str(target), None
            return
        if access == "write":
            self.root.mkdir(parents=True, exist_ok=True)
        fd = open_file_in_allowed_roots(
            str(target), roots, access=access, create_parents=access == "write"
        )
        try:
            yield str(target), fd
        finally:
            os.close(fd)

    @contextmanager
    def open_read(self, path: str) -> Iterator[tuple[str, int | None]]:
        """Keep a checked file open during format detection and subsequent reads."""
        with self._open(path, "read") as opened:
            yield opened

    async def read(
        self, path: str, *, offset: int | None = None, limit: int | None = None
    ) -> str:
        """Read local text through the same checked handle used to detect encoding."""

        def read_text() -> str:
            with self.open_read(path) as (target, fd):
                if fd is None:
                    sample = open(target, "rb")
                else:
                    sample = os.fdopen(os.dup(fd), "rb")
                with sample:
                    encoding = detect_text_encoding(sample.read(8192)) or "utf-8"
                return read_local_text_range_sync(
                    target,
                    encoding=encoding,
                    offset=offset,
                    limit=limit,
                    file_descriptor=fd,
                )

        return await to_thread(read_text)

    async def write(self, path: str, content: str) -> str:
        """Prevent a transfer commit from overwriting a simultaneous edit."""
        async with workspace_write_lock(self.root):
            self.check_access(write=True)
            return await complete_file_io(super().write(path, content))

    async def edit(
        self, path: str, old: str, new: str, *, replace_all: bool = False
    ) -> int:
        """Serialize the full read-modify-write sequence for a shared root."""
        async with workspace_write_lock(self.root):
            self.check_access(write=True)
            return await complete_file_io(
                super().edit(path, old, new, replace_all=replace_all)
            )

    def _search_targets(self, path: str | None) -> Iterator[tuple[str, str | None]]:
        self.check_access()
        if not self.restricted:
            yield self.resolve(path or "."), None
            return
        roots = self._roots(write=False)
        paths = (
            [self._checked_path(path, roots, write=False)]
            if path
            else [root for root in roots if root.exists()]
        )
        sandboxed = get_process_sandbox_status()["status"] == "detected"
        for target in paths:
            sandbox_root = None
            if sandboxed:
                matches = (root for root in roots if target.is_relative_to(root))
                sandbox_root = str(max(matches, key=lambda root: len(root.parts)))
            yield str(target), sandbox_root
