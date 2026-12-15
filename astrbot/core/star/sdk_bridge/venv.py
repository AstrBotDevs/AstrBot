"""Per-plugin virtual environments for isolated plugins.

Isolated plugins declare third-party dependencies in pyproject.toml
([project.dependencies], preferred) or requirements.txt. The bridge creates
a venv at data/plugin_venvs/{installation}/{fingerprint} with --system-site-packages
(plugins keep access to the core environment, mirroring in-process
behavior) and installs the declared dependencies into it. A content hash
marker skips reinstalls until the declaration changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import sysconfig
import tomllib
from pathlib import Path
from typing import Any

from astrbot.core.utils.astrbot_path import get_astrbot_data_path

_INSTALL_TIMEOUT_SECONDS = 600
_MARKER_NAME = ".astrbot-deps.json"

# Serialize venv creation/installation per plugin directory.
_venv_locks: dict[str, asyncio.Lock] = {}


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


def resolve_dependency_source(plugin_root: Path) -> Path | None:
    """Return the dependency declaration file, or None when undeclared.

    pyproject.toml with non-empty [project.dependencies] wins over
    requirements.txt. A pyproject with dynamic dependencies fails loudly.
    """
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
            return pyproject
    requirements = plugin_root / "requirements.txt"
    if requirements.is_file():
        return requirements
    return None


def _dependency_plan(source: Path) -> tuple[list[str], str]:
    """Resolve installer arguments and a cache key independent of the staging path."""
    if source.name == "pyproject.toml":
        with source.open("rb") as file:
            requirements = tomllib.load(file)["project"]["dependencies"]
    else:
        requirements = [
            line.strip()
            for line in source.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    if not isinstance(requirements, list) or not all(
        isinstance(r, str) for r in requirements
    ):
        raise ValueError("Plugin dependencies must be a list of strings")
    digest = hashlib.sha256(json.dumps(requirements).encode())
    digest.update(sys.version.encode())
    digest.update(sys.executable.encode())
    effective: list[str] = []
    for requirement in requirements:
        candidate = source.parent / requirement
        # A bundled wheel can change between releases without changing its name.
        if (
            requirement.endswith(".whl")
            and not Path(requirement).is_absolute()
            and candidate.is_file()
            and candidate.resolve().is_relative_to(source.parent.resolve())
        ):
            with candidate.open("rb") as wheel:
                digest.update(hashlib.file_digest(wheel, "sha256").digest())
        if (
            not re.match(r"^[a-zA-Z0-9_.-]+\s*(@|\[|<|>|=|~|!|;|$)", requirement)
            and candidate.exists()
        ):
            requirement = str(candidate)
        effective.append(requirement)
    return effective, digest.hexdigest()


def _install_env() -> dict[str, str]:
    """Build the scrubbed environment for installer subprocesses."""
    from astrbot_sdk.runtime.env import runner_env

    env = runner_env()
    for key in (
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["UV_NO_PROGRESS"] = "1"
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
    # Fallback: stdlib venv pip.
    await _run(
        [str(venv_python), "-I", "-m", "pip", "install", *requirements],
        cwd,
        logger,
    )


def _link_core_site_packages(venv_dir: Path) -> None:
    """Expose the core environment's site-packages inside the plugin venv.

    --system-site-packages only chains the base interpreter's packages; a
    venv created from another venv does not inherit the parent's. A .pth
    file adds the running environment's site-packages (including editable
    installs like astrbot_sdk) at the end of the plugin venv's sys.path, so
    plugin-installed packages still win on name conflicts.
    """
    core_purelib = sysconfig.get_path("purelib")
    if not core_purelib:
        return
    venv_purelib = Path(
        sysconfig.get_path(
            "purelib",
            scheme="venv",
            vars={"base": str(venv_dir), "platbase": str(venv_dir)},
        ),
    )
    venv_purelib.mkdir(parents=True, exist_ok=True)
    marker = venv_purelib / "00-astrbot-core.pth"
    # .pth lines starting with "import" are executed; addsitedir also
    # processes the .pth files inside (editable installs like astrbot_sdk),
    # which a plain path entry would not.
    line = f"import site; site.addsitedir({core_purelib!r})"
    lines = marker.read_text(encoding="utf-8").splitlines() if marker.is_file() else []
    if line not in lines:
        marker.write_text(
            "\n".join([line, *lines]) + "\n",
            encoding="utf-8",
        )


async def ensure_plugin_venv(
    plugin_root: Path,
    logger: logging.Logger | None = None,
    *,
    installation: str | None = None,
) -> Path | None:
    """Ensure the plugin venv exists with declared dependencies installed.

    Args:
        plugin_root: Plugin directory with pyproject.toml/requirements.txt.
        logger: Logger receiving installer output.
        installation: Final directory name when preparing a staged installation.

    Returns:
        The venv Python executable, or None when the plugin declares no
        third-party dependencies (the core interpreter is used instead).

    Raises:
        RuntimeError: Venv creation or dependency installation failed.
        ValueError: The dependency declaration is unsupported.
    """
    logger = logger or logging.getLogger("astrbot.plugin_venv")
    source = resolve_dependency_source(plugin_root)
    if source is None:
        return None
    requirements, fingerprint = _dependency_plan(source)
    if not requirements:
        return None

    root = _venv_dir(installation if installation is not None else plugin_root.name)
    lock = _venv_locks.setdefault(str(root), asyncio.Lock())
    async with lock:
        venv_dir = root / fingerprint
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
                    "--system-site-packages",
                    str(venv_dir),
                ],
                plugin_root,
                logger,
            )
            _link_core_site_packages(venv_dir)
            await _install(requirements, plugin_root, python, logger)
            marker.write_text(
                json.dumps({"fingerprint": fingerprint, "source": source.name}),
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
            if source := resolve_dependency_source(root):
                _, fingerprint = _dependency_plan(source)
                keep.add(fingerprint)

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
