from __future__ import annotations

import asyncio
import json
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
    from python_ripgrep import files as _ripgrep_files
    from python_ripgrep import search

from astrbot.api import logger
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
from astrbot.core.utils.astrbot_path import (
    get_astrbot_root,
    get_astrbot_system_tmp_path,
)
from astrbot.core.utils.runtime_env import resolve_windows_shell

from ..olayer import FileSystemComponent, PythonComponent, ShellComponent
from ..search_limit_utils import (
    _MAX_SEARCH_LINE_COLUMNS,
    _MAX_SEARCH_OUTPUT_BYTES,
    SearchGroupAccumulator,
)
from ..search_limit_utils import (
    truncate_long_lines as _truncate_long_lines,
)
from .base import ComputerBooter

_BLOCKED_COMMAND_PATTERNS = [
    " rm -rf ",
    " rm -fr ",
    " rm -r ",
    " mkfs",
    " dd if=",
    " shutdown",
    " reboot",
    " poweroff",
    " halt",
    " sudo ",
    ":(){:|:&};:",
    " kill -9 ",
    " killall ",
]
_LOCAL_SANDBOX_MAX_OUTPUT_BYTES = 10 * 1024 * 1024
_SEARCH_LARGE_FILE_BYTES = 256 * 1024
_SEARCH_CONTEXT_LARGE_FILE_MAX_COUNT = 16384
_SEARCH_BATCH_SIZES = (1, 4, 16, 32)
_SEARCH_LINE_READ_BYTES = (_MAX_SEARCH_LINE_COLUMNS + 1) * 4
_SANDBOXED_SEARCH_OUTPUT_LIMIT = max(_MAX_SEARCH_OUTPUT_BYTES * 8, 2 * 1024 * 1024)
_SANDBOXED_SEARCH_PREFIX = '{"__astrbot_search__":'
_SANDBOXED_PYTHON_RIPGREP = """
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, sys.argv[1])
from python_ripgrep import files as rg_files, search

pattern = sys.argv[2]
path = sys.argv[3] or None
glob = sys.argv[4] or None
after_context = int(sys.argv[5]) if sys.argv[5] else None
before_context = int(sys.argv[6]) if sys.argv[6] else None
result_limit = int(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] else None

if result_limit is None:
    results = search(
        patterns=[pattern],
        paths=[path] if path else None,
        globs=[glob] if glob else None,
        after_context=after_context,
        before_context=before_context,
        line_number=True,
    )
    sys.stdout.write("".join(results))
    raise SystemExit(0)

max_cols = int(sys.argv[8]) if len(sys.argv) > 8 and sys.argv[8] else 1000
max_bytes = int(sys.argv[9]) if len(sys.argv) > 9 and sys.argv[9] else 262144
envelope_limit = int(sys.argv[10]) if len(sys.argv) > 10 and sys.argv[10] else 2093056
has_context = (after_context or 0) > 0 or (before_context or 0) > 0
groups = []
cur_lines = []
cur_bytes = 0
retained_bytes = 0
truncated = False
truncated_by_bytes = False

def file_size_or_zero(item):
    try:
        return Path(item).stat().st_size
    except OSError:
        return 0

def end_group():
    global retained_bytes, cur_bytes
    if not cur_lines:
        return
    sep = 3 if groups else 0
    groups.append("".join(cur_lines))
    retained_bytes += sep + cur_bytes
    cur_lines.clear()
    cur_bytes = 0

def add_line(body):
    global retained_bytes, cur_bytes, truncated, truncated_by_bytes
    if truncated:
        return False
    if not body.strip():
        return True
    if has_context and body.strip() == "--":
        end_group()
        return True
    norm = f"{body[:max_cols]}\\n"
    nbytes = len(norm.encode("utf-8"))
    if not has_context:
        if len(groups) >= result_limit:
            truncated = True
            return False
        if retained_bytes + nbytes > max_bytes:
            if not groups:
                clip = norm.encode("utf-8")[: max(1, max_bytes - 1)].decode("utf-8", errors="ignore") + "\\n"
                groups.append(clip)
                retained_bytes += len(clip.encode("utf-8"))
            truncated = True
            truncated_by_bytes = True
            return False
        groups.append(norm)
        retained_bytes += nbytes
        return True
    if not cur_lines and len(groups) >= result_limit:
        truncated = True
        return False
    sep = 3 if (groups and not cur_lines) else 0
    if retained_bytes + sep + cur_bytes + nbytes > max_bytes:
        if not groups and not cur_lines:
            clip = norm.encode("utf-8")[: max(1, max_bytes - 1)].decode("utf-8", errors="ignore") + "\\n"
            cur_lines.append(clip)
            cur_bytes += len(clip.encode("utf-8"))
        end_group()
        truncated = True
        truncated_by_bytes = True
        return False
    cur_lines.append(norm)
    cur_bytes += nbytes
    return True

def add_chunk(text):
    pos = 0
    length = len(text)
    while pos < length:
        nl = text.find("\\n", pos)
        raw_end = nl if nl != -1 else length
        line_end = raw_end - 1 if raw_end > pos and text[raw_end - 1] == "\\r" else raw_end
        slice_end = line_end if line_end - pos <= max_cols else pos + max_cols
        if not add_line(text[pos:slice_end]):
            return False
        pos = raw_end + 1 if nl != -1 else length
    if has_context:
        end_group()
    return not truncated

def count_matches_in_chunk(text, prefix):
    matches = 0
    pos = 0
    length = len(text)
    plen = len(prefix)
    while pos < length:
        nl = text.find("\\n", pos)
        end = nl if nl != -1 else length
        if text.startswith(prefix, pos, end):
            rest_start = pos + plen
            colon = text.find(":", rest_start, end)
            if colon > rest_start and text[rest_start:colon].isdigit():
                matches += 1
        pos = end + 1 if nl != -1 else length
    return matches

target = Path(path or ".")
if path and target.is_file():
    batches = [[path]]
    dir_mode = False
elif path is None or target.exists():
    cands = rg_files(
        patterns=[],
        paths=[path] if path else None,
        globs=[glob] if glob else None,
    )
    batches = []
    idx = 0
    step = 0
    sizes = (1, 4, 16, 32)
    while idx < len(cands):
        if file_size_or_zero(cands[idx]) > 262144:
            batches.append([cands[idx]])
            idx += 1
            continue
        cap = sizes[min(step, len(sizes) - 1)]
        step += 1
        batch = []
        total_b = 0
        while idx < len(cands) and len(batch) < cap:
            sz = file_size_or_zero(cands[idx])
            if sz > 262144:
                break
            if batch and total_b + sz > 262144:
                break
            batch.append(cands[idx])
            total_b += sz
            idx += 1
        if batch:
            batches.append(batch)
    dir_mode = True
else:
    batches = [[path]] if path else [[]]
    dir_mode = False

for batch in batches:
    if not batch and path is not None:
        continue
    if dir_mode and len(batch) == 1:
        sentinel = str(Path(batch[0]).parent / f".__astrbot_missing_{uuid.uuid4().hex}")
        call_paths = [batch[0], sentinel]
    else:
        call_paths = batch if batch else None
    if not has_context:
        mc = (result_limit - len(groups)) + 1
    else:
        mc = 16384 if any(file_size_or_zero(p) > 524288 for p in batch) else None
    try:
        res = search(
            patterns=[pattern],
            paths=call_paths,
            globs=[glob] if glob else None,
            after_context=after_context,
            before_context=before_context,
            max_count=mc,
            line_number=True,
        )
    except ValueError as exc:
        sys.stderr.write(f"{exc}\\n")
        raise SystemExit(2)
    stopped = False
    file_idx = 0
    while res:
        chunk = res.pop(0)
        if has_context and mc is not None and len(batch) == 1:
            prefix = f"{batch[0]}:" if dir_mode else ""
            if count_matches_in_chunk(chunk, prefix) >= mc:
                truncated = True
        if not add_chunk(chunk):
            stopped = True
            del chunk
            break
        del chunk
        file_idx += 1
    del res
    if stopped or truncated:
        break

end_group()
sep = "--\\n" if has_context else ""
content = sep.join(groups)
while True:
    encoded_payload = json.dumps(
        {
            "__astrbot_search__": True,
            "content": content,
            "truncated": truncated,
            "truncated_by_bytes": truncated_by_bytes,
        },
        ensure_ascii=False,
    )
    if len(encoded_payload.encode("utf-8")) <= envelope_limit or not content:
        break
    truncated = True
    truncated_by_bytes = True
    trim_to = max(0, int(len(content) * 0.7))
    nl = content.rfind("\\n", 0, trim_to)
    content = content[: nl + 1] if nl != -1 else content[:trim_to]

sys.stdout.write(encoded_payload)
"""


def _is_safe_command(command: str) -> bool:
    cmd = f" {command.strip().lower()} "
    return not any(pat in cmd for pat in _BLOCKED_COMMAND_PATTERNS)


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
    creator_id: str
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
    ) -> dict[str, Any]:
        if not _is_safe_command(command):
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
                # Safety relies on `_is_safe_command()`.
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
            # Safety relies on `_is_safe_command()`.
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
        creator_id: str,
        creator_is_admin: bool,
        sandboxed: bool,
        permission_check: Callable[[], bool],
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
            creator_id: Sender ID that created the session.
            creator_is_admin: Whether the creator was an administrator.
            sandboxed: Whether the process is isolated from the host.
            permission_check: Check that the creation permissions still apply.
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
        if not _is_safe_command(command):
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
        requester_id: str,
        requester_is_admin: bool,
    ) -> dict[str, Any]:
        """List managed shell sessions visible to one requester.

        Args:
            owner_id: Unified message origin containing the sessions.
            requester_id: Sender ID requesting the session list.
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
        requester_id: str,
        requester_is_admin: bool,
        session_id: str,
        cursor: int | None = None,
        yield_time_ms: int = 0,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Read new output and status from a managed shell session.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: Sender ID requesting the output.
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
        requester_id: str,
        requester_is_admin: bool,
        session_id: str,
        chars: str,
    ) -> dict[str, Any]:
        """Write text to the stdin pipe of a managed shell session.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: Sender ID writing to the process.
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
        requester_id: str,
        requester_is_admin: bool,
        session_id: str,
        yield_time_ms: int = 1_000,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Send an interrupt signal to a managed shell process group.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: Sender ID requesting the interrupt.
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
        requester_id: str,
        requester_is_admin: bool,
        session_id: str,
        max_output_chars: int = 10_000,
    ) -> dict[str, Any]:
        """Terminate a managed shell process group.

        Args:
            owner_id: Unified message origin containing the session.
            requester_id: Sender ID requesting termination.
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
        requester_id: str,
        requester_is_admin: bool,
        session_id: str,
    ) -> _LocalShellSession:
        """Resolve a shell session while enforcing requester ownership.

        Args:
            owner_id: Unified message origin that must contain the session.
            requester_id: Sender ID requesting access.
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

    @staticmethod
    def _path_size_or_zero(candidate: str) -> int:
        try:
            return Path(candidate).stat().st_size
        except OSError:
            return 0

    @staticmethod
    def _count_matches_in_chunk(text: str, prefix: str) -> int:
        matches = 0
        pos = 0
        length = len(text)
        prefix_len = len(prefix)
        while pos < length:
            nl = text.find("\n", pos)
            end = nl if nl != -1 else length
            if text.startswith(prefix, pos, end):
                rest_start = pos + prefix_len
                colon = text.find(":", rest_start, end)
                if colon > rest_start and text[rest_start:colon].isdigit():
                    matches += 1
            pos = end + 1 if nl != -1 else length
        return matches

    @classmethod
    def _iter_search_batches(cls, candidates: list[str]):
        idx = 0
        step = 0
        total = len(candidates)
        while idx < total:
            if cls._path_size_or_zero(candidates[idx]) > _SEARCH_LARGE_FILE_BYTES:
                yield [candidates[idx]]
                idx += 1
                continue

            cap = _SEARCH_BATCH_SIZES[min(step, len(_SEARCH_BATCH_SIZES) - 1)]
            step += 1
            batch: list[str] = []
            batch_bytes = 0
            while idx < total and len(batch) < cap:
                sz = cls._path_size_or_zero(candidates[idx])
                if sz > _SEARCH_LARGE_FILE_BYTES:
                    break
                if batch and batch_bytes + sz > _SEARCH_LARGE_FILE_BYTES:
                    break
                batch.append(candidates[idx])
                batch_bytes += sz
                idx += 1
            if batch:
                yield batch

    def _search_python_ripgrep_bounded(
        self,
        *,
        pattern: str,
        path: str | None,
        glob: str | None,
        after_context: int | None,
        before_context: int | None,
        result_limit: int,
    ) -> dict[str, Any]:
        has_context = (after_context or 0) > 0 or (before_context or 0) > 0
        acc = SearchGroupAccumulator(
            result_limit=result_limit,
            has_context=has_context,
            max_output_bytes=_MAX_SEARCH_OUTPUT_BYTES,
        )
        target = Path(path or ".")
        if path and target.is_file():
            dir_mode = False
            batches: Any = [[path]]
        elif path is None or target.exists():
            candidates = _ripgrep_files(
                patterns=[],
                paths=[path] if path else None,
                globs=[glob] if glob else None,
            )
            if not candidates:
                return {
                    "success": True,
                    "content": "",
                    "truncated": False,
                    "truncated_by_bytes": False,
                }
            dir_mode = True
            batches = self._iter_search_batches(candidates)
        else:
            dir_mode = False
            batches = [[path] if path else []]

        for batch in batches:
            if dir_mode and len(batch) == 1:
                sentinel = str(
                    Path(batch[0]).parent / f".__astrbot_missing_{uuid.uuid4().hex}"
                )
                call_paths: list[str] | None = [batch[0], sentinel]
            else:
                call_paths = batch if batch else None

            if not has_context:
                max_count: int | None = (result_limit - len(acc.groups)) + 1
            else:
                has_large = any(
                    self._path_size_or_zero(item) > _SEARCH_LARGE_FILE_BYTES * 2
                    for item in batch
                )
                max_count = _SEARCH_CONTEXT_LARGE_FILE_MAX_COUNT if has_large else None

            try:
                results = search(
                    patterns=[pattern],
                    paths=call_paths,
                    globs=[glob] if glob else None,
                    after_context=after_context,
                    before_context=before_context,
                    max_count=max_count,
                    line_number=True,
                )
            except ValueError as exc:
                return {"success": False, "content": "", "error": str(exc)}

            while results:
                chunk = results.pop(0)
                if has_context and max_count is not None and len(batch) == 1:
                    prefix = f"{batch[0]}:" if dir_mode else ""
                    if self._count_matches_in_chunk(chunk, prefix) >= max_count:
                        acc.truncated = True
                if not acc.add_text(chunk, end_file_group=has_context):
                    del chunk
                    break
                del chunk
            del results
            if acc.truncated:
                break

        content, truncated, truncated_by_bytes = acc.finish()
        return {
            "success": True,
            "content": content,
            "truncated": truncated,
            "truncated_by_bytes": truncated_by_bytes,
        }

    @staticmethod
    def _consume_bounded_rg_stdout(
        stream: BinaryIO,
        acc: SearchGroupAccumulator,
    ) -> None:
        line_buf = bytearray()
        skipping_long_line = False
        read_chunk = getattr(stream, "read1", stream.read)
        while chunk := read_chunk(65536):
            offset = 0
            chunk_len = len(chunk)
            while offset < chunk_len:
                if skipping_long_line:
                    nl_idx = chunk.find(b"\n", offset)
                    if nl_idx == -1:
                        offset = chunk_len
                        continue
                    skipping_long_line = False
                    offset = nl_idx + 1
                    continue

                nl_idx = chunk.find(b"\n", offset)
                if nl_idx == -1:
                    remaining_cap = _SEARCH_LINE_READ_BYTES - len(line_buf)
                    if chunk_len - offset <= remaining_cap:
                        line_buf.extend(chunk[offset:])
                        offset = chunk_len
                        continue
                    line_buf.extend(chunk[offset : offset + remaining_cap])
                    line_text = _decode_bytes_with_fallback(
                        bytes(line_buf), preferred_encoding="utf-8"
                    ).rstrip("\r\n")
                    line_buf.clear()
                    if not acc.add_line_body(line_text):
                        return
                    skipping_long_line = True
                    offset += remaining_cap
                    continue

                seg = chunk[offset:nl_idx]
                if len(line_buf) + len(seg) <= _SEARCH_LINE_READ_BYTES:
                    line_buf.extend(seg)
                elif len(line_buf) < _SEARCH_LINE_READ_BYTES:
                    take = _SEARCH_LINE_READ_BYTES - len(line_buf)
                    line_buf.extend(seg[:take])
                line_text = _decode_bytes_with_fallback(
                    bytes(line_buf), preferred_encoding="utf-8"
                ).rstrip("\r\n")
                line_buf.clear()
                if not acc.add_line_body(line_text):
                    return
                offset = nl_idx + 1

        if line_buf and not skipping_long_line:
            line_text = _decode_bytes_with_fallback(
                bytes(line_buf), preferred_encoding="utf-8"
            ).rstrip("\r\n")
            acc.add_line_body(line_text)

    def _run_rg_streaming(
        self,
        command: list[str],
        *,
        result_limit: int,
        has_context: bool,
    ) -> dict[str, Any]:
        acc = SearchGroupAccumulator(
            result_limit=result_limit,
            has_context=has_context,
            max_output_bytes=_MAX_SEARCH_OUTPUT_BYTES,
        )
        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            return {
                "success": False,
                "content": "",
                "error": f"Unable to start ripgrep: {exc}",
            }

        assert proc.stdout is not None and proc.stderr is not None
        stderr_chunks: list[bytes] = []
        stderr_bytes = 0

        def _drain_stderr() -> None:
            nonlocal stderr_bytes
            with suppress(OSError, ValueError):
                while chunk := proc.stderr.read(8192):
                    if stderr_bytes < 65536:
                        take = chunk[: 65536 - stderr_bytes]
                        stderr_chunks.append(take)
                        stderr_bytes += len(take)

        timed_out = threading.Event()

        def _kill_on_timeout() -> None:
            timed_out.set()
            with suppress(OSError):
                proc.kill()

        stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
        stderr_thread.start()
        timer = threading.Timer(30.0, _kill_on_timeout)
        timer.start()

        try:
            self._consume_bounded_rg_stdout(proc.stdout, acc)
            if acc.truncated:
                with suppress(OSError):
                    proc.terminate()
                with suppress(OSError):
                    proc.stdout.close()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    with suppress(OSError):
                        proc.kill()
                        proc.wait(timeout=2)
                content, truncated, truncated_by_bytes = acc.finish()
                return {
                    "success": True,
                    "content": content,
                    "truncated": truncated,
                    "truncated_by_bytes": truncated_by_bytes,
                }
            returncode = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            _kill_on_timeout()
            with suppress(OSError):
                proc.wait(timeout=2)
            returncode = -1
        finally:
            timer.cancel()
            with suppress(OSError):
                proc.stdout.close()
            with suppress(OSError):
                proc.stderr.close()
            stderr_thread.join(timeout=1)

        if timed_out.is_set():
            return {
                "success": False,
                "content": "",
                "error": "File search timed out after 30 seconds.",
            }
        if returncode == 0:
            content, truncated, truncated_by_bytes = acc.finish()
            return {
                "success": True,
                "content": content,
                "truncated": truncated,
                "truncated_by_bytes": truncated_by_bytes,
            }
        if returncode == 1:
            return {
                "success": True,
                "content": "",
                "truncated": False,
                "truncated_by_bytes": False,
            }
        stderr = _decode_bytes_with_fallback(
            b"".join(stderr_chunks), preferred_encoding="utf-8"
        ).strip()
        return {
            "success": False,
            "content": "",
            "error": stderr or f"ripgrep exited with code {returncode}",
            "exit_code": returncode,
        }

    async def search_files(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        after_context: int | None = None,
        before_context: int | None = None,
        result_limit: int | None = None,
        *,
        sandboxed: bool = False,
        sandbox_root: str | None = None,
    ) -> dict[str, Any]:
        if result_limit is not None and result_limit < 1:
            raise ValueError("`result_limit` must be greater than or equal to 1.")

        def _run() -> dict[str, Any]:
            has_context = (after_context or 0) > 0 or (before_context or 0) > 0
            if not sandboxed and sys.version_info < (3, 14):
                if result_limit is not None:
                    return self._search_python_ripgrep_bounded(
                        pattern=pattern,
                        path=path,
                        glob=glob,
                        after_context=after_context,
                        before_context=before_context,
                        result_limit=result_limit,
                    )
                try:
                    results = search(
                        patterns=[pattern],
                        paths=[path] if path else None,
                        globs=[glob] if glob else None,
                        after_context=after_context,
                        before_context=before_context,
                        line_number=True,
                    )
                except ValueError as exc:
                    return {"success": False, "content": "", "error": str(exc)}
                return {
                    "success": True,
                    "content": "".join(
                        _truncate_long_lines(chunk) for chunk in results
                    ),
                }

            if sandboxed and sys.version_info < (3, 14):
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
                ]
                if result_limit is not None:
                    command.extend(
                        [
                            str(result_limit),
                            str(_MAX_SEARCH_LINE_COLUMNS),
                            str(_MAX_SEARCH_OUTPUT_BYTES),
                            str(_SANDBOXED_SEARCH_OUTPUT_LIMIT - 4096),
                        ]
                    )
            else:
                rg_path = shutil.which("rg")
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
                    "-e",
                    pattern,
                ]
                if glob:
                    command.extend(["-g", glob])
                if after_context is not None:
                    command.extend(["-A", str(after_context)])
                if before_context is not None:
                    command.extend(["-B", str(before_context)])
                if result_limit is not None and not has_context:
                    command.extend(["-m", str(result_limit + 1)])
                command.extend(["--", path or "."])
                if not sandboxed and result_limit is not None:
                    return self._run_rg_streaming(
                        command,
                        result_limit=result_limit,
                        has_context=has_context,
                    )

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
                    run_kwargs: dict[str, Any] = {"timeout": 30}
                    if result_limit is not None:
                        run_kwargs["output_limit"] = (
                            _SANDBOXED_SEARCH_OUTPUT_LIMIT
                            if sys.version_info < (3, 14)
                            else _MAX_SEARCH_OUTPUT_BYTES * 2
                        )
                    result = create_process_sandbox().run(
                        command,
                        SandboxSpec(
                            workspace=sandbox_workspace,
                            workspace_writable=False,
                        ),
                        **run_kwargs,
                    )
                else:
                    result = subprocess.run(
                        command,
                        capture_output=True,
                        timeout=30,
                    )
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

            stdout = _decode_bytes_with_fallback(
                result.stdout, preferred_encoding="utf-8"
            )
            stdout_limited = bool(getattr(result, "stdout_limited", False))
            if result_limit is not None and sys.version_info < (3, 14):
                stripped_stdout = stdout.lstrip()
                if stripped_stdout.startswith(_SANDBOXED_SEARCH_PREFIX):
                    try:
                        payload = json.loads(stripped_stdout)
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict) and payload.get("__astrbot_search__"):
                        return {
                            "success": True,
                            "content": str(payload.get("content", "") or ""),
                            "truncated": bool(payload.get("truncated", False)),
                            "truncated_by_bytes": bool(
                                payload.get("truncated_by_bytes", False)
                            ),
                        }

            if result.returncode == 0 or (result_limit is not None and stdout_limited):
                if result_limit is None:
                    return {
                        "success": True,
                        "content": _truncate_long_lines(stdout),
                    }
                if (
                    stdout_limited
                    and not stdout.endswith(("\n", "\r"))
                    and "\n" in stdout
                ):
                    stdout = stdout[: stdout.rfind("\n") + 1]
                acc = SearchGroupAccumulator(
                    result_limit=result_limit,
                    has_context=has_context,
                    max_output_bytes=_MAX_SEARCH_OUTPUT_BYTES,
                )
                acc.add_text(stdout)
                content, truncated, truncated_by_bytes = acc.finish()
                return {
                    "success": True,
                    "content": content,
                    "truncated": truncated or stdout_limited,
                    "truncated_by_bytes": truncated_by_bytes or stdout_limited,
                }
            if result.returncode == 1:
                if result_limit is None:
                    return {"success": True, "content": ""}
                return {
                    "success": True,
                    "content": "",
                    "truncated": False,
                    "truncated_by_bytes": False,
                }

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
