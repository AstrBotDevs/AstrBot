"""Manage one installed SDK plugin across Runner connections."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import HostUnavailable, InvalidRequest

from astrbot.core import logger
from astrbot.core.skills.skill_manager import discover_local_skills
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from ..plugin_data import prepare_plugin_data
from ..sdk_bridge.bindings import PluginBindings
from ..sdk_bridge.host import PluginHost
from ..sdk_bridge.policy import resolve_grants
from ..sdk_bridge.resources import ResourceCache
from ..sdk_bridge.services.assets import AssetStore
from ..sdk_bridge.session import PluginSession
from ..sdk_bridge.views import SDKViews

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping

    from astrbot_plugin.runtime.client import PluginClient, PluginHandshake

    from astrbot.core.star.context import Context

    from ..sdk_bridge.supervisor import RunnerSupervisor
    from .base import PluginLoadCandidate


def _asset_root() -> Path:
    """Return the shared asset root below the AstrBot data directory."""
    return Path(get_astrbot_data_path()) / "sdk_assets"


class SDKPluginRuntime:
    """Publish one installation through its assigned SDK session."""

    def __init__(
        self,
        context: Context,
        candidate: PluginLoadCandidate,
        *,
        config_dir: Path,
        config: Any,
        reload_plugin: Callable[[str], Awaitable[tuple[bool, str | None]]],
        inactive_tools: Iterable[str],
        supervisor: RunnerSupervisor,
    ) -> None:
        """Prepare the Host for one installation without launching the Runner.

        Args:
            context: Core services available to the plugin.
            candidate: Discovered SDK installation with validated metadata.
            config_dir: Directory containing the Host's grant policy.
            config: Saved configuration for this Runner.
            reload_plugin: Manager callback for authorized reload requests.
            inactive_tools: Disabled tool names from the Host.
            supervisor: Owner of the assigned Runner's resources.
        """
        metadata = candidate.manifest
        assert metadata is not None and metadata.module_path
        grants = resolve_grants(
            metadata, candidate.declaration, candidate.external, config_dir
        )
        self.root = candidate.directory
        self.metadata = metadata
        self._inactive_tools = inactive_tools
        self._handshake: PluginHandshake | None = None
        self.host = PluginHost(
            plugin_id=metadata.plugin_id,
            module_path=metadata.module_path,
            context=context,
            grants=grants,
            assets=AssetStore(_asset_root(), metadata.plugin_id),
            client=self._client,
            transfer_dir=lambda: self.session.supervisor.runner.transfer_dir,
            logger=logger,
            reload_plugin=reload_plugin,
        )
        self.session = PluginSession(
            supervisor,
            self.root,
            grants=grants,
            config=config,
            capability_handler=self.host.dispatch,
            on_connected=self._publish_connection,
            on_circuit_open=self._mark_circuit_open,
            on_runner_exit=self._runner_exited,
        )
        self.bindings = PluginBindings(self.host)
        self.host.build_services(self.bindings)
        self._declared_views = metadata.views
        self._cache = (
            ResourceCache(_asset_root(), self.root.name, metadata.plugin_id)
            if metadata._external
            else None
        )
        self.views = SDKViews(self._client, self._cache)

    def _client(self) -> PluginClient:
        """Resolve the live connection without retaining a previous client."""
        return self.session.require_client()

    async def start(self) -> None:
        """Publish the installation after verifying the first handshake."""
        if not self.metadata._external:
            prepare_plugin_data(self.root, self.metadata.plugin_id)
        await self.session.start()

    async def _publish_connection(self, current: PluginHandshake) -> None:
        """Refresh connection resources before making the plugin available.

        Args:
            current: Handshake from the newly connected Runner.

        Raises:
            InvalidRequest: Static registrations changed across a reconnect.
            HostUnavailable: The connection expired during synchronization.
        """
        client = self._client()
        if client.handshake is not current:
            raise HostUnavailable("Runner connection expired")
        if self._handshake is None:
            name = current.name.lower() if self.metadata._external else current.name
            if current.plugin_id != self.host.plugin_id or name != self.metadata.name:
                raise InvalidRequest(
                    f"Unexpected Runner identity for {self.host.plugin_id}"
                )
            # Keep the host's registered name stable for clients that listed
            # this plugin before the external Runner connected.
            self.metadata.version = current.version
        elif self._handshake != current:
            raise InvalidRequest(
                "Runner identity or declarations changed; reload the plugin"
            )

        if self._handshake is None or self._cache is not None:
            self.metadata.views = self._declared_views
            await self.views.load(self.root, self.metadata, current)
        skills = None
        if self._cache is not None:
            # Even when the grant is withdrawn, prune any previous downloads.
            synced = await self._cache.sync_skills(client, current.skills)
            await asyncio.to_thread(
                self._cache.prune, synced, {f.digest for f in self.views.files.values()}
            )
            if "skill.provide" in current.capabilities:
                skills = synced
        elif self.host.grants.has("skill.provide"):
            skills = await asyncio.to_thread(
                discover_local_skills, self.root, current.name, sdk=True
            )

        if self._client() is not client:
            raise HostUnavailable("Runner connection expired")
        if self._handshake is None:
            self.bindings.publish(current, self.metadata, self._inactive_tools)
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
        await self._set_skills(skills)

    async def _set_skills(self, directories: dict[str, Path] | None) -> None:
        """Refresh existing sandbox snapshots on publication or withdrawal.

        Args:
            directories: Local or synchronized directories, or None on withdrawal.
        """
        previous = self.metadata.skills
        self.metadata.skills = directories
        if (previous or {}) == (directories or {}):
            return
        from astrbot.core.astr_agent_runtime.computer.computer_client import (
            sync_skills_to_active_sandboxes,
        )

        await sync_skills_to_active_sandboxes()

    def get_status(self) -> dict[str, Any]:
        """Describe the last verified handshake and current supervised connection.

        Returns:
            Host-side activity and lifecycle information, even after a disconnect.
        """
        state = self.session.state(
            ready=self.host.ready, published=self._handshake is not None
        )
        status = self.metadata._activity.snapshot(self.metadata.runtime_kind, state)
        self.session.update_status(status, self._handshake)
        return status

    async def reconfigure(self, config: Mapping[str, Any]) -> bool:
        """Apply saved configuration without replacing static registrations.

        Args:
            config: Saved configuration managed by Core.

        Returns:
            Whether the configuration was applied in place.
        """
        if self.session.stopping:
            return False
        await self.session.reconfigure(dict(config))
        return True

    async def _runner_exited(self) -> None:
        """Revoke only resources tied to the lost Runner generation."""
        self.metadata.initialized = self.host.ready = False
        self.host.context.service._remove(self.metadata)
        self.bindings.clear_dynamic()
        await self.host.clear_runner_state()
        await self._set_skills(None)

    async def stop(self) -> None:
        """Release all bindings, including partial registration after startup failure."""
        self.metadata.initialized = self.host.ready = False
        try:
            try:
                if self._handshake and self._handshake.components:
                    await self.host.context.service._drain_components()
            finally:
                await self.session.stop()
        finally:
            self._handshake = None
            self.bindings.close()
            await self.host.clear_runner_state()
            await self._set_skills(None)

    def _mark_circuit_open(self) -> None:
        self.metadata.error = "plugin runner crashed repeatedly; circuit opened (reload the plugin to retry)"
