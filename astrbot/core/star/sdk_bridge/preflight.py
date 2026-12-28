"""Check a local SDK package before stopping the installed Runner."""

from __future__ import annotations

import sysconfig
from importlib.machinery import all_suffixes
from importlib.metadata import distributions
from pathlib import Path

from astrbot_plugin.errors import InvalidPluginMetadata, InvalidRequest
from astrbot_plugin.runtime.compatibility import check_sdk_version
from astrbot_plugin.runtime.metadata import load_metadata

from astrbot.core import logger

from .supervisor import SUPPORTED_SDK_VERSIONS
from .venv import ensure_plugin_venv


async def prepare_sdk_installation(plugin_root: Path, *, installation: str) -> None:
    """Prepare approved dependencies and check SDK compatibility without importing the plugin.

    Args:
        plugin_root: Staged plugin code with the reviewed manifest.
        installation: Directory name under which the Runner will start.

    Raises:
        ValueError: The entrypoint, dependencies or version metadata are invalid.
    """
    try:
        runtime = load_metadata(plugin_root).runtime
    except (InvalidPluginMetadata, OSError) as exc:
        raise ValueError("Invalid SDK plugin metadata.") from exc

    # A package can resolve its own submodules and attributes dynamically.
    # Only check the first importable component without running package code.
    top = plugin_root / runtime.module.split(".", 1)[0]
    if not top.is_dir() and not any(
        top.with_suffix(s).is_file() for s in all_suffixes()
    ):
        raise ValueError("The SDK plugin entrypoint module is missing.")

    try:
        python = await ensure_plugin_venv(plugin_root, installation=installation)
        # Read the venv's dist-info without executing plugin code or .pth files.
        base = str(python.parent.parent)
        library = sysconfig.get_path(
            "purelib", scheme="venv", vars={"base": base, "platbase": base}
        )
        sdk = next(distributions(name="astrbot-plugin-sdk", path=[library]), None)
        if sdk is None:
            raise InvalidRequest(
                "The plugin environment is missing astrbot-plugin-sdk."
            )
        check_sdk_version(sdk.version, SUPPORTED_SDK_VERSIONS, logger=logger)
    except InvalidRequest as exc:
        raise ValueError(str(exc)) from exc
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        raise ValueError("Could not prepare SDK plugin dependencies.") from exc
