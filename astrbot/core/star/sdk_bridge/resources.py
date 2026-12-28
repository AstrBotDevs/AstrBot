"""Host-owned, content-addressed files for one external SDK installation."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
import tempfile
from contextlib import aclosing
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

import aiofiles
from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.resources import ResourceFile, read_skill_description

from astrbot.core import logger

from .asset_paths import plugin_asset_dir

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from astrbot_plugin.resources import SkillSpec
    from astrbot_plugin.runtime.client import PluginClient


def _checked_directory(directory: Path) -> Path:
    """Reject links before reading, writing or pruning a cache directory.

    Args:
        directory: A direct child of a trusted directory.

    Returns:
        The checked path, without creating a missing directory.
    """
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("Unexpected link in plugin resource cache")
    return directory


def resource_directory(root: Path, installation: str, plugin_id: str) -> Path:
    """Locate the disposable resources of exactly one external installation.

    Args:
        root: Core's SDK asset root.
        installation: Host-assigned slot name.
        plugin_id: Verified author/name identity.

    Returns:
        A path disjoint from uploads, history and other installations.
    """
    key = hashlib.sha256(f"{installation}\0{plugin_id}".encode()).hexdigest()
    resources = _checked_directory(plugin_asset_dir(root, plugin_id) / ".resources")
    return _checked_directory(resources / key)


def _discard_slot(directory: Path) -> None:
    """Remove only this slot, without following links in either cache layout.

    Args:
        directory: An installation digest immediately below .resources.
    """
    try:
        _checked_directory(directory.parent)
        if _checked_directory(directory).is_dir():
            shutil.rmtree(directory)
    except (OSError, ValueError) as exc:
        logger.warning("Cannot remove plugin resource cache %s: %s", directory, exc)


def cleanup_plugin_resources(root: Path, installation: str, plugin_id: str) -> None:
    """Discard current and legacy downloads for one uninstalled slot.

    Args:
        root: Core's SDK asset root.
        installation: Host-assigned slot name.
        plugin_id: Verified author/name identity.
    """
    current = resource_directory(root, installation, plugin_id)
    _discard_slot(current)
    _discard_slot(root / ".resources" / current.name)


async def _download(
    file: ResourceFile, stream: AsyncGenerator[dict, None], target: Path
) -> None:
    """Write a single verified file to an unpublished staging path.

    Args:
        file: Validated descriptor from the resource manifest.
        stream: Runner response with optional metadata and bounded chunks.
        target: New file under a private staging directory.

    Raises:
        InvalidRequest: Invalid chunks, a size mismatch or a changed digest.
    """
    digest = hashlib.sha256()
    remaining = file.size
    first = True
    async with aclosing(stream), aiofiles.open(target, "xb") as writer:
        async for frame in stream:
            if not isinstance(frame, dict):
                raise InvalidRequest("Invalid resource frame")
            if first and "info" in frame and "chunk" not in frame:
                first = False
                continue
            first = False
            chunk = frame.get("chunk")
            if not isinstance(chunk, bytes) or not chunk or len(chunk) > remaining:
                raise InvalidRequest("Invalid resource chunk")
            remaining -= len(chunk)
            digest.update(chunk)
            await writer.write(chunk)
    if remaining or file.digest != f"sha256:{digest.hexdigest()}":
        raise InvalidRequest("Resource does not match its manifest")


def _matches_skill(directory: Path, skill: SkillSpec) -> bool:
    """Check that a cached tree contains only the advertised files.

    Args:
        directory: Immutable cache generation for this Skill.
        skill: The reconnecting Runner's declaration.

    Returns:
        True if all paths and their contents match.
    """
    if not directory.is_dir():
        return False
    paths = {f.path for f in skill.files}
    try:
        for path in directory.rglob("*"):
            if path.is_symlink() or path.is_junction():
                return False
            if (
                not path.is_dir()
                and path.relative_to(directory).as_posix() not in paths
            ):
                return False
        return all(
            ResourceFile.from_file(directory, file.path, file.size) == file
            for file in skill.files
        )
    except (OSError, InvalidRequest, NotFound):
        return False


class ResourceCache:
    """Keep immutable Skill trees and individual View files across reconnects."""

    def __init__(self, root: Path, installation: str, plugin_id: str):
        self._assets = root
        self._installation = installation
        self._plugin_id = plugin_id
        self._reads: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @property
    def root(self) -> Path:
        """Recheck the complete namespace before each cache operation."""
        return resource_directory(self._assets, self._installation, self._plugin_id)

    async def sync_skills(
        self, client: PluginClient, skills: tuple[SkillSpec, ...]
    ) -> dict[str, Path]:
        """Stage each changed Skill before exposing its full directory to Core.

        Args:
            client: Current external connection.
            skills: Authorized and bounded handshake entries.

        Returns:
            Skill names and their verified local directories.
        """
        if not skills:
            return {}
        root = _checked_directory(self.root / "skills")
        root.mkdir(parents=True, exist_ok=True)
        paths = {}
        # Verify the whole handshake before committing any new generation.
        # A failed connection must not accumulate partially accepted downloads.
        with tempfile.TemporaryDirectory(dir=root) as stage:
            for skill in skills:
                key = skill.digest.removeprefix("sha256:")
                target = _checked_directory(root / key)
                staged = Path(stage) / key
                if not staged.exists() and not await asyncio.to_thread(
                    _matches_skill, target, skill
                ):
                    for file in skill.files:
                        dest = staged / file.path
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        await _download(
                            file, client.invoke_skill(skill.name, file.path), dest
                        )
                entry = next(
                    f.path for f in skill.files if f.path in {"SKILL.md", "skill.md"}
                )
                directory = staged if staged.exists() else target
                if (
                    await asyncio.to_thread(read_skill_description, directory / entry)
                    != skill.description
                ):
                    raise InvalidRequest("Skill description does not match SKILL.md")
                paths[skill.name] = target
            for staged in Path(stage).iterdir():
                target = _checked_directory(root / staged.name)
                if target.is_dir():
                    await asyncio.to_thread(shutil.rmtree, target)
                elif target.exists():
                    target.unlink()
                staged.replace(target)
        return paths

    async def view(
        self, client: PluginClient, operation: str, page: str, file: ResourceFile
    ) -> bytes:
        """Serve raw View bytes, sharing one download across concurrent requests.

        Args:
            client: Live Runner for this installation.
            operation: View file or declared icon read.
            page: Declared page owning the resource.
            file: Verified descriptor of the requested file.

        Returns:
            Raw bytes before per-request theme, locale or token injection.
        """
        key = file.digest.removeprefix("sha256:")
        async with self._reads.setdefault(key, asyncio.Lock()):
            root = _checked_directory(self.root / "views")
            target = _checked_directory(root / key)
            if target.is_file() and target.stat().st_size == file.size:
                data = await asyncio.to_thread(target.read_bytes)
                if (await asyncio.to_thread(hashlib.sha256, data)).hexdigest() == key:
                    return data
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=root) as stage:
                path = Path(stage) / "content"
                async with asyncio.timeout(client.start_timeout):
                    await _download(
                        file, client.invoke_views(operation, page, file.path), path
                    )
                data = await asyncio.to_thread(path.read_bytes)
                if client.is_running:
                    path.replace(target)
                return data

    def prune(self, skills: dict[str, Path], views: set[str]) -> None:
        """Drop generations absent from the new manifest, independently of age.

        Args:
            skills: Published Skill paths.
            views: Digests of addressable View files and icons.
        """
        slot = self.root
        for kind, live in (
            ("skills", {path.name for path in skills.values()}),
            ("views", {digest.removeprefix("sha256:") for digest in views}),
        ):
            root = _checked_directory(slot / kind)
            if not root.is_dir():
                continue
            for path in root.iterdir():
                if path.name in live:
                    continue
                try:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(path)
                    else:
                        path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Failed to remove cached resource %s: %s", path, exc)
        # The legacy key also includes the plugin ID. Drop only this slot
        # once the current connection has synchronized its resources.
        _discard_slot(self._assets / ".resources" / slot.name)
