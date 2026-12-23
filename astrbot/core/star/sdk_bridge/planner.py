"""Build local SDK groups without changing standalone package versions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sys
import sysconfig
import tempfile
from importlib.metadata import distributions
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from . import venv

_LOG = logging.getLogger("astrbot.sdk.planner")
_MAX_MEMBERS = 5


def _installed_pins(directory: Path) -> list[str]:
    """Read a prepared venv without executing its interpreter or .pth files.

    Args:
        directory: Root of the virtual environment.

    Returns:
        Installed versions, preserving VCS origins rather than treating them
        as interchangeable with same-version packages from a registry.
    """
    base = str(directory)
    library = sysconfig.get_path(
        "purelib", scheme="venv", vars={"base": base, "platbase": base}
    )
    pins = []
    for package in distributions(path=[library]):
        name = canonicalize_name(package.name)
        if direct := package.read_text("direct_url.json"):
            origin = json.loads(direct)
            vcs = origin["vcs_info"]
            pins.append(f"{name} @ {vcs['vcs']}+{origin['url']}@{vcs['commit_id']}")
        else:
            pins.append(f"{name}=={package.version}")
    return pins


def _cached_profiles(base: Path) -> dict[str, list[str]]:
    """Recover standalone pins for installations that only ran in groups.

    Args:
        base: Directory of immutable shared environments.

    Returns:
        Previously resolved pins indexed by installation and input fingerprint.
    """
    profiles = {}
    for marker in base.glob(f"*/{venv._MARKER_NAME}"):
        try:
            record = json.loads(marker.read_text("utf-8"))
            members = record["profiles"]
            fingerprint = hashlib.sha256(
                json.dumps(members, sort_keys=True).encode()
            ).hexdigest()
            if fingerprint == record["fingerprint"] == marker.parent.name:
                profiles.update(members)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return profiles


class EnvironmentPlanner:
    """Group compatible dependency sets for the current Python interpreter."""

    def __init__(self) -> None:
        self._limit = asyncio.Semaphore(4)

    async def plan(self, roots: list[Path]) -> list[tuple[tuple[Path, ...], Path]]:
        """Pack compatible local installations into groups of at most five.

        Args:
            roots: Eligible local installations with identical plugin prerequisites.

        Returns:
            Member paths and prepared Python executable per shared group.
            Singletons and any installation we cannot safely lock or build
            are omitted so the manager can use its normal standalone path.
        """
        roots = list(dict.fromkeys(roots))
        if len(roots) < 2:
            return []
        base = Path(venv.get_astrbot_data_path()) / "sdk_runner_venvs"
        if base.is_symlink():
            return []
        cached = await asyncio.to_thread(_cached_profiles, base)
        sdk_source = await asyncio.to_thread(venv.default_sdk_source)
        _, default_sdk = sdk_source
        resolutions: dict[str, asyncio.Task[list[str]]] = {}

        async def compile_pins(requirements: list[str]) -> list[str]:
            async with self._limit:
                base.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    source = Path(tmp) / "requirements.in"
                    source.write_text("\n".join(requirements), "utf-8")
                    lock = source.with_suffix(".txt")
                    await venv._run(
                        [
                            sys.executable,
                            "-I",
                            "-m",
                            "uv",
                            "--no-config",
                            "pip",
                            "compile",
                            "--python",
                            sys.executable,
                            "--no-annotate",
                            "--no-header",
                            "-o",
                            str(lock),
                            str(source),
                        ],
                        Path(tmp),
                        _LOG,
                    )
                    return lock.read_text("utf-8").splitlines()

        async def resolve(root: Path) -> tuple[Path, str, dict[str, str]] | None:
            try:
                plan = await asyncio.to_thread(
                    venv.read_dependency_plan, root, sdk_source
                )
                requirements, fingerprint = plan.requirements, plan.fingerprint
                for value in requirements:
                    # Group resolution cannot reproduce plugin-local sources or
                    # installer directives. Only the Host's pinned Git SDK is safe.
                    if "\n" in value or "\r" in value or value.endswith(".whl"):
                        return None
                    if Requirement(value).url and not (
                        value == default_sdk
                        and re.search(r" @ git\+.+@[a-f0-9]{40}$", value)
                    ):
                        return None
                key = f"{root.name}/{fingerprint}"
                directory = venv._venv_dir(root.name) / fingerprint
                marker = directory / venv._MARKER_NAME
                if marker.is_file() and venv._venv_python(directory).is_file():
                    if (
                        json.loads(marker.read_text("utf-8"))["fingerprint"]
                        != fingerprint
                    ):
                        return None
                    lines = await asyncio.to_thread(_installed_pins, directory)
                elif key in cached:
                    lines = cached[key]
                else:
                    if fingerprint not in resolutions:
                        resolutions[fingerprint] = asyncio.create_task(
                            compile_pins(requirements)
                        )
                    lines = await resolutions[fingerprint]
                pins = {}
                for line in lines:
                    req = Requirement(line)
                    name = canonicalize_name(req.name)
                    if name in pins or req.marker or req.extras:
                        return None
                    if req.url:
                        if line != default_sdk or default_sdk not in requirements:
                            return None
                    elif not re.fullmatch(r"==[\w.+!-]+", str(req.specifier)):
                        return None
                    pins[name] = line
                if "astrbot-plugin-sdk" not in pins:
                    return None
                if (
                    default_sdk in requirements
                    and " @ " in default_sdk
                    and pins["astrbot-plugin-sdk"] != default_sdk
                ):
                    return None
                return root, key, pins
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                _LOG.warning(
                    "Running %s independently, dependency resolution failed: %s",
                    root.name,
                    exc,
                )
                return None

        results = await asyncio.gather(*(resolve(root) for root in roots))
        candidates = [item for item in results if item is not None]
        candidates.sort(key=lambda item: (-len(item[2]), item[0].name))
        groups = []
        for root, key, pins in candidates:
            for members, profiles, merged in groups:
                if len(members) < _MAX_MEMBERS and all(
                    merged.get(name, pin) == pin for name, pin in pins.items()
                ):
                    members.append(root)
                    profiles[key] = sorted(pins.values())
                    merged.update(pins)
                    break
            else:
                groups.append(([root], {key: sorted(pins.values())}, pins.copy()))

        async def build(
            members: list[Path], profiles: dict[str, list[str]], merged: dict[str, str]
        ) -> tuple[tuple[Path, ...], Path] | None:
            # Membership is part of the key. Never write to another group's venv.
            fingerprint = hashlib.sha256(
                json.dumps(profiles, sort_keys=True).encode()
            ).hexdigest()
            directory = base / fingerprint
            if directory.is_symlink():
                return None
            try:
                async with self._limit:
                    python = await venv._ensure_venv(
                        directory,
                        sorted(merged.values()),
                        base,
                        _LOG,
                        {"profiles": profiles},
                    )
                    installed = await asyncio.to_thread(_installed_pins, directory)
                    if sorted(installed) != sorted(merged.values()):
                        raise ValueError(
                            "Shared environment differs from standalone pins"
                        )
                return tuple(members), python
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                _LOG.warning(
                    "Using independent SDK Runners after group preparation failed: %s",
                    exc,
                )
                return None

        ready = await asyncio.gather(
            *(build(*group) for group in groups if len(group[0]) > 1)
        )
        return [group for group in ready if group is not None]

    @staticmethod
    def prune(keep: set[Path]) -> None:
        """Retire stale group environments once per clean full startup.

        Args:
            keep: Interpreter paths for all planned or active groups.
        """
        base = Path(venv.get_astrbot_data_path()) / "sdk_runner_venvs"
        if base.is_symlink() or not base.is_dir():
            return
        for entry in base.iterdir():
            if (
                not re.fullmatch(r"[0-9a-f]{64}", entry.name)
                or entry.is_symlink()
                or not (entry / venv._MARKER_NAME).is_file()
                or venv._venv_python(entry) in keep
            ):
                continue
            try:
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    entry.rename(Path(tmp) / "retired")
            except OSError as exc:
                _LOG.warning("Could not retire SDK group %s: %s", entry.name, exc)
