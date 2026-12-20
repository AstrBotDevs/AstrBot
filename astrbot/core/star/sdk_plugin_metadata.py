from __future__ import annotations

from pathlib import Path

import yaml

from .star import PLUGIN_METADATA_FILENAMES

_BRIDGE_MODULE_PREFIX = "sdk_bridge"


def read_plugin_manifest(dir_path: str | Path) -> dict | None:
    """Read the raw plugin manifest, including BOM-marked encodings.

    Args:
        dir_path: Candidate installation directory.

    Returns:
        The raw declaration, or None if no mapping was found.

    Raises:
        yaml.YAMLError: The file contains invalid YAML.
    """
    root = Path(dir_path)
    for name in PLUGIN_METADATA_FILENAMES:
        path = root / name
        if path.is_file():
            data = yaml.safe_load(path.read_bytes())
            return data if isinstance(data, dict) else None
    return None


def is_sdk_manifest(data: dict | None) -> bool:
    """Check whether a manifest declares the SDK runtime.

    Args:
        data: Parsed plugin metadata.

    Returns:
        True for schema v2 SDK declarations.
    """
    return (
        data is not None
        and data.get("schema_version") == 2
        and isinstance(data.get("runtime"), dict)
        and data["runtime"].get("api") == "sdk"
    )


def read_sdk_manifest(dir_path: str | Path) -> dict | None:
    """Read the SDK declaration for an installation.

    Args:
        dir_path: Candidate installation directory.

    Returns:
        The complete SDK manifest, or None for a native plugin.
    """
    try:
        data = read_plugin_manifest(dir_path)
    except yaml.YAMLError:
        return None
    return data if is_sdk_manifest(data) else None


def is_sdk_plugin_dir(dir_path: str | Path) -> bool:
    """Check for a schema v2 SDK installation.

    Args:
        dir_path: Directory to inspect.

    Returns:
        True for SDK plugins.
    """
    return read_sdk_manifest(dir_path) is not None
