"""Host-side adapter for isolated text commands."""

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import cast

from astrbot.core.platform.astr_message_event import AstrMessageEvent

from . import isolated_worker as wire
from .filter.command import CommandFilter, GreedyStr
from .filter.permission import COMMAND_PERMISSION_TYPES, PermissionTypeFilter
from .star_handler import EventType, StarHandlerMetadata

MANIFEST = "isolated-command.json"
REQUEST_TIMEOUT = 10.0


class _WorkerOutput(asyncio.SubprocessProtocol):
    """Collect one bounded reply; transport closure also closes inherited pipes."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = asyncio.get_running_loop().create_future()
        self.oversized = False
        self.exited = asyncio.get_running_loop().create_future()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = cast(asyncio.SubprocessTransport, transport)

    def pipe_data_received(self, fd: int, data: bytes) -> None:
        if len(self.data) + len(data) > wire.MAX_FRAME:
            self.oversized = True
            self.transport.close()
        elif not self.oversized:
            self.data.extend(data)

    def connection_lost(self, exc: Exception | None) -> None:
        if not self.closed.done():
            self.closed.set_result(None)

    def process_exited(self) -> None:
        if not self.exited.done():
            self.exited.set_result(None)


class IsolatedCommand:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.active: asyncio.Task[str | None] | None = None
        self.closed = False

    def register(self, module_path: str, description: str) -> StarHandlerMetadata:
        """Build a host-owned command without importing plugin code.

        Args:
            module_path: Stable registry key assigned by the manager.
            description: Plugin description for command discovery.

        Returns:
            A dispatchable command with the normal host permission filter.

        Raises:
            ValueError: A declaration, entry point or permission is invalid.
        """
        manifest = self.directory / MANIFEST
        entry = self.directory / "isolated.py"
        for path in (manifest, entry):
            if (
                path.is_symlink()
                or not path.is_file()
                or path.resolve().parent != self.directory
            ):
                raise ValueError(f"Expected a local plugin file: {path.name}")
        with manifest.open("rb") as stream:
            data = stream.read(4097)
        if len(data) > 4096:
            raise ValueError("Isolated command manifest exceeds 4 KiB.")
        spec = json.loads(data.decode("utf-8"))
        if (
            not isinstance(spec, dict)
            or spec.keys() != {"command", "permission"}
            or not isinstance(spec["command"], str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", spec["command"])
            or spec["permission"] not in ("admin", "member")
        ):
            raise ValueError(
                "Expected an isolated command name and admin/member permission."
            )
        handler = StarHandlerMetadata(
            event_type=EventType.AdapterMessageEvent,
            handler_full_name=f"{module_path}_handle",
            handler_name="handle",
            handler_module_path=module_path,
            handler=type(self).handle,
            event_filters=[],
            desc=description,
        )
        # CommandFilter reads the unbound signature before the manager binds it.
        command = CommandFilter(spec["command"], handler_md=handler)
        handler.handler = self.handle
        handler.event_filters.extend(
            [
                command,
                PermissionTypeFilter(COMMAND_PERMISSION_TYPES[spec["permission"]]),
            ]
        )
        return handler

    async def handle(self, event: AstrMessageEvent, text: GreedyStr):
        if self.closed:
            raise RuntimeError("Isolated command is disabled.")
        if self.active is not None:
            raise RuntimeError("Isolated command is busy.")
        data = wire.encode({"v": 1, "text": text})
        self.active = asyncio.create_task(self._exchange(data))
        try:
            reply = await asyncio.wait_for(self.active, REQUEST_TIMEOUT)
        except TimeoutError as exc:
            raise TimeoutError("Isolated command timed out.") from exc
        except asyncio.CancelledError:
            if self.closed:
                raise RuntimeError("Isolated command was stopped.") from None
            raise
        finally:
            self.active = None
        return event.plain_result(reply) if reply is not None else None

    async def _exchange(self, data: bytes) -> str | None:
        transport, output = await asyncio.get_running_loop().subprocess_exec(
            _WorkerOutput,
            sys.executable,
            "-I",
            "-S",
            str(Path(wire.__file__).resolve()),
            cwd=self.directory,
            env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdin = cast(asyncio.WriteTransport, transport.get_pipe_transport(0))
            stdin.write(data)
            stdin.close()
            await asyncio.shield(output.exited)
            if output.oversized:
                raise ValueError("Isolated command frame exceeds 64 KiB.")
            if transport.get_returncode() != 0:
                raise RuntimeError(
                    f"Isolated command worker exited with code {transport.get_returncode()}."
                )
            return wire.decode(output.data, "reply")
        finally:
            if transport.get_returncode() is None:
                transport.kill()
            await asyncio.shield(output.exited)
            transport.close()
            await asyncio.shield(output.closed)

    async def close(self) -> None:
        """Prevent stale dispatches and reap any in-flight worker."""
        self.closed = True
        if self.active is not None:
            if not self.active.cancelling():
                self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)
