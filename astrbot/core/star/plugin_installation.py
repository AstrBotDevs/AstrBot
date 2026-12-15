"""Stage reviewed plugin packages and retain one local SDK recovery point."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_system_tmp_path

from .sdk_plugin_metadata import read_sdk_manifest
from .star import PluginRuntimeKind

if TYPE_CHECKING:
    from .star import StarMetadata


def package_digest(root: Path) -> bytes:
    """Bind a decision to the exact files the administrator reviewed.

    Args:
        root: Private staging directory.

    Returns:
        Content and relative path digest, independent of the staging path.

    Raises:
        ValueError: A link or special file could change outside staging.
    """
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError(
                "Plugin installation packages must contain regular files only."
            )
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        if path.is_file():
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.digest()


@dataclass(slots=True)
class PendingPluginInstall:
    """A private staged package. Only the review dictionary crosses the API."""

    directory: tempfile.TemporaryDirectory
    review: dict
    digest: bytes
    installation: str
    previous: StarMetadata | None
    failed_dir_name: str | None
    rollback: bool

    @property
    def package(self) -> Path:
        """Return the package path owned by this pending decision."""
        return Path(self.directory.name) / "plugin"


class PluginInstallError(ValueError):
    """An installation failure with a public reason suitable for the dashboard."""


async def review_plugin_install(
    config_dir: Path,
    target: Path,
    source: Path,
    metadata: StarMetadata,
    plugin: StarMetadata | None,
    failed_dir_name: str | None,
    approved: PendingPluginInstall | None,
    rollback: bool,
    *,
    preview: bool = False,
) -> PendingPluginInstall | None:
    """Review a plugin and any SDK grants before preparing dependencies.

    Args:
        config_dir: Directory containing Host grant settings.
        target: Final installation path.
        source: Downloaded or recovered package in private staging.
        metadata: Validated metadata with the final installation name.
        plugin: Current installation, if loaded.
        failed_dir_name: Failed installation being repaired, if any.
        approved: Original package and permissions on a confirmation request.
        rollback: Whether this is a manual restore.
        preview: Always stage the package for explicit confirmation.

    Returns:
        A pending decision, or None when the package may be installed.

    Raises:
        PluginInstallError: Metadata, grants or dependencies are invalid.
    """
    directory = metadata.root_dir_name
    assert directory
    declaration = previous = None
    permissions = []
    if metadata.runtime_kind is PluginRuntimeKind.SDK:
        from astrbot_sdk.errors import InvalidPluginMetadata

        from .sdk_bridge.policy import preview_capabilities

        declaration = read_sdk_manifest(source)
        if not declaration:
            raise PluginInstallError("Missing SDK manifest.")
        previous = read_sdk_manifest(target) if plugin else None
        try:
            permissions = preview_capabilities(
                metadata, declaration, config_dir, previous
            )
        except (InvalidPluginMetadata, ValueError, RuntimeError) as exc:
            raise PluginInstallError("Cannot validate SDK permissions.") from exc
    review = {
        "runtime_kind": metadata.runtime_kind.value,
        "name": metadata.name,
        "author": metadata.author,
        "version": metadata.version,
        "previous_version": plugin.version if plugin else None,
        "capabilities": permissions,
    }
    blocked = any(p["required"] and not p["granted"] for p in permissions)
    if approved:
        if approved.review != review or blocked:
            raise PluginInstallError(
                "Plugin metadata or permissions changed or are unavailable. Start again."
            )
    elif preview or not previous or blocked or any(p["added"] for p in permissions):
        # Transfer ownership out of the request's temporary download directory.
        digest = await asyncio.to_thread(package_digest, source)
        staging = tempfile.TemporaryDirectory(
            dir=get_astrbot_system_tmp_path(),
            prefix=".plugin-review-",
            ignore_cleanup_errors=True,
        )
        try:
            source.rename(Path(staging.name) / "plugin")
        except BaseException:
            staging.cleanup()
            raise
        return PendingPluginInstall(
            staging, review, digest, directory, plugin, failed_dir_name, rollback
        )

    if declaration is None:
        return None

    from .sdk_bridge.preflight import prepare_sdk_installation

    try:
        await prepare_sdk_installation(source, installation=directory)
    except ValueError as exc:
        raise PluginInstallError(str(exc)) from exc
    if (
        read_sdk_manifest(source) != declaration
        or preview_capabilities(metadata, declaration, config_dir, previous)
        != permissions
    ):
        raise PluginInstallError(
            "The SDK manifest or Host grants changed during preparation."
        )
    if plugin and plugin._activity.active:
        raise PluginInstallError("插件仍有调用正在执行，请在空闲时重试。")
    return None


def rollback_version(backup: Path, plugin: StarMetadata) -> str | None:
    """Offer a backup only to the installation generation that created it.

    Args:
        backup: Host-managed backup directory.
        plugin: Current local installation.

    Returns:
        Previous version, or None if the recovery point is unavailable.
    """
    if not (backup / "code").is_dir() or backup.is_symlink():
        return None
    try:
        record = json.loads((backup / "versions.json").read_text("utf-8"))
        if (
            record["plugin_id"] == plugin.plugin_id
            and record["current"] == plugin.version
        ):
            return record["previous"]
    except (ValueError, KeyError, OSError, TypeError):
        logger.warning("Cannot read SDK recovery point: %s", backup)
    return None


def restore_sdk_config(snapshot: Path, config: Path) -> None:
    """Restore host-managed configuration without touching plugin business data.

    Args:
        snapshot: Config file saved alongside the previous code, if any.
        config: Live installation configuration file.
    """
    if snapshot.exists():
        config.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=config.parent, delete=False) as tmp:
            path = Path(tmp.name)
        try:
            shutil.copy2(snapshot, path)
            path.replace(config)
        finally:
            path.unlink(missing_ok=True)
    else:
        config.unlink(missing_ok=True)


def retain_sdk_backup(
    snapshot: Path,
    recovery: Path,
    previous: StarMetadata,
    current: str,
    *,
    rollback: bool,
) -> bool:
    """Rotate the last known working package after successful activation.

    Args:
        snapshot: Private copy of the outgoing code and configuration.
        recovery: Persistent recovery directory for this installation.
        previous: Outgoing plugin.
        current: Newly installed version.
        rollback: Consume the backup instead of creating a roll-forward action.

    Returns:
        Whether the original snapshot must remain for manual recovery.
    """
    try:
        if not rollback:
            (snapshot / "versions.json").write_text(
                json.dumps(
                    {
                        "plugin_id": previous.plugin_id,
                        "previous": previous.version,
                        "current": current,
                    }
                ),
                encoding="utf-8",
            )
        if recovery.exists():
            shutil.rmtree(recovery)
        if not rollback:
            snapshot.rename(recovery)
        return False
    except OSError:
        logger.exception(
            "Failed to rotate SDK recovery point for %s", previous.plugin_id
        )
        return True
