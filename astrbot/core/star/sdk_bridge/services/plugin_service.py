from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from astrbot_sdk.errors import CapabilityDenied, InvalidRequest, ServiceUnavailableError

from astrbot.core.star.plugin_service import ServiceUnavailableError as CoreUnavailable
from astrbot.core.star.service_contract import (
    ServiceRequirement,
    validate_service_requirements,
)
from astrbot.core.utils.plugin_scope import plugin_scope

if TYPE_CHECKING:
    from astrbot_sdk.runtime.stdio_client import PluginHandshake

    from astrbot.core.star.star import StarMetadata

    from ..host import PluginHost


def _descriptor(handle: Any) -> dict[str, Any]:
    """Describe a single registration without exposing the provider instance."""
    return {
        "plugin_id": handle._provider_id,
        "service_id": handle._service_id.rsplit(":", 1)[1],
        "generation": handle._generation,
        "methods": list(handle._methods),
    }


class _Component:
    def __init__(self, client: Any, index: int, fields: list[str]) -> None:
        self.client = client
        self.index = index
        self.fields = fields

    async def on_services_ready(self) -> None:
        handles = {
            name: _descriptor(getattr(self, f"dependency_{i}"))
            for i, name in enumerate(self.fields)
        }
        await self.client.invoke_service(component=self.index, handles=handles)

    async def on_services_lost(self) -> None:
        if self.client.is_running:
            await self.client.invoke_service(component=self.index, handles=None)


class ServiceCallService:
    """Bridge only methods published through Core's service registry."""

    capability_id = "service.call"

    def __init__(self, host: PluginHost) -> None:
        self.host = host

    def publish(self, owner: StarMetadata, handshake: PluginHandshake) -> None:
        """Stage a Runner's contracts and subscriptions in one lifecycle scope.

        Args:
            owner: Verified Host metadata for this installation.
            handshake: Service declarations from the initialized Runner.
        """
        if not handshake.services and not handshake.components:
            return
        if owner.plugin_id != self.host.plugin_id:
            raise InvalidRequest("Service owner does not match the installed plugin")
        if handshake.services and not self.host.grants.has("service.provide"):
            raise CapabilityDenied("service.provide was not granted")
        if handshake.components and not self.host.grants.has("service.call"):
            raise CapabilityDenied("service.call was not granted")
        registry = self.host.context.service
        client = self.host.client()

        async def invoke(key: str, name: str, /, *args: Any, **kwargs: Any) -> Any:
            return await client.invoke_service(
                service_id=key, method=name, args=list(args), kwargs=kwargs
            )

        with plugin_scope(owner.plugin_id), registry._lifecycle(owner):
            services = []
            for key, names in handshake.services:
                if (
                    not isinstance(names, list)
                    or not all(isinstance(name, str) for name in names)
                    or len(set(names)) != len(names)
                ):
                    raise InvalidRequest("Invalid service methods")
                services.append(
                    (key, {name: partial(invoke, key, name) for name in names})
                )
            if services:
                try:
                    registry._provide_methods(services)
                except ValueError as exc:
                    raise InvalidRequest(str(exc)) from exc

            for index, items in enumerate(handshake.components):
                if not isinstance(items, list) or not all(
                    isinstance(item, dict) for item in items
                ):
                    raise InvalidRequest("Invalid service component")
                try:
                    requirements = [
                        ServiceRequirement(
                            item["field"], item["plugin_id"], item["service_id"]
                        )
                        for item in items
                    ]
                    validate_service_requirements(requirements)
                except (KeyError, ValueError) as exc:
                    raise InvalidRequest(f"Invalid service component: {exc}") from exc
                # Keep untrusted field names separate from the Host object's
                # attributes, including the client and its lifecycle callbacks.
                component = _Component(
                    client, index, [item.field for item in requirements]
                )
                registry._attach_component(
                    component,
                    [
                        ServiceRequirement(
                            f"dependency_{i}", item.plugin_id, item.service_id
                        )
                        for i, item in enumerate(requirements)
                    ],
                )

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Resolve each call against the live generation to reject stale handles."""
        registry = self.host.context.service
        plugin_id, key = payload.get("plugin_id"), payload.get("service_id")
        if (
            not isinstance(plugin_id, str)
            or not isinstance(key, str)
            or ":" in plugin_id
            or ":" in key
        ):
            raise InvalidRequest("Invalid plugin or service ID")
        if operation == "probe":
            return registry.probe(plugin_id, key)
        if operation not in ("require", "call"):
            raise InvalidRequest("Invalid service operation")
        timeout = (
            payload.get("timeout", 5)
            if operation == "require" and self.host.ready
            else 0
        )
        try:
            handle = await registry.require(plugin_id, key, timeout=timeout)
            if operation == "require":
                return _descriptor(handle)
            if handle._generation != payload.get("generation"):
                raise ServiceUnavailableError("Plugin service was unloaded")
            name = payload.get("method")
            if (
                not isinstance(name, str)
                or name.startswith("_")
                or name not in handle._methods
            ):
                raise InvalidRequest("Unknown service method")
            args, kwargs = payload.get("args"), payload.get("kwargs")
            if not isinstance(args, list) or not isinstance(kwargs, dict):
                raise InvalidRequest("Invalid service arguments")
            return await getattr(handle, name)(*args, **kwargs)
        except CoreUnavailable as exc:
            raise ServiceUnavailableError(str(exc)) from exc
