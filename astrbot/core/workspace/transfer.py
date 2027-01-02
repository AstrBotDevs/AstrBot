"""Explicit file exchange for trusted, isolated remote tasks.

The provider must confine relative paths to its own sandbox, create upload
parents and support directory deletion. A task directory separates names,
but cannot isolate untrusted programs sharing the same sandbox.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from asyncio import Lock, to_thread
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, BinaryIO, Self
from uuid import uuid4

from astrbot.core import logger
from astrbot.core.computer.local_file_security import (
    checked_parent_directory,
    open_file_in_allowed_roots,
)
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

from .storage import complete_file_io, workspace_write_lock

if TYPE_CHECKING:
    from astrbot.core.computer.base import ComputerBooter

    from .bridge import WorkspaceBinding
    from .workspace import Workspace


@dataclass
class TransferBridge:
    """One task's input and output manifest and its pending file transfers."""

    _root: Path
    _inputs: tuple[str, ...]
    _outputs: tuple[str, ...]
    _check_access: Callable[[bool], None] | None = field(default=None, repr=False)
    _cwd: str = field(default_factory=lambda: f"astrbot-task-{uuid4().hex}", init=False)
    _pending: dict[str, bytes | None] = field(default_factory=dict, init=False)
    _computer: ComputerBooter | None = field(default=None, init=False)
    _released: bool = field(default=False, init=False)
    _lock: Lock = field(default_factory=Lock, init=False)

    @classmethod
    def plan(
        cls,
        root: Path,
        *,
        inputs: tuple[str, ...],
        outputs: tuple[str, ...],
        check_access: Callable[[bool], None] | None = None,
    ) -> Self:
        """Validate an explicit manifest without starting a sandbox.

        Args:
            root: Trusted absolute local workspace directory.
            inputs: Workspace-relative regular files to upload.
            outputs: Workspace-relative regular files to save after execution.
            check_access: Revalidate the originating workspace before each host operation.

        Returns:
            An unbound transfer for one dedicated, trusted sandbox task.

        Raises:
            ValueError: A path is absolute, ambiguous or traverses directories.
        """
        return cls(root, inputs, outputs, check_access)

    def __post_init__(self) -> None:
        if not self._root.is_absolute() or ".." in self._root.parts:
            raise ValueError("Expected an absolute workspace root.")
        if isinstance(self._inputs, str) or isinstance(self._outputs, str):
            raise ValueError("Expected explicit collections of transfer paths.")
        self._inputs = tuple(self._inputs)
        self._outputs = tuple(self._outputs)
        for path in (*self._inputs, *self._outputs):
            relative = PurePosixPath(path)
            if (
                not relative.parts
                or relative.is_absolute()
                or relative.as_posix() != path
                or ".." in relative.parts
                or any(c in path for c in ("\\", ":", "\x00"))
            ):
                raise ValueError(f"Invalid workspace transfer path: {path!r}")

    def _stage_inputs(self, stage: Path) -> None:
        for path in self._outputs:
            try:
                fd = open_file_in_allowed_roots(
                    str(self._root / path), (self._root,), access="read"
                )
            except FileNotFoundError:
                self._pending[path] = None
            else:
                with os.fdopen(fd, "rb") as source:
                    self._pending[path] = hashlib.file_digest(source, "sha256").digest()
        for i, path in enumerate(self._inputs):
            fd = open_file_in_allowed_roots(
                str(self._root / path), (self._root,), access="read"
            )
            with os.fdopen(fd, "rb") as src, (stage / str(i)).open("xb") as dst:
                shutil.copyfileobj(src, dst)

    async def prepare(self, computer: ComputerBooter) -> str:
        """Upload a snapshot of the inputs and remember output versions.

        Args:
            computer: Dedicated sandbox with workspace-relative file operations.

        Returns:
            The relative working directory for this task's shell.

        Raises:
            RuntimeError: The bridge has already been used.
            OSError: A file cannot be staged or transferred.
        """
        async with self._lock:
            if self._computer is not None or self._released:
                raise RuntimeError("Transfer bridge has already been used.")
            tmp = Path(get_astrbot_temp_path())
            tmp.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=tmp) as staging:
                stage = Path(staging)
                async with workspace_write_lock(self._root):
                    if self._check_access:
                        self._check_access(False)
                    await complete_file_io(to_thread(self._stage_inputs, stage))
                # Bootstrap an empty cwd without running a shell command.
                if not self._inputs:
                    (stage / "0").touch()
                try:
                    for i, path in enumerate(self._inputs or (".astrbot-task",)):
                        if self._check_access:
                            self._check_access(False)
                        result = await computer.upload_file(
                            str(stage / str(i)), f"{self._cwd}/{path}"
                        )
                        if not result.get("success"):
                            raise OSError(f"Failed to upload workspace input: {path}")
                    if not self._inputs:
                        await self._delete(computer, f"{self._cwd}/.astrbot-task")
                except BaseException:
                    try:
                        await self._delete(computer, self._cwd)
                    except Exception:
                        logger.warning(
                            "Could not delete remote task directory %s", self._cwd
                        )
                    raise
            self._computer = computer
            return self._cwd

    @staticmethod
    async def _delete(computer: ComputerBooter, path: str) -> None:
        try:
            result = await computer.fs.delete_file(path)
        except FileNotFoundError:
            # A prior deletion may have succeeded without returning its response.
            return
        if not result.get("success"):
            raise OSError(f"Could not remove workspace task path: {path}")

    def _publish_posix(self, src: BinaryIO, path: str, expected: bytes | None) -> None:
        # Copy to the destination volume first. A short write or disk-full error
        # must leave the old file usable and the transfer retryable.
        relative = Path(path)
        name = relative.name
        with checked_parent_directory(
            self._root, relative, create_parents=expected is None
        ) as parent:
            temp = f".astrbot-output-{uuid4().hex}"
            fd = os.open(
                temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent
            )
            try:
                with os.fdopen(fd, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    copied = os.fstat(fd)
                    if expected is not None:
                        original_fd = open_file_in_allowed_roots(
                            str(self._root / path), (self._root,), access="edit"
                        )
                        with os.fdopen(original_fd, "rb") as original:
                            info = os.fstat(original_fd)
                            digest = hashlib.file_digest(original, "sha256").digest()
                        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
                        if digest != expected or not os.path.samestat(info, current):
                            raise FileExistsError(f"Workspace output changed: {path}")
                        os.fchmod(fd, info.st_mode & 0o777)
                if not os.path.samestat(
                    copied, os.stat(temp, dir_fd=parent, follow_symlinks=False)
                ):
                    raise PermissionError("Staged workspace file changed during copy.")
                if expected is None:
                    # Install a new file only if its name is still free.
                    os.link(
                        temp,
                        name,
                        src_dir_fd=parent,
                        dst_dir_fd=parent,
                        follow_symlinks=False,
                    )
                else:
                    os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
            finally:
                try:
                    os.unlink(temp, dir_fd=parent)
                except FileNotFoundError:
                    pass

    def _publish(self, stage: Path, path: str) -> None:
        # Never pass the user's destination to a provider which opens by name.
        src_fd = open_file_in_allowed_roots(
            str(stage / "output"), (stage,), access="read"
        )
        with os.fdopen(src_fd, "rb") as src:
            expected = self._pending[path]
            try:
                if os.name == "nt":
                    # Windows keeps the verified destination handle pinned.
                    # Reopening its path for replacement would lose that guarantee.
                    from astrbot.core.computer.local_file_security_windows import (
                        open_windows_file,
                    )

                    fd = open_windows_file(
                        self._root,
                        Path(path).parts,
                        access="edit",
                        create_parents=expected is None,
                        exclusive=expected is None,
                    )
                    with os.fdopen(fd, "r+b") as dst:
                        if (
                            expected is not None
                            and hashlib.file_digest(dst, "sha256").digest() != expected
                        ):
                            raise FileExistsError(f"Workspace output changed: {path}")
                        dst.seek(0)
                        shutil.copyfileobj(src, dst)
                        dst.truncate()
                else:
                    self._publish_posix(src, path, expected)
            except FileNotFoundError:
                raise FileExistsError(f"Workspace output was removed: {path}") from None
        # Complete the transition before cancellation can reach the caller.
        del self._pending[path]

    async def commit(self) -> None:
        """Save remaining outputs. A failed download can be retried without execution.

        Raises:
            RuntimeError: No live transfer is bound.
            FileExistsError: An output changed locally during execution.
            OSError: A file is unavailable or unsafe.
        """
        async with self._lock:
            if self._computer is None or self._released:
                raise RuntimeError("No active workspace transfer.")
            for path in tuple(self._pending):
                with TemporaryDirectory(dir=get_astrbot_temp_path()) as staging:
                    stage = Path(staging)
                    await self._computer.download_file(
                        f"{self._cwd}/{path}", str(stage / "output")
                    )
                    async with workspace_write_lock(self._root):
                        if self._check_access:
                            self._check_access(True)
                        await complete_file_io(to_thread(self._publish, stage, path))

    async def release(self, *, discard: bool = False) -> None:
        """Remove only this task's directory without stopping the sandbox.

        Args:
            discard: Explicitly abandon any uncommitted files.

        Raises:
            RuntimeError: Some outputs still need to be committed.
            OSError: The provider failed to remove the task directory.
        """
        async with self._lock:
            if self._released:
                return
            if self._computer is not None:
                if self._pending and not discard:
                    raise RuntimeError(
                        "Cannot release a transfer with pending outputs."
                    )
                await self._delete(self._computer, self._cwd)
            self._released = True


async def transfer_file(
    workspace: Workspace,
    binding: WorkspaceBinding,
    local_path: str,
    remote_path: str,
    *,
    upload: bool,
) -> dict:
    """Transfer one workspace file via private staging, checking publication under lock.

    Args:
        workspace: Persistent workspace authorized by the task.
        binding: Live sandbox file binding.
        local_path: Path inside the persistent workspace.
        remote_path: Provider-owned path.
        upload: Send the workspace file to the sandbox when true.

    Returns:
        Upload metadata or an empty mapping after a download.
    """
    from .storage import LocalWorkspaceStorage

    async with workspace.open_storage() as storage:
        if not isinstance(storage, LocalWorkspaceStorage):
            raise PermissionError("Transfer requires a scoped local workspace.")
        root = storage.root
        relative = (
            Path(storage.resolve(local_path, write=not upload))
            .relative_to(root)
            .as_posix()
        )
        plan = TransferBridge.plan(
            root,
            inputs=(relative,) if upload else (),
            outputs=() if upload else (relative,),
        )
        temporary = Path(get_astrbot_temp_path())
        temporary.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=temporary) as staging:
            stage = Path(staging)
            async with workspace_write_lock(root):
                storage.check_access(write=not upload)
                if not upload:
                    root.mkdir(parents=True, exist_ok=True)
                await complete_file_io(to_thread(plan._stage_inputs, stage))
            if binding.validate:
                binding.validate()
            if upload:
                storage.check_access()
                return await binding.provider.upload_file(str(stage / "0"), remote_path)
            await binding.provider.download_file(remote_path, str(stage / "output"))
            async with workspace_write_lock(root):
                storage.check_access(write=True)
                await complete_file_io(to_thread(plan._publish, stage, relative))
            return {}
