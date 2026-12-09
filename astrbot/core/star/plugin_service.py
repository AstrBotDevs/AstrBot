import asyncio
import inspect
import math
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astrbot.core.utils.plugin_scope import current_plugin_id, plugin_scope

from .service_contract import declared_service_id, read_service_methods
from .star import StarMetadata

_ServiceMethod = Callable[..., Awaitable[Any]]


class ServiceUnavailableError(RuntimeError):
    """Raised when a plugin service cannot be acquired or has been unloaded."""


@dataclass(slots=True)
class _ServiceHandle:
    _service_id: str
    _provider_id: str
    _methods: dict[str, _ServiceMethod | None]

    def __getattr__(self, name: str) -> _ServiceMethod:
        if name.startswith("_") or name not in self._methods:
            raise AttributeError(name)

        async def call(*args: Any, **kwargs: Any) -> Any:
            # A consumer may keep a bound method across a provider reload.
            method = self._methods[name]
            if method is None:
                raise ServiceUnavailableError(
                    f"Plugin service {self._service_id!r} was unloaded"
                )
            with plugin_scope(self._provider_id):
                return await method(*args, **kwargs)

        return call


@dataclass(slots=True)
class _LifecycleScope:
    owner: StarMetadata | None
    root: Path | None
    pending: dict[str, _ServiceHandle] | None = field(default_factory=dict)


class PluginServiceRegistry:
    """Manage in-process services for one AstrBot plugin context."""

    def __init__(self) -> None:
        self._services: dict[str, tuple[StarMetadata, _ServiceHandle]] = {}
        self._changed = asyncio.Event()
        self._scope: ContextVar[_LifecycleScope | None] = ContextVar(
            "plugin_service_lifecycle", default=None
        )

    @contextmanager
    def _lifecycle(
        self, owner: StarMetadata | None = None, root: Path | None = None
    ) -> Iterator[None]:
        """Run a lifecycle callback and publish its services after it succeeds.

        Args:
            owner: Plugin being initialized, if registration is permitted.
            root: Provider plugin project directory.

        Yields:
            Control to the lifecycle callback.
        """
        scope = _LifecycleScope(owner, root)
        token = self._scope.set(scope)
        try:
            yield
            if owner is not None and scope.pending:
                if duplicates := self._services.keys() & scope.pending.keys():
                    service_id = min(duplicates)
                    raise RuntimeError(
                        f"Plugin service {service_id!r} is already registered"
                    )
                self._services.update(
                    (key, (owner, handle)) for key, handle in scope.pending.items()
                )
                owner.services = sorted(
                    set(owner.services)
                    | {key.rsplit(":", 1)[1] for key in scope.pending}
                )
                self._changed.set()
                self._changed = asyncio.Event()
        finally:
            # Tasks started by initialize() inherit this scope but cannot publish later.
            scope.pending = None
            scope.owner = None
            self._scope.reset(token)

    def _remove(self, owner: StarMetadata) -> None:
        """Revoke all handles belonging to a plugin instance before termination.

        Args:
            owner: Metadata of the plugin instance being removed.
        """
        for key, (provider, handle) in list(self._services.items()):
            if provider is owner:
                handle._methods = dict.fromkeys(handle._methods)
                del self._services[key]

    def provide(self, service_id: str | type, implementation: object) -> None:
        """Register a declared service from the provider's initialize callback.

        Args:
            service_id: Protocol decorated with ``@service_contract``, or a local
                service ID or full ``author/plugin:service-name`` ID for a stub.
            implementation: Object implementing the contract's async methods.

        Raises:
            RuntimeError: If called outside provider initialization or registered twice.
            ValueError: If the contract or the implementation is invalid.
            OSError: If the service contract cannot be read.
        """
        scope = self._scope.get()
        if (
            scope is None
            or scope.owner is None
            or scope.root is None
            or scope.pending is None
        ):
            raise RuntimeError("Plugin services must be provided during initialize()")

        owner = scope.owner
        owner_id = owner.plugin_id
        if isinstance(service_id, str):
            namespace, separator, name = service_id.rpartition(":")
            protocol = None
        else:
            protocol = service_id
            name = declared_service_id(protocol)
            namespace, separator = "", ""
        if (
            owner_id != current_plugin_id.get()
            or (separator and namespace != owner_id)
            or not name
        ):
            raise ValueError(f"Service ID {service_id!r} must belong to {owner_id!r}")
        service_id = f"{owner_id}:{name}"
        if service_id in self._services or service_id in scope.pending:
            raise RuntimeError(f"Plugin service {service_id!r} is already registered")

        if protocol is None and name not in owner.services:
            raise ValueError(f"Plugin {owner_id!r} does not declare service {name!r}")
        if not all(
            value
            and value.isprintable()
            and value == value.strip()
            and "/" not in value
            and ":" not in value
            for value in (owner.author, owner.name)
        ):
            raise ValueError("Expected a plugin author and name without '/' or ':'")

        if protocol is None:
            contract_methods = dict.fromkeys(read_service_methods(scope.root, name))
        else:
            contract_methods = {
                method: value
                for method, value in vars(protocol).items()
                if not method.startswith("_") and inspect.iscoroutinefunction(value)
            }
        methods: dict[str, _ServiceMethod | None] = {}
        for method, declaration in contract_methods.items():
            implementation_method = getattr(implementation, method, None)
            if not inspect.iscoroutinefunction(implementation_method) or (
                declaration is not None
                and getattr(implementation_method, "__func__", implementation_method)
                is declaration
            ):
                raise ValueError(
                    f"Service {service_id!r} must implement async method {method!r}"
                )
            methods[method] = implementation_method
        scope.pending[service_id] = _ServiceHandle(service_id, owner_id, methods)

    async def require(
        self, plugin_id: str, service_id: str, *, timeout: float = 5
    ) -> object:
        """Acquire a handle to a currently registered service or wait for it.

        Args:
            plugin_id: Provider plugin ID in the form ``author/plugin``.
            service_id: Local service ID declared by that plugin.
            timeout: Acquisition deadline in seconds. Zero disables waiting.

        Returns:
            An async service handle that is valid until the provider is unloaded.

        Raises:
            ValueError: If the timeout is negative or non-finite.
            ServiceUnavailableError: If the service is missing at the deadline or
                unavailable while the plugin manager is running a lifecycle callback.
        """
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("Service timeout must be a finite, nonnegative number")
        qualified_id = f"{plugin_id}:{service_id}"
        unavailable = f"Plugin service {qualified_id!r} is unavailable"
        try:
            async with asyncio.timeout(timeout):
                while True:
                    if registered := self._services.get(qualified_id):
                        return registered[1]
                    if (
                        scope := self._scope.get()
                    ) is not None and scope.pending is not None:
                        raise ServiceUnavailableError(
                            f"{unavailable} during a lifecycle callback"
                        )
                    if timeout == 0:
                        raise ServiceUnavailableError(unavailable)
                    await self._changed.wait()
        except TimeoutError as exc:
            raise ServiceUnavailableError(
                f"{unavailable} after {timeout:g} seconds"
            ) from exc

    def probe(self, plugin_id: str, service_id: str) -> bool:
        """Check current availability without waiting or invoking the provider.

        Args:
            plugin_id: Provider plugin ID in the form ``author/plugin``.
            service_id: Local service ID declared by that plugin.

        Returns:
            Whether the requested service is registered.
        """
        return f"{plugin_id}:{service_id}" in self._services
