import ast
import keyword
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from .star import PLUGIN_METADATA_FILENAMES, StarMetadata


@dataclass(frozen=True, slots=True)
class ServiceContract:
    """A service interface read from a plugin release's type stub."""

    plugin_id: str
    name: str
    methods: tuple[str, ...]
    stub: str

    @property
    def stub_path(self) -> Path:
        """Return the stub's relative path under the consumer's typings directory."""
        # Keep ordinary identifiers readable and encode any other component reversibly.
        parts = [*self.plugin_id.split("/"), self.name.replace("-", "_")]
        return Path(
            "plugin",
            *(
                part
                if part.isascii()
                and part.isidentifier()
                and not keyword.iskeyword(part)
                and not part.startswith("encoded_")
                else f"encoded_{part.encode().hex()}"
                for part in parts
            ),
            "__init__.pyi",
        )


def read_service_contracts(
    root: Path, *, service: str | None = None
) -> list[ServiceContract]:
    """Read declared service contracts without importing plugin code.

    Args:
        root: Provider plugin project directory.
        service: Service name to read, or None to read all declared services.

    Returns:
        The selected contracts, including their original type stubs.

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
    if service is not None and service not in declared:
        raise ValueError(f"Service {service!r} is not declared in {metadata_path}")

    contracts = []
    seen = set()
    for name in declared if service is None else [service]:
        if not isinstance(name, str) or not re.fullmatch(
            r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name
        ):
            raise ValueError(
                f"Invalid service name: {name!r}. Use lowercase kebab case."
            )
        if name in seen:
            raise ValueError(f"Duplicate service {name!r} in {metadata_path}")
        seen.add(name)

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
            elif isinstance(node, ast.FunctionDef) or isinstance(
                node, (ast.Assign, ast.AnnAssign)
            ):
                raise ValueError(
                    f"{stub_path} may only expose async methods in its Protocol"
                )
        if not methods:
            raise ValueError(
                f"{stub_path} must declare at least one public async method"
            )
        contracts.append(ServiceContract(plugin_id, name, tuple(methods), stub))
    return contracts
