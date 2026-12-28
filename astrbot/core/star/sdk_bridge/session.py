"""One installation's RPC identity, independent of its Runner or transport."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import HostUnavailable

from astrbot.api.util import get_astrbot_version
from astrbot.core import logger
from astrbot.core.utils.plugin_scope import current_invocation_id

from .supervisor import SUPPORTED_SDK_VERSIONS, CircuitOpenError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from astrbot_plugin.capabilities import CapabilitySet
    from astrbot_plugin.runtime.client import (
        HostCapabilityHandler,
        PluginClient,
        PluginHandshake,
    )

    from .supervisor import RunnerSupervisor


class PluginSession:
    """Keep grants, configuration and callbacks scoped to one installation."""

    def __init__(
        self,
        supervisor: RunnerSupervisor,
        root: Path,
        *,
        grants: CapabilitySet,
        config: Any,
        capability_handler: HostCapabilityHandler,
        on_connected: Callable[[PluginHandshake], Awaitable[None]] | None = None,
        on_runner_exit: Callable[[], Awaitable[None]] | None = None,
        on_circuit_open: Callable[[], None] | None = None,
    ) -> None:
        """Configure the session before claiming its first channel.

        Args:
            supervisor: Owner of the assigned Runner.
            root: Installation directory or external slot identity.
            grants: Capabilities authorized by Core for this installation.
            config: Initial plugin configuration.
            capability_handler: Dispatcher for authorized plugin requests.
            on_connected: Verify resources and publish each new generation.
            on_runner_exit: Revoke connection-owned registrations and assets.
            on_circuit_open: Mark repeated failure on the installation.
        """
        self.supervisor = supervisor
        self.root = root
        self.grants = grants
        self.config = config
        self._config_lock = asyncio.Lock()
        self._dispatch = capability_handler
        self._on_runner_exit = on_runner_exit
        self.on_circuit_open = on_circuit_open
        self.on_connected = on_connected
        self.client: PluginClient | None = None
        self.restart_count = 0
        self.established = False
        self.stopping = False
        self.connecting: asyncio.Task[PluginHandshake | None] | None = None

    async def start(self) -> PluginHandshake:
        """Join the assigned Runner. Initial failures propagate to the manager."""
        limit = self.supervisor.startup_limit
        async with limit if limit is not None else contextlib.nullcontext():
            if self.stopping:
                raise HostUnavailable("Runner session has stopped")
            # Own only the handshake task. Stopping a session can interrupt
            # an offline slot without cancelling the manager's calling task.
            task = asyncio.create_task(self.initialize())
            self.connecting = task
            try:
                return await task
            finally:
                self.connecting = None

    async def initialize(self) -> PluginHandshake:
        """Negotiate a fresh peer and bind its callbacks to this generation."""

        async def dispatch(grant, operation, payload):
            if self.client is not client or not client.is_running:
                raise HostUnavailable("Runner connection expired")
            return await self._dispatch(grant, operation, payload)

        if not self.established:
            await self.supervisor.attach(self)
        supervisor = self.supervisor
        client = supervisor.runner.client(
            self.root, dispatch, supervisor.timing.start_timeout
        )
        client.astrbot_version = get_astrbot_version()
        client.sdk_versions = SUPPORTED_SDK_VERSIONS
        client.invocation_id_provider = current_invocation_id.get
        self.client = client
        async with self._config_lock:
            handshake = await client.start(
                granted_capabilities=self.grants, config=self.config
            )
            if self.stopping or self.client is not client or not client.is_running:
                raise HostUnavailable("Runner connection expired")
            if self.on_connected:
                async with asyncio.timeout(supervisor.timing.start_timeout):
                    await self.on_connected(handshake)
                if self.stopping or self.client is not client or not client.is_running:
                    raise HostUnavailable("Runner connection expired")
            if self.established:
                self.restart_count += 1
            else:
                self.established = True
                supervisor.watch()
            return handshake

    async def disconnect(self) -> None:
        """Invalidate the old dispatcher before cleanup or a new handshake."""
        client, self.client = self.client, None
        if client is not None:
            try:
                if self._on_runner_exit is not None:
                    await self._on_runner_exit()
            finally:
                try:
                    await client.close()
                except Exception as exc:
                    logger.debug(f"Runner close failed for {self.root.name}: {exc}")

    def require_client(self) -> PluginClient:
        """Resolve the currently initialized peer or fail the call immediately."""
        if self.supervisor.failed:
            raise CircuitOpenError(
                f"plugin runner for {self.root.name} is unavailable: "
                "circuit opened after repeated crashes"
            )
        client = self.client
        if client is None or client.handshake is None or not client.is_running:
            raise HostUnavailable(f"plugin runner for {self.root.name} is restarting")
        return client

    async def reconfigure(self, config: Any) -> None:
        """Apply saved values or retain them for the next connection.

        Args:
            config: Latest saved plugin configuration.
        """
        async with self._config_lock:
            self.config = config
            if self.client is not None and self.client.is_running:
                await self.client.reconfigure(config)

    async def stop(self) -> None:
        """Release only this session, including a partially opened channel."""
        if self.stopping:
            return
        self.stopping = True
        if self.connecting:
            self.connecting.cancel()
            await asyncio.gather(self.connecting, return_exceptions=True)
        try:
            # A graceful shutdown hook may still need its authorized Host services.
            # Unexpected disconnects invalidate the peer immediately instead.
            if self.client is not None:
                try:
                    await self.client.close()
                except Exception as exc:
                    logger.debug(f"Runner close failed for {self.root.name}: {exc}")
        finally:
            self.client = None
            await self.supervisor.detach(self)

    def state(self, *, ready: bool, published: bool) -> str:
        """Report the current state using the assigned Runner's lifecycle.

        Args:
            ready: Whether the current connection is ready for use.
            published: Whether this installation has ever finished startup.

        Returns:
            Plugin startup, active or recovery state for the dashboard.
        """
        if self.stopping:
            return "stopped"
        if self.supervisor.failed:
            return "circuit_open"
        if ready:
            return "ready"
        if not published:
            return (
                self.supervisor.runner.initial_state
                if self.client is None
                else "starting"
            )
        return self.supervisor.runner.offline_state

    def update_status(
        self, status: dict[str, Any], handshake: PluginHandshake | None
    ) -> None:
        """Combine per-plugin handshake data with the physical Runner's health.

        Args:
            status: Core activity snapshot for this plugin.
            handshake: Last handshake verified and published by the Host.
        """
        supervisor = self.supervisor
        error = supervisor.last_error
        if error and (
            not status["last_error"] or error["at"] > status["last_error"]["at"]
        ):
            status["last_error"] = error.copy()
        status["runner"] = {
            "transport": supervisor.runner.transport,
            "protocol_version": handshake.protocol_version if handshake else None,
            "sdk_version": handshake.sdk_version if handshake else None,
            "supported_sdk_versions": SUPPORTED_SDK_VERSIONS,
            "last_heartbeat_at": supervisor.last_heartbeat_at,
            "missed_heartbeats": supervisor.missed_heartbeats,
            "restart_count": self.restart_count,
            "next_retry_at": supervisor.next_retry_at,
            "last_exit_code": supervisor.last_exit_code,
        }
