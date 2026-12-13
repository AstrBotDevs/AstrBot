"""Publish per-installation Core registrations and revoke them on teardown."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from astrbot_sdk.errors import CapabilityDenied, InvalidRequest
from astrbot_sdk.registration import HandlerKind, HandlerSpec

from astrbot.core.star.star_handler import StarHandlerMetadata, star_handlers_registry

from .handlers import build_handler, make_tool_stub
from .services.tools import ToolRegisterService
from .services.web import WebRouteService

if TYPE_CHECKING:
    from collections.abc import Iterable

    from astrbot_sdk.runtime.stdio_client import PluginHandshake

    from astrbot.core.star.star import StarMetadata

    from .host import PluginHost


class PluginBindings:
    """Own Core handlers, tools and routes for one plugin installation."""

    def __init__(self, host: PluginHost) -> None:
        self._host = host
        self._handlers: list[StarHandlerMetadata] = []
        self.tools = ToolRegisterService(
            host.module_path, partial(make_tool_stub, host)
        )
        self.web = WebRouteService(host.context.registered_web_apis, host.client)

    def publish(
        self,
        handshake: PluginHandshake,
        metadata: StarMetadata,
        inactive_tools: Iterable[str],
    ) -> None:
        """Validate and register static declarations, rolling back partial startup.

        Args:
            handshake: Runner declarations received on the first connection.
            metadata: Core record of this installation.
            inactive_tools: Disabled tool names from the Host.

        Raises:
            CapabilityDenied: A registration was not authorized by the Host.
            InvalidRequest: An invalid declaration or ownership conflict was found.
        """
        self.tools.enabled = metadata.activated
        self.tools.inactive_names = set(inactive_tools)
        try:
            if handshake.web_routes and not self._host.grants.has("web.route"):
                raise CapabilityDenied("web.route was not granted")
            for route in handshake.web_routes:
                self.web.register_route(
                    route["route"],
                    route["methods"],
                    str(route.get("description") or ""),
                )

            for descriptor in handshake.handlers:
                if descriptor.kind.value.startswith("lifecycle."):
                    continue
                required = HandlerSpec(descriptor.kind).required_capability
                if required and not self._host.grants.has(required):
                    raise CapabilityDenied(f"{required} was not granted")
                handler = build_handler(self._host, descriptor)
                key = handler.handler_full_name
                if star_handlers_registry.get_handler_by_full_name(key) is not None:
                    raise InvalidRequest(f"Handler already registered: {key}")
                if descriptor.kind is HandlerKind.TOOL:
                    self.tools.register(
                        handler.handler_name,
                        [
                            {
                                "type": str(param["type"]),
                                "name": str(param["name"]),
                                "description": str(param.get("description", "")),
                            }
                            for param in descriptor.details.get("params", [])
                        ],
                        handler.desc,
                        handler.handler,
                    )
                self._handlers.append(handler)
                star_handlers_registry.append(handler)
            metadata.star_handler_full_names = [
                h.handler_full_name for h in self._handlers
            ]
        except Exception:
            self.close()
            raise

    def activate_dynamic(self) -> None:
        """Commit Runner startup tools after validating the connection."""
        self.tools.activate_dynamic()

    def clear_dynamic(self) -> None:
        """Drop only resources tied to the disconnected Runner."""
        self.tools.clear(dynamic_only=True)
        self.web.clear_requests()

    def close(self) -> None:
        """Release exactly this installation's registrations, including partial startup."""
        for handler in self._handlers:
            star_handlers_registry.remove(handler)
        self._handlers.clear()
        self.tools.clear()
        self.web.unregister_all()
