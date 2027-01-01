from __future__ import annotations

import asyncio
import locale
import os
import shutil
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
from typing import Any, BinaryIO, cast

if sys.version_info < (3, 14):
    import python_ripgrep
    from python_ripgrep import search

from astrbot.api import logger
from astrbot.core.agent.runtime import Principal
from astrbot.core.astr_agent_runtime.computer.file_read_utils import (
    detect_text_encoding,
    read_local_text_range_sync,
)
from astrbot.core.astr_agent_runtime.computer.process_sandbox import (
    SandboxProcess,
    SandboxSpec,
    SandboxTimeoutError,
    create_process_sandbox,
)
from astrbot.core.astr_agent_runtime.computer.windows_job import WindowsProcessJob
from astrbot.core.config.default import DEFAULT_SHELL_BLOCKLIST
from astrbot.core.utils.astrbot_path import (
    get_astrbot_root,
    get_astrbot_system_tmp_path,
)
from astrbot.core.utils.runtime_env import resolve_windows_shell

from ..olayer import FileSystemComponent, PythonComponent, ShellComponent
from ..search_output import (
    MAX_SEARCH_LINE_COLUMNS,
    MAX_SEARCH_MATCHES_PER_FILE,
    bounded_join,
)
from .base import ComputerBooter

_DEFAULT_COMMANDS = tuple(DEFAULT_SHELL_BLOCKLIST)
_LOCAL_SANDBOX_MAX_OUTPUT_BYTES = 10 * 1024 * 1024
_SANDBOXED_PYTHON_RIPGREP = """
import sys

sys.path.insert(0, sys.argv[1])
from python_ripgrep import search

after_context = int(sys.argv[5]) if sys.argv[5] else None
before_context = int(sys.argv[6]) if sys.argv[6] else None
max_count = int(sys.argv[7]) if sys.argv[7] else None
results = search(
    patterns=[sys.argv[2]],
    paths=[sys.argv[3]] if sys.argv[3] else None,
    globs=[sys.argv[4]] if sys.argv[4] else None,
    after_context=after_context,
    before_context=before_context,
    max_count=max_count,
    line_number=True,
)
for index, chunk in enumerate(results):
    if index and (after_context or before_context):
        print("--")
    sys.stdout.write(chunk)
"""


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


def _search_with_rg(
    command: list[str], result_limit: int, has_context: bool
) -> dict[str, Any]:
    # Drain stderr separately so diagnostic output cannot block stdout. The
    # timeout also covers reads that block before rg finds its first match.
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as proc,
    ):
        assert proc.stdout is not None
        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(30, expire)
        timer.start()
        try:
            content, truncated = bounded_join(
                (
                    _decode_bytes_with_fallback(line, preferred_encoding="utf-8")
                    for line in proc.stdout
                ),
                max_groups=result_limit,
                has_context=has_context,
            )
            if truncated:
                return {"success": True, "content": content, "truncated": True}
            code = proc.wait()
            if timed_out.is_set():
                raise subprocess.TimeoutExpired(command, 30)
            if code in (0, 1):
                return {"success": True, "content": content}
            errors.seek(0)
            error = _decode_bytes_with_fallback(
                errors.read(8192), preferred_encoding="utf-8"
            )
            return {
                "success": False,
                "content": "",
                "error": error.strip() or f"ripgrep exited with code {code}",
                "exit_code": code,
            }
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()


def _decode_bytes_with_fallback(
    output: bytes | None,
    *,
    preferred_encoding: str | None = None,
) -> str:
    if output is None:
        return ""

    preferred = locale.getpreferredencoding(False) or "utf-8"
    attempted_encodings: list[str] = []

    def _try_decode(encoding: str) -> str | None:
        normalized = encoding.lower()
        if normalized in attempted_encodings:
            return None
        attempted_encodings.append(normalized)
        try:
            return output.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            return None

    for encoding in filter(None, [preferred_encoding, "utf-8", "utf-8-sig"]):
        if decoded := _try_decode(encoding):
            return decoded

    if os.name == "nt":
        # Native commands use the Windows system code page. Python children
        # are forced to UTF-8 by the callers above, so prefer the system code
        # page here instead of guessing GBK for every non-UTF-8 byte sequence.
        for encoding in (preferred, "mbcs", "cp936", "gbk", "gb18030"):
            if decoded := _try_decode(encoding):
                return decoded
    elif decoded := _try_decode(preferred):
        return decoded

    return output.decode("utf-8", errors="replace")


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


@dataclass
class LocalShellComponent(ShellComponent):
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
            if not permission_check():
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
            await self.shutdown_sessions(invalid_only=True)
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

    async def shutdown_sessions(self, *, invalid_only: bool = False) -> None:
        """Terminate and remove managed local shell sessions.

        Args:
            invalid_only: Keep sessions whose creation permissions still apply.
        """
        async with self._sessions_lock:
            sessions = [
                session
                for session in self._sessions.values()
                if not invalid_only
                or getattr(session, "permission_check", None) is None
                or not session.permission_check()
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
            getattr(session, "permission_check", None) is None
            or not session.permission_check()
        ):
            await self.shutdown_sessions(invalid_only=True)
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
            if self._sessions.get(session.session_id) is session:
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
class LocalPythonComponent(PythonComponent):
    async def exec(
        self,
        code: str,
        kernel_id: str | None = None,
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


@dataclass
class LocalFileSystemComponent(FileSystemComponent):
    async def create_file(
        self, path: str, content: str = "", mode: int = 0o644
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            os.makedirs(os.path.dirname(abs_path), exist_ok=True)
            with open(abs_path, "w", encoding="utf-8") as f:
                f.write(content)
            os.chmod(abs_path, mode)
            return {"success": True, "path": abs_path}

        return await asyncio.to_thread(_run)

    async def read_file(
        self,
        path: str,
        encoding: str = "utf-8",
        offset: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            detected_encoding = encoding
            if encoding == "utf-8":
                with open(abs_path, "rb") as f:
                    raw_sample = f.read(8192)
                detected_encoding = detect_text_encoding(raw_sample) or encoding
            return {
                "success": True,
                "content": read_local_text_range_sync(
                    abs_path,
                    encoding=detected_encoding,
                    offset=offset,
                    limit=limit,
                ),
            }

        return await asyncio.to_thread(_run)

    async def search_files(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        after_context: int | None = None,
        before_context: int | None = None,
        sandboxed: bool = False,
        sandbox_root: str | None = None,
        result_limit: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            has_context = bool(after_context or before_context)
            # The Python binding materializes all matching files. Prefer streaming
            # rg for limited local searches, without changing the sandbox runtime.
            use_cli = sys.version_info >= (3, 14) or (
                result_limit is not None and not sandboxed
            )
            rg_path = shutil.which("rg") if use_cli else None
            use_binding = sys.version_info < (3, 14) and not rg_path
            # A per-file match cap may split a single contiguous context group,
            # so keep it high for context searches while still bounding work in
            # the Python binding fallback.
            max_count = (
                result_limit + 1
                if result_limit is not None and not has_context
                else max(result_limit + 1, MAX_SEARCH_MATCHES_PER_FILE)
                if result_limit is not None
                else None
            )
            if not sandboxed and use_binding:
                search_kwargs: dict[str, Any] = {
                    "patterns": [pattern],
                    "paths": [path] if path else None,
                    "globs": [glob] if glob else None,
                    "after_context": after_context,
                    "before_context": before_context,
                    "line_number": True,
                }
                if max_count is not None:
                    search_kwargs["max_count"] = max_count
                results = search(**search_kwargs)
                content, truncated = bounded_join(
                    results,
                    max_groups=result_limit or 0,
                    has_context=has_context,
                    chunks_are_files=has_context,
                )
                payload: dict[str, Any] = {
                    "success": True,
                    "content": content,
                }
                if truncated:
                    payload["truncated"] = True
                return payload

            if use_binding:
                site_packages = str(
                    Path(python_ripgrep.__file__).resolve().parent.parent
                )
                command = [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _SANDBOXED_PYTHON_RIPGREP,
                    site_packages,
                    pattern,
                    path or "",
                    glob or "",
                    "" if after_context is None else str(after_context),
                    "" if before_context is None else str(before_context),
                    "" if max_count is None else str(max_count),
                ]
            else:
                if not rg_path:
                    return {
                        "success": False,
                        "content": "",
                        "error": (
                            "The ripgrep (rg) executable is required for file search "
                            "on Python 3.14 or later because python-ripgrep 0.0.8 is "
                            "incompatible."
                        ),
                    }

                command = [
                    str(Path(rg_path).resolve()) if sandboxed else rg_path,
                    "--color=never",
                    "-n",
                    # Clip over-long lines inside ripgrep so a single huge line
                    # never has to be materialised before truncation.
                    "--max-columns",
                    str(MAX_SEARCH_LINE_COLUMNS),
                    "--max-columns-preview",
                    "-e",
                    pattern,
                ]
                if glob:
                    command.extend(["-g", glob])
                if after_context is not None:
                    command.extend(["-A", str(after_context)])
                if before_context is not None:
                    command.extend(["-B", str(before_context)])
                if max_count is not None:
                    command.extend(["-m", str(max_count)])
                command.extend(["--", path or "."])
            sandbox_workspace: Path | None = None
            if sandboxed:
                if not sandbox_root:
                    return {
                        "success": False,
                        "content": "",
                        "error": "A sandbox root is required for restricted Local search.",
                    }
                sandbox_workspace = Path(sandbox_root)

            try:
                if sandboxed:
                    assert sandbox_workspace is not None
                    result = create_process_sandbox().run(
                        command,
                        SandboxSpec(
                            workspace=sandbox_workspace,
                            workspace_writable=False,
                        ),
                        timeout=30,
                        **(
                            {"output_limit": _LOCAL_SANDBOX_MAX_OUTPUT_BYTES}
                            if result_limit is not None
                            else {}
                        ),
                    )
                    if result.stdout_limited:
                        return {
                            "success": False,
                            "content": "",
                            "error": "Search output exceeded the sandbox limit. Narrow the search.",
                        }
                elif result_limit is not None:
                    return _search_with_rg(command, result_limit, has_context)
                else:
                    result = subprocess.run(command, capture_output=True, timeout=30)
            except (SandboxTimeoutError, subprocess.TimeoutExpired):
                return {
                    "success": False,
                    "content": "",
                    "error": "File search timed out after 30 seconds.",
                }
            except OSError as exc:
                return {
                    "success": False,
                    "content": "",
                    "error": f"Unable to start ripgrep: {exc}",
                }

            if result.returncode == 0:
                content, truncated = bounded_join(
                    (
                        _decode_bytes_with_fallback(
                            result.stdout, preferred_encoding="utf-8"
                        ),
                    ),
                    max_groups=result_limit or 0,
                    has_context=has_context,
                )
                payload = {"success": True, "content": content}
                if truncated:
                    payload["truncated"] = True
                return payload
            if result.returncode == 1:
                return {"success": True, "content": ""}

            stderr = _decode_bytes_with_fallback(
                result.stderr, preferred_encoding="utf-8"
            ).strip()
            return {
                "success": False,
                "content": "",
                "error": stderr or f"ripgrep exited with code {result.returncode}",
                "exit_code": result.returncode,
            }

        return await asyncio.to_thread(_run)

    async def edit_file(
        self,
        path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        encoding: str = "utf-8",
        file_descriptor: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            if file_descriptor is None:
                file_obj = open(abs_path, encoding=encoding)
            else:
                file_obj = os.fdopen(
                    os.dup(file_descriptor),
                    mode="r+",
                    encoding=encoding,
                )
                file_obj.seek(0)
            with file_obj as f:
                content = f.read()
                occurrences = content.count(old_string)
                if occurrences == 0:
                    return {
                        "success": False,
                        "error": "old string not found in file",
                        "replacements": 0,
                    }
                if replace_all:
                    updated = content.replace(old_string, new_string)
                    replacements = occurrences
                else:
                    updated = content.replace(old_string, new_string, 1)
                    replacements = 1
                if file_descriptor is not None:
                    f.seek(0)
                    f.truncate()
                    f.write(updated)
                    return {
                        "success": True,
                        "path": abs_path,
                        "replacements": replacements,
                    }
            with open(abs_path, "w", encoding=encoding) as f:
                f.write(updated)
            return {
                "success": True,
                "path": abs_path,
                "replacements": replacements,
            }

        return await asyncio.to_thread(_run)

    async def write_file(
        self,
        path: str,
        content: str,
        mode: str = "w",
        encoding: str = "utf-8",
        file_descriptor: int | None = None,
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            if file_descriptor is None:
                os.makedirs(os.path.dirname(abs_path), exist_ok=True)
                file_obj = open(abs_path, mode, encoding=encoding)
            else:
                file_obj = os.fdopen(
                    os.dup(file_descriptor),
                    mode=mode,
                    encoding=encoding,
                )
                if mode == "w":
                    file_obj.seek(0)
                    file_obj.truncate()
                elif mode == "a":
                    file_obj.seek(0, os.SEEK_END)
            with file_obj as f:
                f.write(content)
            return {"success": True, "path": abs_path}

        return await asyncio.to_thread(_run)

    async def delete_file(self, path: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            if os.path.isdir(abs_path):
                shutil.rmtree(abs_path)
            else:
                os.remove(abs_path)
            return {"success": True, "path": abs_path}

        return await asyncio.to_thread(_run)

    async def list_dir(
        self, path: str = ".", show_hidden: bool = False
    ) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            abs_path = os.path.abspath(path)
            entries = os.listdir(abs_path)
            if not show_hidden:
                entries = [e for e in entries if not e.startswith(".")]
            return {"success": True, "entries": entries}

        return await asyncio.to_thread(_run)


class LocalBooter(ComputerBooter):
    def __init__(self) -> None:
        self._fs = LocalFileSystemComponent()
        self._python = LocalPythonComponent()
        self._shell = LocalShellComponent()

    async def boot(self, session_id: str) -> None:
        logger.info(f"Local computer booter initialized for session: {session_id}")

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
