"""Install the SDK and plugin dependencies in a private venv per local Runner."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from astrbot.core.utils.astrbot_path import get_astrbot_data_path

_INSTALL_TIMEOUT_SECONDS = 600
_MARKER_NAME = ".astrbot-deps.json"

# Serialize builders for the same target without retaining obsolete generations.
_venv_locks: WeakValueDictionary[Path, asyncio.Lock] = WeakValueDictionary()


def _venv_dir(installation: str) -> Path:
    if (
        not installation
        or installation in (".", "..")
        or Path(installation).name != installation
    ):
        raise ValueError("Invalid plugin installation directory name")
    return Path(get_astrbot_data_path()) / "plugin_venvs" / installation


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


@dataclass(slots=True)
class DependencyPlan:
    """Installer inputs and cache key from one read of the plugin declaration."""

    source: Path | None
    requirements: list[str]
    fingerprint: str


def default_sdk_source() -> tuple[str, str]:
    """Resolve the Host SDK without inheriting its site-packages or editable path.

    Returns:
        Installed version and reproducible requirement, including the Git pin
        when the SDK was installed from a repository.
    """
    sdk = distribution("astrbot-plugin-sdk")
    version = sdk.version
    origin = json.loads(sdk.read_text("direct_url.json") or "{}")
    if vcs := origin.get("vcs_info"):
        requirement = (
            f"astrbot-plugin-sdk @ {vcs['vcs']}+{origin['url']}@{vcs['commit_id']}"
        )
    elif origin:
        requirement = f"astrbot-plugin-sdk @ {origin['url']}"
    else:
        requirement = f"astrbot-plugin-sdk=={version}"
    return version, requirement


def read_dependency_plan(
    plugin_root: Path, sdk_source: tuple[str, str] | None = None
) -> DependencyPlan:
    """Read static project dependencies, falling back to requirements.txt.

    Args:
        plugin_root: Plugin code directory, including staged or backup copies.
        sdk_source: Host SDK version and requirement shared within a group plan.

    Returns:
        The selected declaration, installer arguments and staging-independent key.

    Raises:
        ValueError: The plugin declares dynamic or invalid dependencies.
    """
    source = None
    requirements = []
    pyproject = plugin_root / "pyproject.toml"
    if pyproject.is_file():
        with pyproject.open("rb") as file:
            project = tomllib.load(file).get("project", {})
        if not isinstance(project, dict):
            raise ValueError("The pyproject.toml project section must be a table")
        if "dependencies" in project.get("dynamic", []):
            raise ValueError(
                f"{pyproject}: dynamic dependencies are not supported; "
                "declare them statically under [project.dependencies]"
            )
        if project.get("dependencies"):
            source = pyproject
            requirements = project["dependencies"]
    fallback = plugin_root / "requirements.txt"
    if source is None and fallback.is_file():
        source = fallback
        requirements = [
            line.strip()
            for line in source.read_text(encoding="utf-8-sig").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    if not isinstance(requirements, list) or not all(
        isinstance(r, str) for r in requirements
    ):
        raise ValueError("Plugin dependencies must be a list of strings")
    # Never reuse environments that inherited Core's site-packages.
    digest = hashlib.sha256(b"isolated-venv-v1")
    digest.update(json.dumps(requirements).encode())
    digest.update(sys.version.encode())
    digest.update(sys.executable.encode())
    effective: list[str] = []
    has_sdk = False
    for requirement in requirements:
        try:
            parsed = Requirement(requirement)
        except InvalidRequirement:
            # Bare wheel paths and URLs are also accepted by the installer.
            parsed = None
        if (
            parsed is not None
            and canonicalize_name(parsed.name) == "astrbot-plugin-sdk"
        ):
            if parsed.marker is None or parsed.marker.evaluate():
                has_sdk = True
        elif re.fullmatch(
            r"astrbot_plugin_sdk-[^/]+\.whl",
            Path(urlsplit(requirement).path).name,
            re.I,
        ):
            has_sdk = True
        candidate = plugin_root / requirement
        # A bundled wheel can change between releases without changing its name.
        if (
            requirement.endswith(".whl")
            and not Path(requirement).is_absolute()
            and candidate.is_file()
            and candidate.resolve().is_relative_to(plugin_root.resolve())
        ):
            with candidate.open("rb") as wheel:
                digest.update(hashlib.file_digest(wheel, "sha256").digest())
        if (
            not re.match(r"^[a-zA-Z0-9_.-]+\s*(@|\[|<|>|=|~|!|;|$)", requirement)
            and candidate.exists()
        ):
            requirement = str(candidate)
        effective.append(requirement)

    if not has_sdk:
        version, requirement = sdk_source or default_sdk_source()
        effective.append(requirement)
        digest.update(version.encode())
        digest.update(requirement.encode())
    return DependencyPlan(source, effective, digest.hexdigest())


def _install_env() -> dict[str, str]:
    """Build the scrubbed environment for installer subprocesses."""
    from astrbot_plugin.runtime.env import runner_env

    env = runner_env()
    for key in (
        # uv looks up "git" without an extension for VCS dependencies on Windows.
        "PATHEXT",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_FIND_LINKS",
        "PIP_NO_INDEX",
        "UV_CACHE_DIR",
        "UV_DEFAULT_INDEX",
        "UV_FIND_LINKS",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "UV_NO_INDEX",
        "UV_OFFLINE",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["UV_NO_PROGRESS"] = "1"
    env["UV_LINK_MODE"] = "copy"
    return env


async def _run(argv: list[str], cwd: Path, logger: logging.Logger) -> None:
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=_install_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(
            process.communicate(),
            timeout=_INSTALL_TIMEOUT_SECONDS,
        )
    except (TimeoutError, asyncio.CancelledError) as exc:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise RuntimeError(
            f"dependency installation timed out: {' '.join(argv)}"
        ) from None
    if process.returncode != 0:
        text = output.decode(errors="replace")[-2000:]
        raise RuntimeError(
            f"dependency installation failed ({process.returncode}): {text}"
        )
    if output:
        for line in output.decode(errors="replace").splitlines():
            logger.debug(f"[venv] {line}")


async def _install(
    requirements: list[str],
    cwd: Path,
    venv_python: Path,
    logger: logging.Logger,
) -> None:
    """Install the declared dependencies into the plugin venv."""
    try:
        await _run(
            [
                sys.executable,
                "-I",
                "-m",
                "uv",
                "pip",
                "install",
                "--python",
                str(venv_python),
                "--",
                *requirements,
            ],
            cwd,
            logger,
        )
        return
    except FileNotFoundError:
        pass
    except RuntimeError as exc:
        if "No module named uv" not in str(exc):
            raise
    # Core's pip can target a new, unseeded venv when uv is unavailable.
    await _run(
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "--python",
            str(venv_python),
            "install",
            "--",
            *requirements,
        ],
        cwd,
        logger,
    )


async def ensure_plugin_venv(
    plugin_root: Path,
    logger: logging.Logger | None = None,
    *,
    installation: str | None = None,
) -> Path:
    """Ensure the plugin venv contains the SDK and declared dependencies.

    Args:
        plugin_root: Plugin directory with pyproject.toml/requirements.txt.
        logger: Logger receiving installer output.
        installation: Final directory name when preparing a staged installation.

    Returns:
        The Python executable in the plugin's isolated environment.

    Raises:
        RuntimeError: Venv creation or dependency installation failed.
        ValueError: The dependency declaration is unsupported.
    """
    logger = logger or logging.getLogger("astrbot.plugin_venv")
    plan = await asyncio.to_thread(read_dependency_plan, plugin_root)

    root = _venv_dir(installation if installation is not None else plugin_root.name)
    return await _ensure_venv(
        root / plan.fingerprint,
        plan.requirements,
        plugin_root,
        logger,
        {"source": plan.source.name if plan.source else None},
    )


async def _ensure_venv(
    venv_dir: Path,
    requirements: list[str],
    cwd: Path,
    logger: logging.Logger,
    metadata: dict[str, Any],
) -> Path:
    """Publish a fingerprinted environment only after installation completes.

    Args:
        venv_dir: Final path whose name is the environment fingerprint.
        requirements: Installer arguments for the environment.
        cwd: Base directory for resolving installer paths.
        logger: Destination for setup logs.
        metadata: Additional marker fields describing the dependency sources.

    Returns:
        The installed interpreter path.
    """
    root = venv_dir.parent
    fingerprint = venv_dir.name
    lock = _venv_locks.setdefault(
        venv_dir if "profiles" in metadata else root, asyncio.Lock()
    )
    async with lock:
        marker = venv_dir / _MARKER_NAME
        python = _venv_python(venv_dir)
        if python.is_file() and marker.is_file():
            try:
                recorded: Any = json.loads(marker.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                recorded = None
            if (
                isinstance(recorded, dict)
                and recorded.get("fingerprint") == fingerprint
            ):
                return python

        if "profiles" in metadata and marker.exists():
            # A published generation can still be serving another member.
            raise RuntimeError("Shared environment is incomplete")
        logger.info(f"Creating plugin venv for {root.name} at {venv_dir}")
        root.mkdir(parents=True, exist_ok=True)
        # Virtual environments contain absolute paths, so build in their final
        # location. Only an environment with a complete marker can be reused.
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        try:
            await _run(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "venv",
                    "--without-pip",
                    str(venv_dir),
                ],
                cwd,
                logger,
            )
            await _install(requirements, cwd, python, logger)
            marker.write_text(
                json.dumps(
                    {
                        "fingerprint": fingerprint,
                        **metadata,
                    }
                ),
                encoding="utf-8",
            )
        except BaseException:
            shutil.rmtree(venv_dir, ignore_errors=True)
            raise
        return python


def prune_plugin_venvs(installation: str, roots: list[Path]) -> None:
    """Discard obsolete dependency environments under the plugin manager lock.

    Args:
        installation: Installed directory name, independent of any backup path.
        roots: Code directories to retain. Pass an empty list only on uninstall.
    """
    try:
        base = _venv_dir(installation)
        if base.is_symlink() or not base.is_dir():
            return
        keep = set()
        for root in roots:
            if not root.is_dir():
                return
            keep.add(read_dependency_plan(root).fingerprint)

        for entry in base.iterdir():
            if (
                entry.name not in keep
                and re.fullmatch(r"[0-9a-f]{64}", entry.name)
                and not entry.is_symlink()
                and (entry / _MARKER_NAME).is_file()
            ):
                shutil.rmtree(entry)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logging.getLogger("astrbot.plugin_venv").warning(
            "Could not prune environments for %s: %s", installation, exc
        )
