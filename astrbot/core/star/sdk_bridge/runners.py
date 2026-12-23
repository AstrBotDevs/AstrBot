"""Own local processes and external connections below the supervision layer."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from astrbot_plugin.errors import InvalidRequest
from astrbot_plugin.runtime import PluginClient, StdioRunner, WebSocketTransport

from astrbot.core import logger
from astrbot.core.star.plugin_data import plugin_data_dir
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .venv import ensure_plugin_venv
from .ws_listener import ExternalRunnerListener

if TYPE_CHECKING:
    from astrbot_plugin.runtime.client import HostCapabilityHandler


def local_runner_env(python: Path) -> dict[str, str]:
    """Keep Core off the child import and executable search paths.

    Args:
        python: Interpreter in the chosen local environment.

    Returns:
        Runner overrides applied after filtering inherited variables.
    """
    core_bin = Path(sys.executable).parent if sys.prefix != sys.base_prefix else None
    search = [p for p in os.get_exec_path() if p and Path(p) != core_bin]
    return {
        "ASTRBOT_SDK_DATA_DIR": str(Path(get_astrbot_data_path()) / "plugin_data"),
        "VIRTUAL_ENV": str(python.parent.parent),
        "PATH": os.pathsep.join([str(python.parent), *search]),
        "PYTHONSAFEPATH": "1",
    }


class Runner(Protocol):
    """Resources controlled by one supervisor across successive generations."""

    transfer_dir: Path | None
    transport: str
    initial_state: str
    offline_state: str

    async def open(self, roots: tuple[Path, ...]) -> None:
        """Open the physical link for the specified generation's members."""
        ...

    def client(
        self, root: Path, dispatch: HostCapabilityHandler, start_timeout: float
    ) -> PluginClient:
        """Claim a single member channel with its own capability dispatcher."""
        ...

    async def wait_closed(self) -> int | None:
        """Wait for link loss and return the exit code when available."""
        ...

    async def abort(self) -> None:
        """Interrupt an unresponsive generation."""
        ...

    async def close(self, *, final: bool = False) -> None:
        """Release this generation and, on final stop, its reservation."""
        ...


class LocalRunner:
    """Launch one or more plugin roots in a local environment."""

    transport = "stdio"
    initial_state = "starting"
    offline_state = "restarting"

    def __init__(self, python: Path | None = None):
        """Retain the interpreter selected by the dependency planner.

        Args:
            python: Prepared interpreter, or None for a new private environment.
        """
        self.python = python
        self.worker: StdioRunner | None = None
        self.transfer_dir: Path | None = None
        self._exchange: tempfile.TemporaryDirectory | None = None

    async def open(self, roots: tuple[Path, ...]) -> None:
        """Prepare the environment lazily and spawn one worker.

        Args:
            roots: Fixed slots for this generation, excluding retired members.
        """
        if self.python is None:
            (root,) = roots
            self.python = await ensure_plugin_venv(root, logger)
        env = local_runner_env(self.python)
        env["ASTRBOT_SDK_DATA_DIRS"] = json.dumps(
            {
                str(root.resolve()): str(plugin_data_dir(root, planned=True))
                for root in roots
            }
        )
        try:
            exchange_root = Path(get_astrbot_data_path()) / "sdk_transfers"
            exchange_root.mkdir(parents=True, exist_ok=True)
            self._exchange = tempfile.TemporaryDirectory(
                dir=exchange_root, prefix="sdk_runner_", ignore_cleanup_errors=True
            )
            self.transfer_dir = Path(self._exchange.name)
            env["ASTRBOT_SDK_TRANSFER_DIR"] = self._exchange.name
        except OSError:
            logger.warning("Local file handoff unavailable, using RPC", exc_info=True)
        try:
            self.worker = await StdioRunner.spawn(
                list(roots),
                python_executable=self.python,
                env=env,
                logger=logger,
            )
        except BaseException:
            await self.close()
            raise

    def client(
        self, root: Path, dispatch: HostCapabilityHandler, start_timeout: float
    ) -> PluginClient:
        """Claim the channel reserved for one local installation."""
        assert self.worker is not None
        return self.worker.client(
            root,
            capability_handler=dispatch,
            logger=logger,
            start_timeout=start_timeout,
        )

    async def wait_closed(self) -> int | None:
        """Wait for the physical process and return its exit code."""
        assert self.worker is not None
        return await self.worker.wait_exited()

    async def abort(self) -> None:
        """Interrupt an unresponsive worker without waiting for plugin shutdown."""
        if self.worker:
            self.worker.kill_process()

    async def close(self, *, final: bool = False) -> None:
        """Reap the worker after all active channels have closed."""
        try:
            if self.worker:
                await self.worker.close()
        finally:
            self.worker = None
            self.transfer_dir = None
            if self._exchange:
                self._exchange.cleanup()
                self._exchange = None


class ExternalRunner:
    """Accept one authenticated connection per generation on a shared listener."""

    transfer_dir = None
    transport = "websocket"
    initial_state = "waiting_connection"
    offline_state = "disconnected"

    def __init__(
        self,
        listeners: dict[tuple[str, int], ExternalRunnerListener],
        listen: str,
        token: str,
    ) -> None:
        """Describe a slot. The external operator owns the process.

        Args:
            listeners: Sockets shared by this manager's external installations.
            listen: Host and port of the configured listener.
            token: Bearer token identifying this slot.
        """
        if not isinstance(token, str) or not token:
            raise InvalidRequest("An external Runner requires a non-empty token")
        address, _, port = listen.rpartition(":")
        self._key = (address or "127.0.0.1", int(port or "6195"))
        self._listeners = listeners
        self._token = token
        self._claims: asyncio.Queue[WebSocketTransport] | None = None
        self._connection: WebSocketTransport | None = None

    async def open(self, roots: tuple[Path, ...]) -> None:
        """Reserve the slot once and wait for an initial connection or redial.

        Args:
            roots: The single installation assigned to this token.

        Raises:
            InvalidRequest: More than one plugin tried to use the same slot.
        """
        if len(roots) != 1:
            raise InvalidRequest("An external slot requires one plugin")
        if self._claims is None:
            # Reserve the socket and token before yielding to another installation.
            listener = self._listeners.get(self._key)
            if listener is None:
                listener = ExternalRunnerListener(*self._key)
                self._listeners[self._key] = listener
            self._claims = listener.register(self._token)
            await listener.start()
        while True:
            connection = await self._claims.get()
            if not connection.closed:
                self._connection = connection
                return

    def client(
        self, root: Path, dispatch: HostCapabilityHandler, start_timeout: float
    ) -> PluginClient:
        """Bind a peer to the accepted channel without reading a local manifest."""
        assert self._connection is not None
        return PluginClient(
            self._connection,
            capability_handler=dispatch,
            logger=logger,
            start_timeout=start_timeout,
        )

    async def wait_closed(self) -> None:
        """Wait for disconnect. The Host has no process exit code."""
        assert self._connection is not None
        await self._connection.wait_closed()

    async def abort(self) -> None:
        """Drop an unresponsive connection so the operator can reconnect."""
        if self._connection is not None:
            await self._connection.close()

    async def close(self, *, final: bool = False) -> None:
        """Close this connection and release the listener slot on final stop.

        Args:
            final: Revoke the slot when its installation is unloaded.
        """
        await self.abort()
        self._connection = None
        if final and self._claims is not None:
            self._claims = None
            listener = self._listeners[self._key]
            await listener.unregister(self._token)
            if listener.empty:
                await listener.stop()
                # Another installation may be waiting for the socket to rebind.
                if listener.empty and self._listeners.get(self._key) is listener:
                    del self._listeners[self._key]
