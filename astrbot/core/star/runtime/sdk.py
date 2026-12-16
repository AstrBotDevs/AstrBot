"""Manage one installed SDK plugin across Runner connections."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astrbot_sdk.errors import HostUnavailable, InvalidRequest

from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from ..sdk_bridge.bindings import PluginBindings
from ..sdk_bridge.host import PluginHost
from ..sdk_bridge.policy import resolve_grants
from ..sdk_bridge.services.assets import AssetStore
from ..sdk_bridge.supervisor import (
    SUPPORTED_SDK_VERSIONS,
    ExternalRunnerSupervisor,
    RunnerSupervisor,
)
from ..sdk_bridge.venv import ensure_plugin_venv
from ..sdk_bridge.views import SDKViews
from ..sdk_bridge.ws_listener import ExternalRunnerListener

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

    from astrbot_sdk.runtime.stdio_client import (
        HostCapabilityHandler,
        PluginHandshake,
        StdioPluginClient,
    )

    from astrbot.core.star.context import Context

    from .base import PluginLoadCandidate


def _asset_root() -> Path:
    """Return the shared asset root below the AstrBot data directory."""
    return Path(get_astrbot_data_path()) / "sdk_assets"


class SDKPluginRuntime:
    """Run an already selected installation using local stdio or a remote connection."""

    def __init__(
        self,
        context: Context,
        candidate: PluginLoadCandidate,
        *,
        config_dir: Path,
        config: Any,
        reload_plugin: Callable[[str], Awaitable[tuple[bool, str | None]]],
        inactive_tools: Iterable[str],
        listeners: dict[tuple[str, int], ExternalRunnerListener],
    ) -> None:
        """Prepare the Host for one installation without launching the Runner.

        Args:
            context: Core services available to the plugin.
            candidate: Discovered SDK installation with validated metadata.
            config_dir: Directory containing the Host's grant policy.
            config: Saved configuration for this Runner.
            reload_plugin: Manager callback for authorized reload requests.
            inactive_tools: Disabled tool names from the Host.
            listeners: Shared sockets for external installations on this manager.
        """
        metadata = candidate.manifest
        assert metadata is not None and metadata.module_path
        grants = resolve_grants(
            metadata, candidate.declaration, candidate.external, config_dir
        )
        self.root = candidate.directory
        self.metadata = metadata
        self._config = config
        self._inactive_tools = inactive_tools
        self._listeners = listeners
        self._listen = candidate.listen
        self._external = candidate.external
        self._slot: tuple[tuple[str, int], str] | None = None
        self._supervisor: RunnerSupervisor | None = None
        self._handshake: PluginHandshake | None = None
        self.host = PluginHost(
            plugin_id=metadata.plugin_id,
            module_path=metadata.module_path,
            context=context,
            grants=grants,
            assets=AssetStore(_asset_root(), metadata.plugin_id),
            client=self._client,
            logger=logger,
            reload_plugin=reload_plugin,
        )
        self.bindings = PluginBindings(self.host)
        self.host.build_services(self.bindings)
        self.views = SDKViews(self._client, self._external is not None)

    def _client(self) -> StdioPluginClient:
        """Resolve the live connection rather than retaining a previous client."""
        if self._supervisor is None:
            raise RuntimeError(f"Plugin {self.metadata.plugin_id} is not running")
        return self._supervisor.require_client()

    def _connection_handler(self) -> HostCapabilityHandler:
        """Bind incoming requests to one Runner, including its startup hooks.

        Returns:
            A dispatcher valid until the supervisor rotates it or shuts down.
        """

        async def dispatch(grant, operation, payload):
            supervisor = self._supervisor
            if supervisor is None or supervisor.capability_handler is not dispatch:
                raise HostUnavailable("Runner connection expired")
            return await self.host.dispatch(grant, operation, payload)

        return dispatch

    async def start(self) -> None:
        """Connect the Runner and publish the installation after verifying identity."""
        options: dict[str, Any] = {
            "grants": self.host.grants,
            "config": self._config,
            "capability_handler": self._connection_handler(),
            "logger": self.host.logger,
            "on_circuit_open": self._mark_circuit_open,
            "on_runner_exit": self._runner_exited,
        }
        if self._external is None:
            python = await ensure_plugin_venv(self.root, self.host.logger)
            # Keep the Core checkout off sys.path and use the plugin's Python
            # when a plugin launches another program by name.
            core_bin = (
                Path(sys.executable).parent if sys.prefix != sys.base_prefix else None
            )
            search_path = [
                entry
                for entry in os.get_exec_path()
                if entry and Path(entry) != core_bin
            ]
            self._supervisor = RunnerSupervisor(
                self.root,
                python_executable=python,
                env={
                    "ASTRBOT_SDK_DATA_DIR": str(_asset_root().parent / "plugin_data"),
                    "VIRTUAL_ENV": str(python.parent.parent),
                    "PATH": os.pathsep.join([str(python.parent), *search_path]),
                    "PYTHONSAFEPATH": "1",
                },
                **options,
            )
        else:
            assert self._listen
            address, _, port = self._listen.rpartition(":")
            key = (address or "127.0.0.1", int(port or "6195"))
            token = self._external["token"]
            if not isinstance(token, str) or not token:
                raise InvalidRequest("An external Runner requires a non-empty token")
            # Reserve the shared socket and slot before the first await. Another
            # installation may start or stop while the listener binds.
            listener = self._listeners.get(key)
            if listener is None:
                listener = ExternalRunnerListener(*key)
                self._listeners[key] = listener
            claims = listener.register(token)
            self._slot = key, token
            await listener.start()
            self._supervisor = ExternalRunnerSupervisor(
                self.root.name, claims=claims, **options
            )

        handshake = await self._supervisor.start()
        if (
            handshake.plugin_id != self.host.plugin_id
            or (self._external is None and handshake.name != self.metadata.name)
            or (
                self._external is not None
                and handshake.name.lower() != self.metadata.name
            )
        ):
            raise InvalidRequest(
                f"Unexpected Runner identity for {self.host.plugin_id}"
            )
        if self._external is not None:
            # Only the Runner knows the original casing of its display name.
            self.metadata.name = handshake.name
        self.metadata.version = handshake.version
        await self.views.load(self.metadata, handshake)
        self._publish_connection(handshake)
        self._supervisor.on_restart = self._publish_connection

    def _publish_connection(self, current: PluginHandshake) -> None:
        """Keep static bindings stable across restarts; refresh per-connection resources."""
        # The Runner may have reconnected while its view manifest was loading.
        # Equal declarations do not imply the same connection.
        if self._client().handshake is not current:
            raise HostUnavailable("Runner connection expired")
        if self._handshake is None:
            self.bindings.publish(current, self.metadata, self._inactive_tools)
        elif self._handshake != current:
            raise InvalidRequest(
                "Runner identity or declarations changed; reload the plugin"
            )
        try:
            self.bindings.activate_dynamic()
            self.host.plugin_services.publish(self.metadata, current)
        except Exception:
            if self._handshake is None:
                self.bindings.close()
            else:
                self.bindings.clear_dynamic()
            raise
        self._handshake = current
        self.metadata.initialized = self.host.ready = True
        self.metadata._activity.ready()

    def get_status(self) -> dict[str, Any]:
        """Describe the last verified handshake and current supervised connection.

        Returns:
            Host-side activity and lifecycle information, even after a disconnect.
        """
        supervisor = self._supervisor
        external = self._external is not None
        if supervisor is None:
            return self.metadata._activity.snapshot(
                self.metadata.runtime_kind, self.metadata.startup_state or "stopped"
            )
        if supervisor.failed:
            state = "circuit_open"
        elif self.host.ready:
            state = "ready"
        elif self._handshake is None:
            state = (
                "waiting_connection"
                if isinstance(supervisor, ExternalRunnerSupervisor)
                and supervisor.waiting_for_connection
                else "starting"
            )
        elif external:
            state = "disconnected"
        else:
            state = "restarting"
        status = self.metadata._activity.snapshot(self.metadata.runtime_kind, state)
        handshake = self._handshake
        status["runner"] = {
            "transport": "websocket" if external else "stdio",
            "protocol_version": handshake.protocol_version if handshake else None,
            "sdk_version": handshake.sdk_version if handshake else None,
            "supported_sdk_versions": SUPPORTED_SDK_VERSIONS,
            "last_heartbeat_at": supervisor.last_heartbeat_at,
            "missed_heartbeats": supervisor.missed_heartbeats,
            "restart_count": supervisor.restart_count,
            "next_retry_at": supervisor.next_retry_at,
            "last_exit_code": supervisor.last_exit_code,
        }
        error = supervisor.last_error
        if error and (
            not status["last_error"] or error["at"] > status["last_error"]["at"]
        ):
            status["last_error"] = error.copy()
        return status

    async def reconfigure(self, config: Mapping[str, Any]) -> bool:
        """Apply saved configuration without replacing static registrations.

        Args:
            config: Saved configuration managed by Core.

        Returns:
            Whether the configuration was applied in place.
        """
        if self._supervisor is None:
            return False
        await self._supervisor.reconfigure(dict(config))
        return True

    async def _runner_exited(self) -> None:
        """Revoke only resources tied to the lost Runner generation."""
        # Each client captures its dispatcher before sending startup requests.
        # Invalidate that callback before cleanup yields to another task.
        assert self._supervisor is not None
        self._supervisor.capability_handler = self._connection_handler()
        self.metadata.initialized = self.host.ready = False
        self.host.context.service._remove(self.metadata)
        self.bindings.clear_dynamic()
        await self.host.clear_runner_state()

    async def stop(self) -> None:
        """Release all bindings, including partial registration after startup failure."""
        self.metadata.initialized = self.host.ready = False
        try:
            if self._supervisor is not None:
                try:
                    if self._handshake and self._handshake.components:
                        await self.host.context.service._drain_components()
                finally:
                    await self._supervisor.stop()
        finally:
            self._supervisor = None
            self._handshake = None
            self.bindings.close()
            if self._slot is not None:
                key, token = self._slot
                self._slot = None
                listener = self._listeners[key]
                await listener.unregister(token)
                if listener.empty:
                    await listener.stop()
                    # A new slot may be waiting to rebind after close completes.
                    if listener.empty and self._listeners.get(key) is listener:
                        del self._listeners[key]
            await self.host.clear_runner_state()

    def _mark_circuit_open(self) -> None:
        self.metadata.error = "plugin runner crashed repeatedly; circuit opened (reload the plugin to retry)"
