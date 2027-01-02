from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from _thread import LockType
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, cast

from astrbot.core import logger
from astrbot.core.agent_permissions import Principal
from astrbot.core.computer.process_sandbox import (
    SandboxProcess,
    SandboxSpec,
    SandboxTimeoutError,
    create_process_sandbox,
)
from astrbot.core.computer.windows_job import WindowsProcessJob
from astrbot.core.config.default import DEFAULT_SHELL_BLOCKLIST
from astrbot.core.utils.astrbot_path import (
    get_astrbot_root,
    get_astrbot_system_tmp_path,
)
from astrbot.core.utils.runtime_env import resolve_windows_shell

from ..base import HostComponent, HostComputer
from ..components import FileSystemComponent, PythonComponent, ShellComponent
from ..file_read_utils import _decode_bytes_with_fallback
from ..host_files import LocalFileSystemComponent
from .registry import HOST_CAPABILITIES

if TYPE_CHECKING:
    from astrbot.core.workspace import LocalAccess

_DEFAULT_COMMANDS = tuple(DEFAULT_SHELL_BLOCKLIST)
_LOCAL_SANDBOX_MAX_OUTPUT_BYTES = 10 * 1024 * 1024


def _is_safe_command(
    command: str, mode: str = "blocklist", commands: tuple[str, ...] = _DEFAULT_COMMANDS
) -> bool:
    if mode == "none":
        return True
    if mode == "allowlist":
        return command in commands
    if mode != "blocklist":
        return False
    cmd = f" {command.strip().lower()} "
    for item in commands:
        pattern = item.lower()
        if DEFAULT_SHELL_BLOCKLIST.get(pattern, pattern) in cmd:
            return False
    return True


def _decode_shell_output(output: bytes | None) -> str:
    # Normalize CRLF so tool text output is identical across platforms.
    return _decode_bytes_with_fallback(output, preferred_encoding="utf-8").replace(
        "\r\n", "\n"
    )


@dataclass
class _LocalShellSession:
    """Runtime state for one managed local shell process."""

    session_id: str
    owner_id: str
    creator_id: str | Principal
    creator_is_admin: bool
    sandboxed: bool
    process: SandboxProcess | asyncio.subprocess.Process
    output_file: BinaryIO
    output_lock: LockType
    started_at: float
    output_event: asyncio.Event
    reader_task: asyncio.Task[None]
    wait_task: asyncio.Task[int]
    permission_check: Callable[[], bool] | None = None
    windows_job: WindowsProcessJob | None = None
    timeout_task: asyncio.Task[None] | None = None
    cursor: int = 0
    timed_out: bool = False
    terminated: bool = False
    output_limited: bool = False
    retirement: asyncio.Task[None] | None = None


@dataclass
class LocalShellComponent(HostComponent, ShellComponent):
    _sessions: dict[str, _LocalShellSession] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )
    _sessions_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock,
        init=False,
        repr=False,
    )

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = 300,
        shell: bool = True,
        background: bool = False,
        *,
        command_mode: str = "blocklist",
        commands: tuple[str, ...] = _DEFAULT_COMMANDS,
    ) -> dict[str, Any]:
        if not _is_safe_command(command, command_mode, commands):
            raise PermissionError("Blocked unsafe shell command.")

        def _run() -> dict[str, Any]:
            run_env = os.environ.copy()
            if env:
                run_env.update({str(k): str(v) for k, v in env.items()})
            if sys.platform == "win32":
                # Python children otherwise emit text in the ANSI code page
                # (e.g. cp1252) and crash printing non-ASCII output.
                run_env.setdefault("PYTHONIOENCODING", "utf-8")
            working_dir = os.path.abspath(cwd) if cwd else get_astrbot_root()
            popen_command: str | list[str] = command
            popen_shell = shell
            if sys.platform == "win32" and shell:
                shell_executable = resolve_windows_shell()
                popen_command = [
                    shell_executable,
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    command,
                ]
                popen_shell = False
            if background:
                # Shell commands use PowerShell 7 if available, else Windows
                # PowerShell 5.1, on Windows and the platform shell elsewhere.
                proc = subprocess.Popen(  # noqa: S602  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
                    popen_command,
                    shell=popen_shell,
                    cwd=working_dir,
                    env=run_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return {"pid": proc.pid, "stdout": "", "stderr": "", "exit_code": None}
            # Shell commands use PowerShell 7 if available, else Windows
            # PowerShell 5.1, on Windows and the platform shell elsewhere.
            proc = subprocess.Popen(  # noqa: S602  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
                popen_command,
                shell=popen_shell,
                cwd=working_dir,
                env=run_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout or 300)
            except subprocess.TimeoutExpired:
                should_kill_parent = sys.platform != "win32"
                if sys.platform == "win32":
                    try:
                        taskkill_result = subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                        )
                        should_kill_parent = taskkill_result.returncode != 0
                    except Exception:
                        should_kill_parent = True
                if should_kill_parent:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
                raise
            return {
                "stdout": _decode_shell_output(stdout),
                "stderr": _decode_shell_output(stderr),
                "exit_code": proc.returncode,
            }

        return await asyncio.to_thread(_run)

    async def exec_managed(
        self,
        command: str,
        *,
        owner_id: str,
        creator_id: str | Principal,
        creator_is_admin: bool,
        sandboxed: bool,
        permission_check: Callable[[], bool],
        launch_check: Callable[[], bool] | None = None,
        command_mode: str = "blocklist",
        commands: tuple[str, ...] = _DEFAULT_COMMANDS,
        allow_network: bool = False,
        filesystem_scope: str = "workspace",
        readable_roots: tuple[Path, ...] = (),
        writable_roots: tuple[Path, ...] = (),
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
        yield_time_ms: int = 10_000,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Start a locally managed shell process and briefly wait for it.

        Args:
            command: Shell command to execute.
            owner_id: Unified message origin containing the process.
            creator_id: User ID or non-user principal that created the session.
            creator_is_admin: Whether the creator was an administrator.
            sandboxed: Whether the process is isolated from the host.
            permission_check: Check that the creation permissions still apply.
            launch_check: Check task validity after waiting for the process lock.
            command_mode: Shell command filter for the requesting role.
            commands: Entries for the active filter.
            allow_network: Whether an isolated process may access the network.
            filesystem_scope: Filesystem scope applied to an isolated process.
            readable_roots: Additional directories readable by an isolated process.
            writable_roots: Additional directories writable by an isolated process.
            cwd: Working directory for the process.
            env: Additional environment variables.
            timeout: Hard process lifetime in seconds. None disables it.
            yield_time_ms: Maximum time to wait before returning a session ID.
            max_output_chars: Maximum output bytes returned in this call.

        Returns:
            Process result with output, status, and session metadata.

        Raises:
            PermissionError: If the command is blocked or its permissions changed.
            RuntimeError: If the requested platform sandbox is unavailable.
            ValueError: If a timing or output limit is invalid.
        """
        if not _is_safe_command(command, command_mode, commands):
            raise PermissionError("Blocked unsafe shell command.")
        if yield_time_ms < 0 or yield_time_ms > 30_000:
            raise ValueError("`yield_time_ms` must be between 0 and 30000.")
        if timeout is not None and timeout <= 0:
            raise ValueError("`timeout` must be greater than 0 when provided.")
        if max_output_chars < 1:
            raise ValueError("`max_output_chars` must be greater than 0.")

        working_dir = Path(cwd).resolve() if cwd else Path(get_astrbot_root()).resolve()
        session_id = f"sh_{uuid.uuid4().hex[:16]}"
        output_dir = Path(get_astrbot_system_tmp_path())
        output_dir.mkdir(parents=True, exist_ok=True)
        # Configuration invalidation must also see processes still being spawned.
        async with self._sessions_lock:
            if not permission_check() or (
                launch_check is not None and not launch_check()
            ):
                raise PermissionError(
                    "Local shell permissions changed; retry the command."
                )
            # Shared temporary roots are writable by sandboxed processes. Keep
            # output on an anonymous handle to prevent redirecting host I/O.
            output_file = tempfile.TemporaryFile(mode="w+b", dir=output_dir)
            output_lock = threading.Lock()
            windows_job = None
            process = None
            try:
                if sandboxed:
                    process = await create_process_sandbox().spawn_shell(
                        command,
                        SandboxSpec(
                            workspace=working_dir,
                            allow_network=allow_network,
                            filesystem_scope=filesystem_scope,
                            readable_roots=readable_roots,
                            writable_roots=writable_roots,
                        ),
                        env={str(k): str(v) for k, v in (env or {}).items()},
                    )
                else:
                    run_env = os.environ.copy()
                    if env:
                        run_env.update({str(k): str(v) for k, v in env.items()})
                    process_kwargs: dict[str, Any] = {}
                    if sys.platform == "win32":
                        # Keep managed-session Python output UTF-8.
                        run_env.setdefault("PYTHONIOENCODING", "utf-8")
                        process_factory = asyncio.create_subprocess_exec
                        shell_executable = resolve_windows_shell()
                        process_args = (
                            shell_executable,
                            "-NoLogo",
                            "-NoProfile",
                            "-NonInteractive",
                            "-Command",
                            command,
                        )
                        process_kwargs["creationflags"] = getattr(
                            subprocess,
                            "CREATE_NEW_PROCESS_GROUP",
                            0,
                        )
                        if os.name == "nt":
                            windows_job = WindowsProcessJob()
                            process_kwargs["creationflags"] |= (
                                0x00000004  # CREATE_SUSPENDED
                            )
                    else:
                        process_factory = asyncio.create_subprocess_shell
                        process_args = (command,)
                        process_kwargs["start_new_session"] = True
                    process = await process_factory(
                        *process_args,
                        cwd=working_dir,
                        env=run_env,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                        **process_kwargs,
                    )
                    if windows_job is not None:
                        import psutil

                        windows_job.attach(process.pid)
                        psutil.Process(process.pid).resume()
            except BaseException:
                try:
                    if windows_job is not None:
                        windows_job.close()
                        if process is not None:
                            with suppress(ProcessLookupError):
                                process.kill()
                            await asyncio.wait_for(process.wait(), 5)
                finally:
                    output_file.close()
                raise

            output_event = asyncio.Event()

            async def _capture_output() -> None:
                if process.stdout is None:
                    return
                output_size = 0
                while chunk := await process.stdout.read(8192):
                    if sandboxed:
                        remaining = _LOCAL_SANDBOX_MAX_OUTPUT_BYTES - output_size
                        if remaining <= 0:
                            session.output_limited = True
                            process.terminate()
                            return
                        if len(chunk) > remaining:
                            chunk = chunk[:remaining]
                            session.output_limited = True
                    with output_lock:
                        output_file.seek(0, os.SEEK_END)
                        output_file.write(chunk)
                        output_file.flush()
                    output_size += len(chunk)
                    output_event.set()
                    if session.output_limited:
                        process.terminate()
                        return

            reader_task = asyncio.create_task(
                _capture_output(),
                name=f"local_shell_output_{session_id}",
            )
            wait_task = asyncio.create_task(
                process.wait(),
                name=f"local_shell_wait_{session_id}",
            )
            wait_task.add_done_callback(lambda _: output_event.set())
            session = _LocalShellSession(
                session_id=session_id,
                owner_id=owner_id,
                creator_id=creator_id,
                creator_is_admin=creator_is_admin,
                sandboxed=sandboxed,
                process=process,
                output_file=output_file,
                output_lock=output_lock,
                started_at=time.time(),
                output_event=output_event,
                reader_task=reader_task,
                wait_task=wait_task,
                permission_check=permission_check,
                windows_job=windows_job,
            )

            if timeout is not None:

                async def _enforce_timeout() -> None:
                    deadline = time.monotonic() + timeout
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(wait_task),
                            timeout=timeout,
                        )
                        # The Shell may exit before descendants release stdout.
                        # Keep the original deadline for the entire Windows job.
                        if windows_job is not None:
                            while windows_job.active_processes():
                                remaining = deadline - time.monotonic()
                                if remaining <= 0:
                                    raise TimeoutError
                                await asyncio.sleep(min(0.05, remaining))
                    except TimeoutError:
                        session.timed_out = True
                        logger.warning(
                            "Managed local shell session timed out: session_id=%s pid=%s",
                            session_id,
                            process.pid,
                        )
                        await self._terminate_process(session)

                session.timeout_task = asyncio.create_task(
                    _enforce_timeout(),
                    name=f"local_shell_timeout_{session_id}",
                )

            self._sessions[session_id] = session

        if not permission_check():
            await self.retire_invalid_sessions()
            raise PermissionError("Local shell permissions changed; retry the command.")

        if yield_time_ms > 0:
            try:
                await asyncio.wait_for(
                    asyncio.shield(wait_task),
                    timeout=yield_time_ms / 1000,
                )
            except TimeoutError:
                pass

        return await self.poll_session(
            owner_id=owner_id,
            requester_id=creator_id,
            requester_is_admin=creator_is_admin,
            session_id=session_id,
            cursor=0,
            yield_time_ms=0,
            max_output_chars=max_output_chars,
        )

    async def list_sessions(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
    ) -> dict[str, Any]:
        """List managed shell sessions visible to one requester.

        Args:
            owner_id: Unified message origin containing the sessions.
            requester_id: User ID or non-user principal requesting the session list.
            requester_is_admin: Whether the requester is an administrator.

        Returns:
            Session summaries scoped to the conversation and requester.
        """
        async with self._sessions_lock:
            sessions = [
                session
                for session in self._sessions.values()
                if session.owner_id == owner_id
                and session.retirement is None
                and session.permission_check is not None
                and session.permission_check()
                and (
                    requester_is_admin
                    or (
                        not session.creator_is_admin
                        and session.creator_id == requester_id
                    )
                )
            ]

        items = []
        for session in sessions:
            exit_code = session.process.returncode
            status = (
                "running"
                if exit_code is None
                else (
                    "timed_out"
                    if session.timed_out
                    else (
                        "output_limited"
                        if session.output_limited
                        else (
                            "terminated"
                            if session.terminated
                            else ("completed" if exit_code == 0 else "failed")
                        )
                    )
                )
            )
            try:
                output_size = os.fstat(session.output_file.fileno()).st_size
            except (OSError, ValueError):
                output_size = session.cursor
            items.append(
                {
                    "session_id": session.session_id,
                    "pid": session.process.pid,
                    "status": status,
                    "exit_code": exit_code,
                    "started_at": session.started_at,
                    "sandboxed": session.sandboxed,
                    "unread_output_bytes": max(output_size - session.cursor, 0),
                }
            )
        return {"sessions": items}

    async def poll_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        cursor: int | None = None,
        yield_time_ms: int = 0,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Read new output and status from a managed shell session.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal requesting the output.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            cursor: Byte offset to read from. Defaults to the last returned offset.
            yield_time_ms: Maximum wait for new output or process completion, up to
                300000 milliseconds.
            max_output_chars: Maximum output bytes returned in this call.

        Returns:
            Incremental output, next cursor, process status, and exit code.

        Raises:
            ValueError: If the session is unavailable or an argument is invalid.
        """
        if yield_time_ms < 0 or yield_time_ms > 300_000:
            raise ValueError("`yield_time_ms` must be between 0 and 300000.")
        if max_output_chars < 1:
            raise ValueError("`max_output_chars` must be greater than 0.")

        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        read_cursor = session.cursor if cursor is None else cursor
        if read_cursor < 0:
            raise ValueError("`cursor` must be greater than or equal to 0.")

        def _read_output() -> tuple[bytes, int, int]:
            with session.output_lock:
                if session.output_file.closed:
                    return b"", read_cursor, read_cursor
                output_size = os.fstat(session.output_file.fileno()).st_size
                normalized_cursor = min(read_cursor, output_size)
                session.output_file.seek(normalized_cursor)
                raw_output = session.output_file.read(max_output_chars)
            return (
                raw_output,
                normalized_cursor + len(raw_output),
                output_size,
            )

        if session.wait_task.done():
            await session.reader_task
        raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)

        if not raw_output and session.process.returncode is None and yield_time_ms > 0:
            session.output_event.clear()
            raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)
            if not raw_output and session.process.returncode is None:
                output_waiter = asyncio.create_task(session.output_event.wait())
                done, _ = await asyncio.wait(
                    {output_waiter, session.wait_task},
                    timeout=yield_time_ms / 1000,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if output_waiter not in done:
                    output_waiter.cancel()
                    try:
                        await output_waiter
                    except asyncio.CancelledError:
                        pass
                if session.wait_task.done():
                    await session.reader_task
                raw_output, next_cursor, output_size = await asyncio.to_thread(
                    _read_output
                )

        exit_code = session.process.returncode
        if exit_code is not None:
            await session.reader_task
            raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)

        exit_code = session.process.returncode
        if exit_code is not None and not session.reader_task.done():
            await session.reader_task
            raw_output, next_cursor, output_size = await asyncio.to_thread(_read_output)

        session.cursor = next_cursor
        status = (
            "running"
            if exit_code is None
            else (
                "timed_out"
                if session.timed_out
                else (
                    "output_limited"
                    if session.output_limited
                    else (
                        "terminated"
                        if session.terminated
                        else ("completed" if exit_code == 0 else "failed")
                    )
                )
            )
        )
        has_more = next_cursor < output_size
        session_closed = exit_code is not None and not has_more
        result = {
            "session_id": session.session_id,
            "pid": session.process.pid,
            "status": status,
            "stdout": _decode_shell_output(raw_output),
            "stderr": "",
            "exit_code": exit_code,
            "cursor": next_cursor,
            "has_more": has_more,
            "session_closed": session_closed,
        }
        if session_closed:
            await self._remove_session(session)
        return result

    async def write_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        chars: str,
    ) -> dict[str, Any]:
        """Write text to the stdin pipe of a managed shell session.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal writing to the process.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            chars: Text to write verbatim.

        Returns:
            Current process status after the write.

        Raises:
            ValueError: If the session is unavailable or no longer accepts input.
        """
        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        if (
            session.terminated
            or session.process.returncode is not None
            or session.process.stdin is None
        ):
            raise ValueError(f"Shell session {session_id} is not accepting input.")
        session.process.stdin.write(chars.encode("utf-8"))
        await session.process.stdin.drain()
        return {
            "session_id": session_id,
            "pid": session.process.pid,
            "status": "running",
            "written_chars": len(chars),
        }

    async def interrupt_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        yield_time_ms: int = 1_000,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Send an interrupt signal to a managed shell process group.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal requesting the interrupt.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            yield_time_ms: Maximum wait for output or exit after the signal.
            max_output_chars: Maximum output bytes returned after the signal.

        Returns:
            Incremental output and status after sending the interrupt.
        """
        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        if session.process.returncode is None:
            if session.sandboxed:
                cast(SandboxProcess, session.process).interrupt()
            elif os.name == "nt":
                session.process.send_signal(
                    getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
                )
            else:
                try:
                    os.killpg(session.process.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
        return await self.poll_session(
            owner_id=owner_id,
            requester_id=requester_id,
            requester_is_admin=requester_is_admin,
            session_id=session_id,
            yield_time_ms=yield_time_ms,
            max_output_chars=max_output_chars,
        )

    async def terminate_session(
        self,
        *,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Terminate a managed shell process group.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: User ID or non-user principal requesting termination.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.
            max_output_chars: Maximum remaining output bytes to return.

        Returns:
            Remaining output and final process status.
        """
        session = await self._get_owned_session(
            owner_id,
            requester_id,
            requester_is_admin,
            session_id,
        )
        session.terminated = True
        await self._terminate_process(session)
        return await self.poll_session(
            owner_id=owner_id,
            requester_id=requester_id,
            requester_is_admin=requester_is_admin,
            session_id=session_id,
            yield_time_ms=0,
            max_output_chars=max_output_chars,
        )

    async def retire_invalid_sessions(self) -> None:
        """Deny further input immediately and reap revoked jobs after natural exit."""

        async def reap(session: _LocalShellSession) -> None:
            await asyncio.gather(
                asyncio.shield(session.wait_task),
                asyncio.shield(session.reader_task),
                return_exceptions=True,
            )
            await self._remove_session(session)

        async with self._sessions_lock:
            for session in self._sessions.values():
                if session.retirement is None and (
                    session.permission_check is None or not session.permission_check()
                ):
                    session.retirement = asyncio.create_task(reap(session))

    async def shutdown_sessions(
        self, *, invalid_only: bool = False, owner_id: str | None = None
    ) -> None:
        """Terminate and remove managed local shell sessions.

        Args:
            owner_id: Limit shutdown to the selected runtime and UMO.
            invalid_only: Keep sessions whose creation permissions still apply.
        """
        async with self._sessions_lock:
            sessions = [
                session
                for session in self._sessions.values()
                if (owner_id is None or session.owner_id == owner_id)
                and (
                    not invalid_only
                    or getattr(session, "permission_check", None) is None
                    or not session.permission_check()
                )
            ]
            for session in sessions:
                session.terminated = True
        termination_results = await asyncio.gather(
            *(self._terminate_process(session) for session in sessions),
            return_exceptions=True,
        )
        for session, result in zip(sessions, termination_results, strict=True):
            if isinstance(result, BaseException):
                logger.warning(
                    "Failed to terminate managed local shell session %s: %s",
                    session.session_id,
                    result,
                )
        await asyncio.gather(
            *(session.reader_task for session in sessions),
            return_exceptions=True,
        )
        for session in sessions:
            await self._remove_session(session)

    async def _get_owned_session(
        self,
        owner_id: str,
        requester_id: str | Principal,
        requester_is_admin: bool,
        session_id: str,
    ) -> _LocalShellSession:
        """Resolve a shell session while enforcing requester ownership.

        Args:
            owner_id: Unified message origin that must contain the session.
            requester_id: User ID or non-user principal requesting access.
            requester_is_admin: Whether the requester is an administrator.
            session_id: Managed shell session identifier.

        Returns:
            Matching managed shell session.

        Raises:
            ValueError: If the session is unavailable or its permissions changed.
        """
        async with self._sessions_lock:
            session = self._sessions.get(session_id)
        if (
            session is None
            or session.owner_id != owner_id
            or (
                not requester_is_admin
                and (session.creator_is_admin or session.creator_id != requester_id)
            )
        ):
            raise ValueError(
                f"Shell session {session_id} was not found or has expired. "
                "Start a new shell session."
            )
        if (
            session.retirement is not None
            or getattr(session, "permission_check", None) is None
            or not session.permission_check()
        ):
            await self.retire_invalid_sessions()
            raise ValueError(
                f"Shell session {session_id} expired after a permission change. "
                "Start a new shell session."
            )
        return session

    async def _terminate_process(self, session: _LocalShellSession) -> None:
        """Gracefully terminate a process group, then force it if needed.

        Args:
            session: Managed shell session to terminate.
        """
        if session.windows_job is not None:
            try:
                session.windows_job.terminate()
                await asyncio.wait_for(asyncio.shield(session.wait_task), 5)
                deadline = time.monotonic() + 5
                while session.windows_job.active_processes():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Windows shell descendants did not exit")
                    await asyncio.sleep(0.01)
            finally:
                session.windows_job.close()
            return
        if (
            os.name == "nt"
            and not session.sandboxed
            and session.process.returncode is not None
        ):
            return
        if session.sandboxed:
            session.process.terminate()
        elif os.name == "nt":
            try:
                taskkill_result = await asyncio.to_thread(
                    subprocess.run,
                    ["taskkill", "/F", "/T", "/PID", str(session.process.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            except Exception:
                session.process.terminate()
            else:
                if taskkill_result.returncode != 0:
                    session.process.terminate()
        else:
            try:
                os.killpg(session.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

        try:
            await asyncio.wait_for(
                asyncio.shield(session.wait_task),
                timeout=5,
            )
        except TimeoutError:
            pass
        # The leader may have exited while children remain in its process group.
        if session.sandboxed:
            session.process.kill()
        elif os.name == "nt":
            if session.process.returncode is None:
                session.process.kill()
        else:
            try:
                os.killpg(session.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        await session.wait_task

    async def _remove_session(self, session: _LocalShellSession) -> None:
        """Remove a completed session and its temporary output file.

        Args:
            session: Managed shell session to remove.
        """
        async with self._sessions_lock:
            if self._sessions.get(session.session_id) is not session:
                return
            self._sessions.pop(session.session_id, None)
        timeout_task = session.timeout_task
        if (
            timeout_task is not None
            and timeout_task is not asyncio.current_task()
            and not timeout_task.done()
        ):
            timeout_task.cancel()
            try:
                await timeout_task
            except asyncio.CancelledError:
                pass
        with session.output_lock:
            session.output_file.close()
        if session.windows_job is not None:
            session.windows_job.close()
        if session.sandboxed and (close := getattr(session.process, "close", None)):
            # The native waiter must finish before its process handle is closed.
            await session.wait_task
            await asyncio.to_thread(close)


@dataclass
class LocalPythonComponent(HostComponent, PythonComponent):
    async def exec(
        self,
        code: str,
        kernel_id: str | None = None,
        launch_check: Callable[[], bool] | None = None,
        timeout: int = 30,
        silent: bool = False,
        cwd: str | None = None,
        sandboxed: bool = False,
        allow_network: bool = False,
        filesystem_scope: str = "workspace",
        readable_roots: tuple[Path, ...] = (),
        writable_roots: tuple[Path, ...] = (),
    ) -> dict[str, Any]:
        """Execute Python locally, optionally inside the platform sandbox.

        Args:
            code: Python source to execute.
            kernel_id: Reserved kernel identifier for protocol compatibility.
            launch_check: Check the queued request immediately before launch.
            timeout: Hard execution timeout in seconds.
            silent: Whether to suppress standard output.
            cwd: Working directory for the process.
            sandboxed: Whether to isolate execution with the platform sandbox.
            allow_network: Whether an isolated process may access the network.
            filesystem_scope: Filesystem scope applied to an isolated process.
            readable_roots: Additional directories readable by an isolated process.
            writable_roots: Additional directories writable by an isolated process.

        Returns:
            Python output and error data in the computer component format.
        """

        def _run() -> dict[str, Any]:
            if launch_check and not launch_check():
                raise PermissionError("Local execution permissions changed.")
            try:
                working_dir = (
                    Path(cwd).resolve() if cwd else Path(get_astrbot_root()).resolve()
                )
                if sandboxed:
                    sandbox = create_process_sandbox()
                    result = sandbox.run(
                        [sys.executable, "-c", code],
                        SandboxSpec(
                            workspace=working_dir,
                            allow_network=allow_network,
                            filesystem_scope=filesystem_scope,
                            readable_roots=readable_roots,
                            writable_roots=writable_roots,
                        ),
                        timeout=timeout,
                        output_limit=_LOCAL_SANDBOX_MAX_OUTPUT_BYTES,
                        discard_stdout=silent,
                    )
                    stdout = _decode_shell_output(result.stdout)
                    stderr = _decode_shell_output(result.stderr)
                    stdout_limited = result.stdout_limited
                    stderr_limited = result.stderr_limited
                else:
                    child_env = os.environ.copy()
                    if sys.platform == "win32":
                        # Keep Python tool output UTF-8.
                        child_env.setdefault("PYTHONIOENCODING", "utf-8")
                    run_command = [
                        os.environ.get("PYTHON", sys.executable),
                        "-c",
                        code,
                    ]
                    result = subprocess.run(
                        run_command,
                        timeout=timeout,
                        capture_output=True,
                        cwd=working_dir,
                        env=child_env,
                    )
                    stdout = "" if silent else _decode_shell_output(result.stdout)
                    stderr = _decode_shell_output(result.stderr)
                    stdout_limited = False
                    stderr_limited = False
                if stdout_limited or stderr_limited:
                    limit_error = (
                        "Execution output exceeded "
                        f"{_LOCAL_SANDBOX_MAX_OUTPUT_BYTES} bytes."
                    )
                    stderr = f"{stderr}\n{limit_error}".strip()
                execution_error = (
                    stderr
                    if result.returncode != 0 or stdout_limited or stderr_limited
                    else ""
                )
                return {
                    "data": {
                        "output": {"text": stdout, "images": []},
                        "error": execution_error,
                    }
                }
            except (SandboxTimeoutError, subprocess.TimeoutExpired):
                return {
                    "data": {
                        "output": {"text": "", "images": []},
                        "error": "Execution timed out.",
                    }
                }

        return await asyncio.to_thread(_run)


@dataclass(frozen=True)
class LocalExecution:
    """Translate caller policy to scoped process options for the host adapter."""

    shell: LocalShellComponent
    kernel: LocalPythonComponent
    workdir: str
    access: LocalAccess

    def _options(self) -> dict[str, Any]:
        from astrbot.core.workspace.storage import (
            read_allowed_roots,
            write_allowed_roots,
        )

        access = self.access
        policy = access.policy
        root = Path(self.workdir)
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
        env: dict[str, str],
        timeout: int | None,
        background: bool,
        yield_time_ms: int,
    ) -> dict[str, Any]:
        """Start a managed shell under the caller's policy."""
        access = self.access
        if not access.creator_id:
            raise PermissionError("sender identity is unavailable.")
        return await self.shell.exec_managed(
            command,
            owner_id=access.owner_id,
            creator_id=access.creator_id,
            creator_is_admin=access.creator_is_admin,
            permission_check=access.permission_check,
            launch_check=access.launch_check,
            command_mode=access.policy.shell_command_mode,
            commands=access.policy.shell_commands,
            env=dict(env or {}),
            timeout=min(timeout or 300, 300)
            if access.policy.requires_sandbox
            else timeout,
            yield_time_ms=0 if background else yield_time_ms,
            **self._options(),
        )

    async def python(self, code: str, *, timeout: int, silent: bool) -> dict[str, Any]:
        """Run Python under the same authorization and isolation as the shell."""
        return await self.kernel.exec(
            code,
            timeout=min(timeout, 300)
            if self.access.policy.requires_sandbox
            else timeout,
            silent=silent,
            **(
                {"launch_check": self.access.launch_check}
                if self.access.launch_check
                else {}
            ),
            **self._options(),
        )


class LocalBooter(HostComputer):
    provider_name = "local"

    def __init__(self) -> None:
        self._fs = LocalFileSystemComponent()
        self._python = LocalPythonComponent()
        self._shell = LocalShellComponent()

    @property
    def capabilities(self) -> tuple[str, ...]:
        """Return the host adapter's supported operations."""
        return tuple(sorted(HOST_CAPABILITIES))

    def bind_execution(self, workdir: str, access: LocalAccess) -> LocalExecution:
        """Create a caller-specific view of the shared process components."""
        return LocalExecution(self._shell, self._python, workdir, access)

    async def boot(self, session_id: str) -> None:
        logger.info(f"Local computer booter initialized for session: {session_id}")

    async def retire_invalid_sessions(self) -> None:
        """Reap revoked jobs without interrupting their current commands."""
        await self._shell.retire_invalid_sessions()

    async def release_owner(self, owner_id: str) -> None:
        """Stop only processes belonging to the retired execution environment."""
        await self._shell.shutdown_sessions(owner_id=owner_id)

    async def shutdown(self, **_kwargs: Any) -> None:
        await self._shell.shutdown_sessions()
        logger.info("Local computer booter shutdown complete.")

    @property
    def fs(self) -> FileSystemComponent:
        return self._fs

    @property
    def python(self) -> PythonComponent:
        return self._python

    @property
    def shell(self) -> ShellComponent:
        return self._shell

    async def upload_file(self, path: str, file_name: str) -> dict:
        raise NotImplementedError(
            "LocalBooter does not support upload_file operation. Use shell instead."
        )

    async def download_file(self, remote_path: str, local_path: str) -> None:
        raise NotImplementedError(
            "LocalBooter does not support download_file operation. Use shell instead."
        )

    async def available(self) -> bool:
        return True
