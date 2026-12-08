import ast
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .star import PLUGIN_METADATA_FILENAMES, StarMetadata


@dataclass(frozen=True, slots=True)
class ServiceContract:
    """A service interface read from a plugin release's type stub."""

    plugin_id: str
    methods: tuple[str, ...]


def read_service_contract(root: Path, name: str) -> ServiceContract:
    """Read a declared service contract without importing plugin code.

    Args:
        root: Provider plugin project directory.
        name: Name of the service declared in plugin metadata.

    Returns:
        The provider's plugin ID and the service's public async methods.

    Raises:
        ValueError: If metadata or a selected contract is missing or invalid.
        OSError: If a metadata file or stub cannot be read.
    """
    metadata_path = next(
        (root / name for name in PLUGIN_METADATA_FILENAMES if (root / name).is_file()),
        None,
    )
    if metadata_path is None:
        raise ValueError(f"Missing plugin metadata in {root}")
    try:
        metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid plugin metadata in {metadata_path}") from exc
    if not isinstance(metadata, dict) or not all(
        isinstance(value := metadata.get(key), str)
        and value
        and value.isprintable()
        and value == value.strip()
        and "/" not in value
        and ":" not in value
        for key in ("author", "name")
    ):
        raise ValueError(
            f"Expected a plugin author and name without '/' or ':' in {metadata_path}"
        )

    plugin_id = StarMetadata(name=metadata["name"], author=metadata["author"]).plugin_id
    declared = metadata.get("services")
    if not isinstance(declared, list) or not declared:
        raise ValueError(f"Expected a list of service names in {metadata_path}")
    if name not in declared:
        raise ValueError(f"Service {name!r} is not declared in {metadata_path}")
    if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name):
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
    return ServiceContract(plugin_id, tuple(methods))
