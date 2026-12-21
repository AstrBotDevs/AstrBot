import asyncio
import inspect
import logging
import math
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from astrbot.core.utils.plugin_scope import (
    PluginInvocation,
    current_plugin_id,
    plugin_scope,
)

from .service_contract import (
    ServiceRequirement,
    component_requirements,
    declared_service_id,
    validate_service_id,
)
from .star import StarMetadata

_ServiceMethod = Callable[..., Awaitable[Any]]
_ComponentHook = Callable[[], Awaitable[None]]
logger = logging.getLogger("astrbot")


class ServiceUnavailableError(RuntimeError):
    """Raised when a plugin service cannot be acquired or has been unloaded."""


@dataclass(slots=True)
class _ServiceHandle:
    _service_id: str
    _provider_id: str
    _methods: dict[str, _ServiceMethod | None]
    _generation: str = field(default_factory=lambda: uuid4().hex, init=False)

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
            invocation = PluginInvocation(
                self._provider_id, f"{self._service_id}.{name}"
            )
            with invocation, invocation.scope():
                return await method(*args, **kwargs)

        return call


@dataclass(slots=True)
class _AttachedComponent:
    owner: StarMetadata
    instance: object
    requirements: dict[str, str]
    ready: _ComponentHook | None
    lost: _ComponentHook | None
    handles: dict[str, _ServiceHandle] = field(default_factory=dict)
    attached: bool = True
    task: asyncio.Task[None] | None = None


@dataclass(slots=True)
class _LifecycleScope:
    owner: StarMetadata | None
    pending: dict[str, _ServiceHandle] | None = field(default_factory=dict)
    components: dict[int, _AttachedComponent] = field(default_factory=dict)


class PluginServiceRegistry:
    """Manage native and remote services for one AstrBot plugin context."""

    def __init__(self) -> None:
        self._services: dict[str, tuple[StarMetadata, _ServiceHandle]] = {}
        self._components: dict[int, _AttachedComponent] = {}
        self._changed = asyncio.Event()
        self._scope: ContextVar[_LifecycleScope | None] = ContextVar(
            "plugin_service_lifecycle", default=None
        )

    @contextmanager
    def _lifecycle(self, owner: StarMetadata | None = None) -> Iterator[None]:
        """Publish registrations and attachments after a successful initialization.

        Args:
            owner: Plugin being initialized, if registration is permitted.

        Yields:
            Control to the lifecycle callback.
        """
        scope = _LifecycleScope(owner)
        token = self._scope.set(scope)
        try:
            yield
            if owner is not None and scope.pending is not None:
                if duplicates := self._services.keys() & scope.pending.keys():
                    service_id = min(duplicates)
                    raise RuntimeError(
                        f"Plugin service {service_id!r} is already registered"
                    )
                if self._components.keys() & scope.components.keys():
                    raise RuntimeError("Service component is already attached")
                self._services.update(
                    (key, (owner, handle)) for key, handle in scope.pending.items()
                )
                if scope.pending:
                    owner.services = sorted(
                        set(owner.services)
                        | {key.rsplit(":", 1)[1] for key in scope.pending}
                    )
                    self._changed.set()
                    self._changed = asyncio.Event()
                self._components.update(scope.components)
                self._schedule_components(scope.pending.keys(), scope.components.keys())
        finally:
            # Tasks started by initialize() inherit this scope but cannot publish later.
            scope.pending = None
            scope.components.clear()
            scope.owner = None
            self._scope.reset(token)

    def _remove(self, owner: StarMetadata) -> None:
        """Revoke all handles belonging to a plugin instance before termination.

        Args:
            owner: Metadata of the plugin instance being removed.
        """
        removed = set()
        for key, (provider, handle) in list(self._services.items()):
            if provider is owner:
                handle._methods = dict.fromkeys(handle._methods)
                del self._services[key]
                removed.add(key)
        detached = set()
        for key, component in self._components.items():
            if component.owner is owner and component.attached:
                component.attached = False
                detached.add(key)
        self._schedule_components(removed, detached)

    def provide(self, *registrations: tuple[type[object], object]) -> None:
        """Stage service registrations from the provider's initialize callback.

        Args:
            registrations: Pairs of a protocol decorated with `@service_contract`
                and an object implementing its async methods.

        Raises:
            RuntimeError: If called outside provider initialization or registered twice.
            ValueError: If the contract or the implementation is invalid.
        """

        # Resolve implementations only after the registry has checked the owner.
        def implementations() -> Iterator[tuple[str, dict[str, _ServiceMethod | None]]]:
            for registration in registrations:
                if not isinstance(registration, tuple) or len(registration) != 2:
                    raise ValueError(
                        "Pass each registration as (contract, implementation)"
                    )
                contract, implementation = registration
                if not isinstance(contract, type):
                    raise ValueError("The service contract must be a protocol class")
                key = declared_service_id(contract)
                methods: dict[str, _ServiceMethod | None] = {}
                for name, declaration in vars(contract).items():
                    if name.startswith("_") or not inspect.iscoroutinefunction(
                        declaration
                    ):
                        continue
                    method = getattr(implementation, name, None)
                    # Inheriting the protocol stub does not implement the method.
                    methods[name] = (
                        None
                        if getattr(method, "__func__", method) is declaration
                        else method
                    )
                yield key, methods

        self._provide_methods(implementations())

    def _provide_methods(
        self, registrations: Iterable[tuple[str, Mapping[str, _ServiceMethod | None]]]
    ) -> None:
        """Stage a batch of local methods or runtime proxies for the active owner.

        Args:
            registrations: Local service IDs and their public async methods.

        Raises:
            RuntimeError: Registration is outside initialization or duplicated.
            ValueError: The owner, service ID or method map is invalid.
        """
        scope = self._scope.get()
        if scope is None or scope.owner is None or scope.pending is None:
            raise RuntimeError("Plugin services must be provided during initialize()")

        owner = scope.owner
        owner_id = owner.plugin_id
        if owner_id != current_plugin_id.get():
            raise ValueError(f"Only {owner_id!r} may register services in this scope")
        if not all(
            value
            and value.isprintable()
            and value == value.strip()
            and "/" not in value
            and ":" not in value
            for value in (owner.author, owner.name)
        ):
            raise ValueError("Expected a plugin author and name without '/' or ':'")

        pending: dict[str, _ServiceHandle] = {}
        for key, methods in registrations:
            validate_service_id(key)
            service_id = f"{owner_id}:{key}"
            if (
                service_id in self._services
                or service_id in scope.pending
                or service_id in pending
            ):
                raise RuntimeError(
                    f"Plugin service {service_id!r} is already registered"
                )
            if not methods:
                raise ValueError(
                    f"Service {service_id!r} must declare public async methods"
                )
            for name, method in methods.items():
                if (
                    not isinstance(name, str)
                    or name.startswith("_")
                    or not name.isidentifier()
                    or not inspect.iscoroutinefunction(method)
                ):
                    raise ValueError(
                        f"Service {service_id!r} must implement async method {name!r}"
                    )
            pending[service_id] = _ServiceHandle(service_id, owner_id, dict(methods))
        scope.pending.update(pending)

    def attach(self, component: object) -> None:
        """Attach a component to this plugin instance during initialization.

        Args:
            component: An instance of a class decorated with `@requires_services`.
                Optional async hooks are `on_services_ready()` and `on_services_lost()`.

        Raises:
            RuntimeError: If called outside initialization or another owner attached it.
            ValueError: If the component or its hooks are invalid.
        """
        self._attach_component(component, component_requirements(type(component)))

    def _attach_component(
        self, component: object, requirements: Sequence[ServiceRequirement]
    ) -> None:
        """Stage an instance with requirements from a contract or runtime.

        Args:
            component: Target of handle injection and lifecycle callbacks.
            requirements: Validated fields and the services they require.

        Raises:
            RuntimeError: The component is already attached or lacks an active owner.
            ValueError: The component has no requirements or an invalid hook.
        """
        scope = self._scope.get()
        if (
            scope is None
            or scope.owner is None
            or scope.pending is None
            or scope.owner.plugin_id != current_plugin_id.get()
        ):
            raise RuntimeError(
                "Service components must be attached during initialize()"
            )

        key = id(component)
        if key in scope.components:
            return
        if mounted := self._components.get(key):
            if mounted.owner is scope.owner and mounted.attached:
                return
            raise RuntimeError("Service component is already attached")
        if not requirements:
            raise ValueError("Attach an instance with @requires_services declarations")
        ready = getattr(component, "on_services_ready", None)
        lost = getattr(component, "on_services_lost", None)
        for name, hook in (("on_services_ready", ready), ("on_services_lost", lost)):
            if hook is not None and not inspect.iscoroutinefunction(hook):
                raise ValueError(f"{name} must be async")
        scope.components[key] = _AttachedComponent(
            owner=scope.owner,
            instance=component,
            requirements={
                requirement.field: f"{requirement.plugin_id}:{requirement.service_id}"
                for requirement in requirements
            },
            ready=ready,
            lost=lost,
        )

    def _schedule_components(
        self, changed: Collection[str], affected: Collection[int]
    ) -> None:
        if not changed and not affected:
            return
        for key, component in self._components.items():
            if (
                key in affected
                or any(
                    service in changed for service in component.requirements.values()
                )
            ) and (component.task is None or component.task.done()):
                component.task = asyncio.create_task(
                    self._reconcile_component(component),
                    name=f"plugin-services:{component.owner.plugin_id}",
                )

    async def _reconcile_component(self, component: _AttachedComponent) -> None:
        with plugin_scope(component.owner.plugin_id):
            while True:
                available = {
                    field_name: entry[1]
                    for field_name, service_id in component.requirements.items()
                    if component.attached and (entry := self._services.get(service_id))
                }
                if component.handles and any(
                    available.get(field_name) is not handle
                    for field_name, handle in component.handles.items()
                ):
                    for field_name in component.handles:
                        with suppress(AttributeError):
                            delattr(component.instance, field_name)
                    component.handles.clear()
                    hook = component.lost
                    hook_name = "on_services_lost"
                elif not component.handles and len(available) == len(
                    component.requirements
                ):
                    try:
                        for field_name, handle in available.items():
                            setattr(component.instance, field_name, handle)
                            component.handles[field_name] = handle
                    except Exception:
                        for field_name in component.handles:
                            with suppress(AttributeError):
                                delattr(component.instance, field_name)
                        component.handles.clear()
                        logger.exception(
                            "Failed to inject services for plugin %s",
                            component.owner.plugin_id,
                        )
                        return
                    hook = component.ready
                    hook_name = "on_services_ready"
                else:
                    if not component.attached:
                        self._components.pop(id(component.instance), None)
                    return

                if hook is not None:
                    try:
                        call = PluginInvocation(
                            component.owner.plugin_id, hook_name, component.owner
                        )
                        with call, call.scope():
                            await hook()
                    except asyncio.CancelledError:
                        # A lost hook may await a background task it just cancelled.
                        task = asyncio.current_task()
                        if task is not None and task.cancelling():
                            raise
                    except Exception:
                        logger.exception(
                            "Service component hook %s failed for plugin %s",
                            hook_name,
                            component.owner.plugin_id,
                        )

    async def _drain_components(self) -> None:
        current = asyncio.current_task()
        tasks = [
            component.task
            for component in self._components.values()
            if component.task is not None
            and component.task is not current
            and not component.attached
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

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
