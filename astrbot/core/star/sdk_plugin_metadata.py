from __future__ import annotations

from pathlib import Path

import yaml

from .star import PLUGIN_METADATA_FILENAMES

_BRIDGE_MODULE_PREFIX = "sdk_bridge"


def read_sdk_manifest(dir_path: str | Path) -> dict | None:
    """Read the SDK declaration once for discovery and load planning.

    Args:
        dir_path: Candidate installation directory.

    Returns:
        The complete SDK manifest, or None for a native plugin.
    """
    root = Path(dir_path)
    metadata_path = next(
        (root / name for name in PLUGIN_METADATA_FILENAMES if (root / name).is_file()),
        None,
    )
    if metadata_path is None:
        return None
    try:
        # Pass raw bytes so PyYAML detects BOM-marked encodings (e.g. UTF-16)
        # instead of crashing on non-UTF-8 metadata files.
        data = yaml.safe_load(metadata_path.read_bytes())
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    runtime = data.get("runtime")
    if (
        data.get("schema_version") == 2
        and isinstance(runtime, dict)
        and runtime.get("api") == "sdk"
    ):
        return data
    return None


def is_sdk_plugin_dir(dir_path: str | Path) -> bool:
    """Check for a schema v2 SDK installation.

    Args:
        dir_path: Directory to inspect.

    Returns:
        True for SDK plugins.
    """
    return read_sdk_manifest(dir_path) is not None
