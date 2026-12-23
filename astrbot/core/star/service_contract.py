import inspect
import keyword
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_SERVICE_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_SERVICE_ID_ATTR = "__astrbot_service_id__"
_REQUIREMENTS_ATTR = "__astrbot_service_requirements__"


@dataclass(frozen=True, slots=True)
class ServiceRequirement:
    """A required service and the component field that receives its handle."""

    field: str
    plugin_id: str
    service_id: str


def requires_services[Component](
    requirements: Sequence[ServiceRequirement],
) -> Callable[[type[Component]], type[Component]]:
    """Declare the services required by a component attached during initialization.

    Args:
        requirements: Services to inject together into distinct component fields.

    Returns:
        A decorator that records the requirements on the component class.

    Raises:
        ValueError: If a field, plugin ID, or service ID is invalid or a field repeats.
    """
    declared = tuple(requirements)
    if not declared:
        raise ValueError("Declare at least one service requirement")
    for requirement in declared:
        if (
            not requirement.field.isidentifier()
            or keyword.iskeyword(requirement.field)
            or requirement.field.startswith("__")
        ):
            raise ValueError(f"Invalid service field: {requirement.field!r}")
        author, separator, plugin = requirement.plugin_id.partition("/")
        if not separator or not all(
            part
            and part.isprintable()
            and part == part.strip()
            and "/" not in part
            and ":" not in part
            and part == part.lower()
            for part in (author, plugin)
        ):
            raise ValueError(f"Invalid plugin ID: {requirement.plugin_id!r}")
        if not _SERVICE_NAME.fullmatch(requirement.service_id):
            raise ValueError(f"Invalid service name: {requirement.service_id!r}")

    def decorate(component: type[Component]) -> type[Component]:
        combined = (*component_requirements(component), *declared)
        if len({requirement.field for requirement in combined}) != len(combined):
            raise ValueError("Each required service must use a distinct field")
        setattr(component, _REQUIREMENTS_ATTR, combined)
        return component

    return decorate


def component_requirements(component: type) -> tuple[ServiceRequirement, ...]:
    """Read the requirements declared on a component class.

    Args:
        component: The component class to inspect.

    Returns:
        The declared requirements, or an empty tuple.
    """
    return getattr(component, _REQUIREMENTS_ATTR, ())


def service_contract[Contract](
    service_id: str,
) -> Callable[[type[Contract]], type[Contract]]:
    """Declare the local service ID for a protocol.

    Args:
        service_id: Local service ID in lowercase kebab case.

    Returns:
        A decorator that marks the protocol and returns it unchanged.

    Raises:
        ValueError: If the ID or protocol declaration is invalid.
    """
    if not _SERVICE_NAME.fullmatch(service_id):
        raise ValueError(
            f"Invalid service name: {service_id!r}. Use lowercase kebab case."
        )

    def decorate(contract: type[Contract]) -> type[Contract]:
        if Protocol not in contract.__bases__ or _SERVICE_ID_ATTR in vars(contract):
            raise ValueError(
                "Declare a service on a class inheriting directly from Protocol"
            )
        methods = [
            method
            for name, method in vars(contract).items()
            if not name.startswith("_")
        ]
        if (
            not methods
            or any(not inspect.iscoroutinefunction(method) for method in methods)
            or any(
                not name.startswith("_")
                for name in getattr(contract, "__annotations__", {})
            )
        ):
            raise ValueError(
                "A service protocol must declare only public async methods"
            )
        setattr(contract, _SERVICE_ID_ATTR, service_id)
        return contract

    return decorate


def declared_service_id(contract: type) -> str:
    """Read the ID declared on a service protocol.

    Args:
        contract: The decorated protocol class, such as `EchoService`.

    Returns:
        The local service ID.

    Raises:
        ValueError: If the class has no service declaration of its own.
    """
    service_id = vars(contract).get(_SERVICE_ID_ATTR)
    if not isinstance(service_id, str):
        raise ValueError(
            "Pass the protocol decorated with @service_contract to provide()"
        )
    return service_id


def discover_service_names(root: Path) -> list[str]:
    """Find service declarations by their type stub paths.

    Args:
        root: Provider plugin project directory.

    Returns:
        Sorted names with a stub at ``contract/<service>/__init__.pyi``.
    """
    return sorted(
        stub.parent.name
        for stub in (root / "contract").glob("*/__init__.pyi")
        if _SERVICE_NAME.fullmatch(stub.parent.name) and stub.is_file()
    )
