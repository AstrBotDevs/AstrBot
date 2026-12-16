"""Check a local SDK package before stopping the installed Runner."""

from __future__ import annotations

import sysconfig
from importlib.machinery import all_suffixes
from importlib.metadata import distributions
from pathlib import Path

from astrbot_sdk import __version__ as sdk_version
from astrbot_sdk.errors import InvalidPluginMetadata, InvalidRequest
from astrbot_sdk.runtime.compatibility import check_sdk_version
from astrbot_sdk.runtime.metadata import load_metadata
from packaging.specifiers import SpecifierSet

from .supervisor import SUPPORTED_SDK_VERSIONS
from .venv import ensure_plugin_venv


async def prepare_sdk_installation(plugin_root: Path, *, installation: str) -> None:
    """Prepare approved dependencies and check SDK compatibility without importing the plugin.

    Args:
        plugin_root: Staged plugin code with the reviewed manifest.
        installation: Directory name under which the Runner will start.

    Raises:
        ValueError: The entrypoint, dependencies, or SDK package are incompatible.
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
        version = sdk_version
        if python is not None:
            # A plugin-local SDK package takes precedence over the Core copy.
            # Read dist-info without starting the interpreter or executing .pth files.
            base = str(python.parent.parent)
            library = sysconfig.get_path(
                "purelib", scheme="venv", vars={"base": base, "platbase": base}
            )
            local = next(distributions(name="astrbot-sdk", path=[library]), None)
            if local is not None:
                version = local.version
        check_sdk_version(version, SUPPORTED_SDK_VERSIONS)
        supported = SpecifierSet(runtime.sdk_version).contains(
            version, prereleases=True
        )
    except InvalidRequest as exc:
        raise ValueError(str(exc)) from exc
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        raise ValueError("Could not prepare SDK plugin dependencies.") from exc
    if not supported:
        raise ValueError(
            "The installed astrbot-sdk version does not satisfy runtime.sdk_version."
        )
