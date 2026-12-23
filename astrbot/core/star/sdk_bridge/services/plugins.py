from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import CapabilityDenied, NotFound

from astrbot.core.star.star import star_registry

from ..convert import to_sdk_plugin_info

if TYPE_CHECKING:
    from astrbot_plugin.capabilities import CapabilityGrant


class PluginReloadService:
    """Permit a Host-approved caller to reload a specific installed plugin."""

    capability_id = "plugin.reload"

    def __init__(
        self,
        plugin_id: str,
        grant: CapabilityGrant | None,
        reload_plugin: Callable[[str], Awaitable[tuple[bool, str | None]]],
        ready: Callable[[], bool],
    ) -> None:
        self._plugin_id = plugin_id
        self._grant = grant
        self._reload_plugin = reload_plugin
        self._ready = ready

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        if operation != "reload":
            raise NotFound(f"unknown plugin operation: {operation}")
        target = payload.get("plugin_id")
        grant = self._grant
        if (
            not grant
            or not isinstance(target, str)
            or target == self._plugin_id
            or target not in grant.scope.get("targets", ())
        ):
            raise CapabilityDenied("plugin reload target is not permitted")
        if not self._ready():
            raise CapabilityDenied("Cannot reload during a plugin lifecycle operation")
        try:
            success, error = await self._reload_plugin(target)
        except PermissionError as exc:
            raise CapabilityDenied(str(exc)) from exc
        return {"success": success, "error": error}


class PluginInspectService:
    """Serve the plugin.inspect capability over the plugin registry."""

    capability_id = "plugin.inspect"

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve get/list operations against installed plugin metadata."""
        if operation == "get":
            plugin_id = str(payload.get("plugin_id", "")).lower()
            for metadata in star_registry:
                if metadata.plugin_id == plugin_id:
                    return {"plugin": to_sdk_plugin_info(metadata)}
            return {"plugin": None}
        if operation == "list":
            return {
                "plugins": [to_sdk_plugin_info(metadata) for metadata in star_registry],
            }
        raise NotFound(f"unknown plugin operation: {operation}")
