"""Dashboard asset discovery, compatibility, and package handling."""

import shutil
import tempfile
import zipfile
from importlib.resources import files
from pathlib import Path

from astrbot.core import logger
from astrbot.core.config.default import VERSION
from astrbot.core.dashboard_dist_validation import (
    is_dist_complete,
    normalize_version,
    read_dist_version,
)
from astrbot.core.desktop_runtime import is_desktop_managed_backend
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.io import download_file, ensure_dir
from astrbot.core.utils.version_comparator import VersionComparator

__all__ = [
    "get_dashboard_version",
    "resolve_dashboard_dist",
]


def _get_bundled_dist_path() -> Path:
    """Return the Dashboard dist bundled with the AstrBot package."""
    bundled_dist = files("astrbot.dashboard").joinpath("dist")
    if not isinstance(bundled_dist, Path):
        raise RuntimeError(
            "Bundled dashboard assets require a filesystem-backed installation."
        )
    return bundled_dist


def _is_version_compatible(
    dashboard_version: str | None,
    current_version: str,
) -> bool:
    """Check whether Dashboard and Core versions match.

    Args:
        dashboard_version: Version read from Dashboard assets.
        current_version: Current AstrBot Core version.

    Returns:
        Whether both versions are valid and equal.
    """
    if dashboard_version is None:
        return False
    try:
        return (
            VersionComparator.compare_version(
                normalize_version(dashboard_version),
                normalize_version(current_version),
            )
            == 0
        )
    except (TypeError, ValueError):
        return False


def _is_dist_compatible(dist_dir: str | Path, current_version: str) -> bool:
    """Check whether a Dashboard dist is complete and Core-compatible.

    Args:
        dist_dir: Dashboard dist directory path.
        current_version: Current AstrBot Core version.

    Returns:
        Whether the dist contains an index and a matching version.
    """
    dist_path = Path(dist_dir)
    return is_dist_complete(dist_path) and _is_version_compatible(
        read_dist_version(dist_path), current_version
    )


def _should_use_bundled_dist(
    user_dist: str | Path,
    current_version: str,
    bundled_dist: str | Path | None = None,
) -> bool:
    """Check whether bundled assets should replace a managed user dist.

    Args:
        user_dist: Managed Dashboard dist under the AstrBot data directory.
        current_version: Current AstrBot Core version.
        bundled_dist: Optional already-resolved bundled Dashboard dist path.

    Returns:
        Whether the user dist is stale or incomplete and bundled assets match.
    """
    user_dist = Path(user_dist)
    bundled_dist = (
        Path(bundled_dist) if bundled_dist is not None else _get_bundled_dist_path()
    )
    if not user_dist.exists() or not _is_dist_compatible(
        bundled_dist,
        current_version,
    ):
        return False
    return not _is_dist_compatible(user_dist, current_version)


def resolve_dashboard_dist(webui_dir: str | Path | None = None) -> Path | None:
    """Select the Dashboard dist that should be served.

    Args:
        webui_dir: Optional explicitly configured Dashboard directory.

    Returns:
        Explicit, managed, bundled, or stale fallback dist in priority order.
        A managed desktop backend never receives assets with a known version
        mismatch, and None is returned when no compatible fallback exists.
    """
    explicit_dist = Path(webui_dir).absolute() if webui_dir else None
    if explicit_dist is not None and explicit_dist.exists():
        if _is_dist_compatible(explicit_dist, VERSION):
            return explicit_dist

        explicit_version = read_dist_version(explicit_dist)
        if is_desktop_managed_backend():
            logger.warning(
                "Refusing the explicitly configured WebUI directory in "
                "desktop-managed mode because it is incomplete or its version "
                "does not match core: %s, expected v%s (%s).",
                explicit_version or "unknown",
                VERSION,
                explicit_dist,
            )
        else:
            logger.warning(
                "Serving the explicitly configured WebUI directory even though it "
                "does not declare a version matching core: %s, expected v%s (%s). "
                "Some dashboard features may not work until matching assets are "
                "available.",
                explicit_version or "unknown",
                VERSION,
                explicit_dist,
            )
            return explicit_dist

    user_dist = Path(get_astrbot_data_path()) / "dist"
    bundled_dist = _get_bundled_dist_path()
    user_version = read_dist_version(user_dist)
    if user_dist.exists() and _is_dist_compatible(user_dist, VERSION):
        return user_dist.absolute()
    if _is_dist_compatible(bundled_dist, VERSION):
        logger.info("Using bundled dashboard dist: %s", bundled_dist)
        return bundled_dist
    if is_desktop_managed_backend():
        if user_dist.exists():
            logger.warning(
                "Refusing data/dist in desktop-managed mode because WebUI version "
                "does not match core: %s, expected v%s.",
                user_version or "unknown",
                VERSION,
            )
        return None
    if user_dist.exists() and (user_dist / "index.html").is_file():
        logger.warning(
            "Using existing data/dist as a fallback even though WebUI version "
            "mismatches core: %s, expected v%s. Some dashboard features may not "
            "work until matching assets are available.",
            user_version,
            VERSION,
        )
        return user_dist.absolute()
    if user_dist.exists():
        logger.warning(
            "Ignoring data/dist because WebUI files are incomplete for core v%s.",
            VERSION,
        )
        return None
    return user_dist.absolute()


async def get_dashboard_version(
    dist_dir: str | Path | None = None,
) -> str | None:
    """Return the version of explicit or currently effective Dashboard assets.

    Args:
        dist_dir: Optional Dashboard dist directory. When omitted, the managed
            and bundled assets are inspected in runtime priority order.

    Returns:
        Version declared by the selected assets, or None when it cannot be read.
    """
    if dist_dir is not None:
        return read_dist_version(dist_dir)

    user_dist = Path(get_astrbot_data_path()) / "dist"
    if user_dist.exists():
        user_version = read_dist_version(user_dist)
        if _is_dist_compatible(user_dist, VERSION):
            return user_version
        bundled_dist = _get_bundled_dist_path()
        if _is_dist_compatible(bundled_dist, VERSION):
            return read_dist_version(bundled_dist)
        return user_version

    bundled_dist = _get_bundled_dist_path()
    if _is_dist_compatible(bundled_dist, VERSION):
        return read_dist_version(bundled_dist)
    return None


async def _download_package(
    version: str,
    path: str | Path | None = None,
    extract_path: str | Path | None = None,
    proxy: str | None = None,
    progress_callback=None,
    extract: bool = True,
    allow_insecure_ssl_fallback: bool = True,
) -> None:
    """Download a Dashboard package pinned to one Core version.

    Args:
        version: Release tag or exact commit hash selected by the updater.
        path: Destination ZIP path. Defaults to the AstrBot data directory.
        extract_path: Extraction root. Defaults to the AstrBot data directory.
        proxy: Optional URL-prefix mirror for the fallback download.
        progress_callback: Internal download progress callback.
        extract: Whether to extract the downloaded package.
        allow_insecure_ssl_fallback: Whether certificate failures may retry with
            TLS verification disabled.

    Raises:
        RuntimeError: If neither source provides a valid ZIP package.
    """
    zip_path = (
        Path(path).absolute()
        if path is not None
        else Path(get_astrbot_data_path()).absolute() / "dashboard.zip"
    )
    ensure_dir(zip_path.parent)

    if len(version) != 40:
        hosted_url = (
            "https://astrbot-registry.soulter.top/download/"
            f"astrbot-dashboard/{version}/dist.zip"
        )
        logger.info("Downloading AstrBot WebUI from %s", hosted_url)
        try:
            await download_file(
                hosted_url,
                str(zip_path),
                show_progress=True,
                progress_callback=progress_callback,
                allow_insecure_ssl_fallback=allow_insecure_ssl_fallback,
            )
            if not zipfile.is_zipfile(zip_path):
                raise RuntimeError("Downloaded Dashboard package is not a valid ZIP")
        except Exception as exc:
            logger.warning(
                "Hosted Dashboard package failed: %s. Falling back to GitHub.",
                exc,
            )
            fallback_url = (
                "https://github.com/AstrBotDevs/AstrBot/releases/download/"
                f"{version}/AstrBot-{version}-dashboard.zip"
            )
            if proxy:
                fallback_url = f"{proxy.rstrip('/')}/{fallback_url}"
            await download_file(
                fallback_url,
                str(zip_path),
                show_progress=True,
                progress_callback=progress_callback,
                allow_insecure_ssl_fallback=allow_insecure_ssl_fallback,
            )
    else:
        fallback_url = (
            "https://github.com/AstrBotDevs/astrbot-release-harbour/releases/"
            f"download/release-{version}/dist.zip"
        )
        if proxy:
            fallback_url = f"{proxy.rstrip('/')}/{fallback_url}"
        logger.info("Downloading AstrBot WebUI from %s", fallback_url)
        await download_file(
            fallback_url,
            str(zip_path),
            show_progress=True,
            progress_callback=progress_callback,
            allow_insecure_ssl_fallback=allow_insecure_ssl_fallback,
        )

    if not zipfile.is_zipfile(zip_path):
        raise RuntimeError("Downloaded Dashboard package is not a valid ZIP")
    if extract:
        _extract_package(
            zip_path,
            extract_path or Path(get_astrbot_data_path()),
            expected_version=None if len(version) == 40 else version,
        )


def _replace_dist_from_bundle(
    bundled_dist: str | Path,
    target_dist: str | Path,
) -> None:
    """Replace a managed dist with a validated copy of the bundled dist.

    Stages a copy of ``bundled_dist`` next to ``target_dist``, validates it,
    and swaps it in through the shared tested replacement routine.

    Args:
        bundled_dist: Dashboard dist bundled with the package.
        target_dist: Managed dist directory to replace.

    Raises:
        RuntimeError: If the staged copy is incomplete, or if replacement and
            rollback both fail (the previous dist is kept for manual recovery).
    """
    target_path = Path(target_dist)
    staging_root = Path(
        tempfile.mkdtemp(prefix=".dashboard-stage-", dir=target_path.parent)
    )
    staged_dist = staging_root / "dist"
    try:
        shutil.copytree(bundled_dist, staged_dist)
        if not _is_dist_compatible(staged_dist, VERSION):
            raise RuntimeError("Bundled Dashboard dist is incomplete")
    except BaseException:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise

    _replace_dist_with_staged(staged_dist, target_path, staging_root)


def _replace_dist_with_staged(
    staged_dist: Path,
    target_dist: Path,
    staging_root: Path,
) -> None:
    """Replace a managed dist with a staged, validated dist, rolling back on failure.

    Both paths must live on the same filesystem so replacement and rollback are
    atomic renames. On success the staging root, which holds the backup of the
    previous dist, is removed; if rollback fails, the staging root with the
    backup is left in place for manual recovery.

    Args:
        staged_dist: Validated dist directory staged inside ``staging_root``.
        target_dist: Managed dist directory to replace.
        staging_root: Temporary directory containing ``staged_dist``.

    Raises:
        RuntimeError: If replacement and rollback both fail.
    """
    backup_dist = staging_root / "previous-dist"
    moved_existing = False
    cleanup_staging = True
    try:
        if target_dist.exists() or target_dist.is_symlink():
            target_dist.replace(backup_dist)
            moved_existing = True
        try:
            staged_dist.replace(target_dist)
        except BaseException as apply_error:
            if moved_existing:
                cleanup_staging = False
                rollback_error: BaseException | str | None = None
                if target_dist.exists() or target_dist.is_symlink():
                    rollback_error = "the target path reappeared before rollback"
                else:
                    try:
                        backup_dist.replace(target_dist)
                        moved_existing = False
                        cleanup_staging = True
                    except BaseException as exc:
                        rollback_error = exc
                if moved_existing:
                    logger.critical(
                        "Dashboard replacement and rollback both failed. The "
                        "previous Dashboard remains at %s: %s",
                        backup_dist,
                        rollback_error,
                    )
                    raise RuntimeError(
                        "Dashboard replacement failed and the previous Dashboard "
                        f"must be restored from {backup_dist}"
                    ) from apply_error
            raise
    finally:
        if cleanup_staging:
            shutil.rmtree(staging_root, ignore_errors=True)


def _extract_package(
    zip_path: str | Path,
    extract_path: str | Path,
    expected_version: str | None = None,
) -> None:
    """Safely stage, validate, and replace a Dashboard package.

    Args:
        zip_path: Dashboard ZIP archive path.
        extract_path: Directory where package contents should be extracted.
        expected_version: Optional Core version the Dashboard must match.

    Raises:
        ValueError: If an archive member escapes the staging root.
        RuntimeError: If the staged Dashboard is incomplete or mismatched.
    """
    extract_root = Path(extract_path).resolve()
    ensure_dir(extract_root)
    staging_root = Path(
        tempfile.mkdtemp(prefix=".dashboard-stage-", dir=extract_root)
    ).resolve()
    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            for member in archive.infolist():
                target_path = (staging_root / member.filename).resolve()
                if not target_path.is_relative_to(staging_root):
                    raise ValueError(
                        f"Unsafe dashboard archive path: {member.filename}"
                    )
                archive.extract(member, staging_root)

        staged_dist = staging_root / "dist"
        if not is_dist_complete(staged_dist):
            raise RuntimeError("Downloaded Dashboard package is incomplete")
        if expected_version is not None and not _is_version_compatible(
            read_dist_version(staged_dist), expected_version
        ):
            raise RuntimeError(
                "Downloaded Dashboard version does not match "
                f"AstrBot {expected_version}"
            )
    except BaseException:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise

    _replace_dist_with_staged(staged_dist, extract_root / "dist", staging_root)
