import ast
import inspect
import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

_SERVICE_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_SERVICE_ID_ATTR = "__astrbot_service_id__"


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


def read_service_methods(root: Path, name: str) -> tuple[str, ...]:
    """Read a declared service contract without importing plugin code.

    Args:
        root: Provider plugin project directory.
        name: Name of the service to read.

    Returns:
        The service's public async method names.

    Raises:
        ValueError: If the service name or stub contents are invalid.
        OSError: If the stub cannot be read.
    """
    if not _SERVICE_NAME.fullmatch(name):
        raise ValueError(f"Invalid service name: {name!r}. Use lowercase kebab case.")

    stub_path = root / "contract" / name / "__init__.pyi"
    stub = stub_path.read_text(encoding="utf-8-sig")
    try:
        module = ast.parse(stub, filename=str(stub_path))
    except SyntaxError as exc:
        raise ValueError(f"Invalid type stub {stub_path}: {exc.msg}") from exc
    protocols = [
        node
        for node in module.body
        if isinstance(node, ast.ClassDef)
        and len(node.bases) == 1
        and ast.unparse(node.bases[0]) in {"Protocol", "typing.Protocol"}
    ]
    if len(protocols) != 1:
        raise ValueError(
            f"{stub_path} must declare one class inheriting typing.Protocol"
        )
    methods = []
    for node in protocols[0].body:
        if isinstance(node, ast.AsyncFunctionDef) and not node.name.startswith("_"):
            if node.name not in methods:
                methods.append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.Assign, ast.AnnAssign)):
            raise ValueError(
                f"{stub_path} may only expose async methods in its Protocol"
            )
    if not methods:
        raise ValueError(f"{stub_path} must declare at least one public async method")
    return tuple(methods)
