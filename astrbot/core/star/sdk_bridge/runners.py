"""Own local processes and external connections below the supervision layer."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from astrbot_plugin.errors import HostUnavailable, InvalidRequest
from astrbot_plugin.protocol import (
    MAX_FRAME_BYTES,
    ErrorFrame,
    RequestFrame,
    ResponseFrame,
    decode_frame,
    encode_frame,
)
from astrbot_plugin.runtime import PluginClient, StdioRunner, WebSocketTransport
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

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


class _RunnerConnect(connect):
    """Never replay a Runner's bearer token at a redirect target."""

    def process_redirect(self, exc: Exception) -> Exception:
        """Pass the original upgrade failure back to the caller."""
        return exc


class ExternalRunner:
    """Connect to a Runner endpoint or accept its connection on a shared listener."""

    transfer_dir = None
    transport = "websocket"
    initial_state = "waiting_connection"
    offline_state = "disconnected"

    def __init__(
        self,
        listeners: dict[tuple[str, int], ExternalRunnerListener],
        listen: str,
        token: str,
        *,
        url: str | None = None,
    ) -> None:
        """Describe a slot. The external operator owns the process.

        Args:
            listeners: Sockets shared by this manager's external installations.
            listen: Host and port of the configured listener.
            token: Bearer token identifying this slot, optional when dialing out.
            url: Runner endpoint for outbound connections.

        Raises:
            InvalidRequest: The address or credentials cannot be used safely.
        """
        if not isinstance(token, str) or (url is None and not token):
            raise InvalidRequest("An external Runner requires a non-empty token")
        if url is not None:
            try:
                if not isinstance(url, str):
                    raise ValueError
                parsed = urlsplit(url)
                if (
                    parsed.scheme not in {"ws", "wss"}
                    or not parsed.hostname
                    or parsed.port == 0
                    or parsed.username is not None
                    or "#" in url
                    or "\\" in url
                    or not url.isprintable()
                    or any(char.isspace() for char in url)
                ):
                    raise ValueError
            except ValueError:
                raise InvalidRequest(
                    "Use a ws:// or wss:// Runner URL without credentials or a fragment."
                ) from None
            if not token.isascii() or not token.isprintable() or " " in token:
                raise InvalidRequest("Invalid Runner bearer token.")
        self._url = url
        address, _, port = listen.rpartition(":")
        self._key = (address.strip("[]") or "127.0.0.1", int(port or "6195"))
        self._listeners = listeners
        self._token = token
        self._claims: asyncio.Queue[WebSocketTransport] | None = None
        self._connection: WebSocketTransport | None = None

    @property
    def connected(self) -> bool:
        """Whether the current WebSocket can be handed to a plugin session."""
        return self._connection is not None and not self._connection.closed

    async def listen(self) -> str:
        """Reserve the reverse connection before presenting pairing instructions.

        Returns:
            The actual bound host and port, including an assigned ephemeral port.

        Raises:
            InvalidRequest: This Runner uses an outbound connection.
            HostUnavailable: The listener could not bind the configured address.
        """
        if self._url is not None:
            raise InvalidRequest("An outbound Runner has no local listener.")
        # Reserve the socket and token before yielding to another installation.
        listener = self._listeners.get(self._key)
        if listener is None:
            listener = ExternalRunnerListener(*self._key)
            self._listeners[self._key] = listener
        if self._claims is None:
            self._claims = listener.register(self._token)
        try:
            await listener.start()
        except BaseException as exc:
            # A cancelled request may not yet own a pending installation ticket.
            await self.close(final=True)
            if not isinstance(exc, OSError):
                raise
            raise HostUnavailable(
                "Cannot bind the Runner listener. Check the address and port."
            ) from None
        host = f"[{listener.host}]" if ":" in listener.host else listener.host
        return f"{host}:{listener.port}"

    async def open(self, roots: tuple[Path, ...] | None = None) -> None:
        """Reserve the slot once and wait for an initial connection or redial.

        Args:
            roots: One installation, or None during initial discovery.

        Raises:
            InvalidRequest: More than one plugin tried to use the same slot.
            HostUnavailable: The outbound connection failed or the reviewed peer left.
        """
        if roots is not None and len(roots) != 1:
            raise InvalidRequest("An external slot requires one plugin")
        if self._connection is not None:
            # Pairing and initialization must use the very same connection.
            if not self.connected:
                raise HostUnavailable("The Runner disconnected before initialization.")
            return
        if self._url is not None:
            try:
                socket = await _RunnerConnect(
                    self._url,
                    additional_headers={"Authorization": f"Bearer {self._token}"}
                    if self._token
                    else None,
                    max_size=MAX_FRAME_BYTES + 1,
                    proxy=None,
                    open_timeout=10,
                    # The WebSocket debug trace includes Authorization headers.
                    logger=logging.Logger("astrbot.runner.websocket", logging.WARNING),
                )
            except InvalidStatus as exc:
                status = exc.response.status_code
                if 300 <= status < 400:
                    raise HostUnavailable(
                        "Runner redirects are disabled. Use the final WebSocket URL."
                    ) from None
                if status in {401, 403}:
                    raise HostUnavailable(
                        "The Runner rejected authentication. Check its bearer token."
                    ) from None
                raise HostUnavailable(
                    f"Runner rejected the WebSocket upgrade (HTTP {status})."
                ) from None
            except TimeoutError:
                raise HostUnavailable(
                    "Runner connection timed out after 10 seconds."
                ) from None
            except (OSError, WebSocketException, ValueError):
                raise HostUnavailable(
                    "Cannot connect to the Runner. Check its URL, network and TLS settings."
                ) from None
            self._connection = WebSocketTransport(socket)
            return
        if self._claims is None:
            await self.listen()
        assert self._claims is not None
        while True:
            connection = await self._claims.get()
            if not connection.closed:
                self._connection = connection
                return

    async def describe(self) -> dict:
        """Request the SDK manifest before granting access or starting a client.

        Returns:
            The Runner's raw schema v2 declaration for host-side review.

        Raises:
            HostUnavailable: The peer disconnected or the request timed out.
            InvalidRequest: The Runner lacks describe support or sent invalid metadata.
        """
        connection = self._connection
        if connection is None:
            raise HostUnavailable("The Runner is not connected.")
        request = RequestFrame(id=f"host:{uuid4().hex}", method="describe")
        try:
            async with asyncio.timeout(10):
                await connection.write(encode_frame(request))
                data = await connection.read()
        except TimeoutError:
            raise HostUnavailable(
                "Runner metadata request timed out. Check the Runner SDK version."
            ) from None
        except (OSError, WebSocketException, HostUnavailable):
            raise HostUnavailable(
                "The Runner disconnected while sending metadata."
            ) from None
        if data is None:
            raise HostUnavailable("The Runner disconnected while sending metadata.")
        try:
            frame = decode_frame(data)
        except (InvalidRequest, ValueError, RecursionError):
            raise InvalidRequest("The Runner sent an invalid metadata frame.") from None
        if frame.id != request.id:
            raise InvalidRequest(
                "The Runner response did not match the metadata request."
            )
        if isinstance(frame, ErrorFrame):
            if frame.code == InvalidRequest.code:
                raise InvalidRequest(
                    "The Runner rejected describe. Upgrade its plugin SDK to a version with metadata support."
                )
            raise InvalidRequest(
                "The Runner could not read its plugin metadata. Check metadata.yaml."
            )
        if (
            not isinstance(frame, ResponseFrame)
            or not isinstance(frame.result, dict)
            or frame.result.get("schema_version") != 2
        ):
            raise InvalidRequest(
                "Expected an SDK schema v2 plugin manifest from the Runner."
            )
        return frame.result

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
