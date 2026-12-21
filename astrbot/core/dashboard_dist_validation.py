"""Shared Dashboard dist and package version helpers for runtime and builds."""

import ast
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit

_logger = logging.getLogger("astrbot")
_SHIKI_RUNTIME_SOURCE = "astrbot/core/utils/t2i/template/shiki_runtime.iife.js"
_GENERATED_DASHBOARD_SOURCE_DIRS = (
    "node_modules",
    "dist",
    "src/assets/mdi-subset",
)
_VERSION_RE = re.compile(
    r"^[0-9]+(?:\.[0-9]+)*"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+.+)?$"
)
_PEP440_PRERELEASE_RE = re.compile(
    r"^(?P<base>[0-9]+(?:\.[0-9]+)*)"
    r"(?P<label>a|b|rc|alpha|beta|dev)(?P<num>[0-9]*)$"
)
_PEP440_PRERELEASE_LABELS = {
    "a": "alpha",
    "alpha": "alpha",
    "b": "beta",
    "beta": "beta",
    "rc": "rc",
    "dev": "dev",
}


def normalize_version(version: str) -> str:
    """Normalize a version to semantic-version form for comparison.

    Accepts an optional ``v`` prefix and PEP 440 prerelease spellings such as
    ``4.26.0b8`` (converted to ``4.26.0-beta.8``).

    Args:
        version: Version string.

    Returns:
        Normalized version without the prefix.

    Raises:
        ValueError: If the value is not a supported version.
    """
    version = version.strip()
    if version[:1].lower() == "v":
        version = version[1:]
    pep440 = _PEP440_PRERELEASE_RE.match(version)
    if pep440:
        label = _PEP440_PRERELEASE_LABELS[pep440.group("label")]
        number = pep440.group("num") or "0"
        version = f"{pep440.group('base')}-{label}.{number}"
    if not _VERSION_RE.match(version):
        raise ValueError(f"invalid version: {version!r}")
    return version


def read_dist_version(dist_dir: str | Path) -> str | None:
    """Read the version declared by a Dashboard dist directory.

    Args:
        dist_dir: Dashboard dist directory path.

    Returns:
        Version from ``assets/version``, or None when it cannot be read.
    """
    version_file = Path(dist_dir) / "assets" / "version"
    try:
        if version_file.exists():
            return version_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        _logger.warning("Failed to read WebUI version from %s: %s", version_file, exc)
    return None


def is_dist_complete(dist_dir: str | Path) -> bool:
    """Check whether a Dashboard dist has a usable local entry bundle.

    Args:
        dist_dir: Dashboard dist directory path.

    Returns:
        Whether the index references a local JavaScript entry and every local
        JavaScript or stylesheet entry exists inside the dist directory.
    """
    dist_path = Path(dist_dir)
    index_path = dist_path / "index.html"
    try:
        index_html = index_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False

    entry_paths: list[Path] = []
    for match in re.finditer(
        r"\b(?:src|href)\s*=\s*[\"']([^\"']+)[\"']",
        index_html,
        flags=re.IGNORECASE,
    ):
        reference = match.group(1).strip()
        if not reference or reference.startswith(("#", "//")):
            continue
        try:
            parsed = urlsplit(reference)
            if parsed.scheme or parsed.netloc:
                continue
            decoded_path = unquote(parsed.path).replace("\\", "/").lstrip("/")
        except (UnicodeError, ValueError):
            return False
        if not decoded_path.lower().endswith((".js", ".css")):
            continue
        entry_path = Path(decoded_path)
        if entry_path.is_absolute() or ".." in entry_path.parts:
            return False
        entry_paths.append(entry_path)

    if not any(path.suffix.lower() == ".js" for path in entry_paths):
        return False
    return all((dist_path / path).is_file() for path in entry_paths)


def dist_matches_version(dist_dir: str | Path, version: str) -> bool:
    """Check whether a complete dist declares a matching version.

    Args:
        dist_dir: Dashboard dist directory path.
        version: Expected project version, with or without a ``v`` prefix.

    Returns:
        Whether the dist is complete and its version matches ``version``.
    """
    if not is_dist_complete(dist_dir):
        return False
    dist_version = read_dist_version(dist_dir)
    if dist_version is None:
        return False
    try:
        return normalize_version(dist_version) == normalize_version(version)
    except (TypeError, ValueError):
        return False


def _iter_dashboard_inputs(
    dashboard_src: Path,
    relative: Path | None = None,
) -> Iterator[Path]:
    current = dashboard_src if relative is None else dashboard_src / relative
    if relative is None:
        yield dashboard_src
    for entry in current.iterdir():
        entry_relative = Path(entry.name) if relative is None else relative / entry.name
        if entry.is_dir():
            if entry_relative.as_posix() in _GENERATED_DASHBOARD_SOURCE_DIRS:
                continue
            yield entry
            yield from _iter_dashboard_inputs(dashboard_src, entry_relative)
        elif entry.is_file():
            yield entry


def dist_is_fresh(root: str | Path, dist_dir: str | Path) -> bool:
    """Check whether a bundled dist is newer than all dashboard build inputs.

    Args:
        root: Project root directory containing ``dashboard``.
        dist_dir: Dashboard dist directory path.

    Returns:
        Whether the dist version stamp is at least as new as the dashboard
        sources (including directory entries, so deletions invalidate the
        bundle) and the T2I Shiki runtime input.
    """
    root_path = Path(root)
    dashboard_src = root_path / "dashboard"
    if not dashboard_src.is_dir():
        return True
    source_mtimes = [
        path.stat().st_mtime_ns for path in _iter_dashboard_inputs(dashboard_src)
    ]
    shiki_runtime = root_path / _SHIKI_RUNTIME_SOURCE
    if shiki_runtime.is_file():
        source_mtimes.append(shiki_runtime.stat().st_mtime_ns)
    if not source_mtimes:
        return True
    try:
        dist_mtime = (Path(dist_dir) / "assets" / "version").stat().st_mtime_ns
    except OSError:
        return False
    return dist_mtime >= max(source_mtimes)


def verify_package_version(project_version: str, init_file: str | Path) -> None:
    """Verify ``__version__`` in a package ``__init__.py`` matches the project.

    Args:
        project_version: Version declared in ``pyproject.toml``.
        init_file: Path to the package ``__init__.py``.

    Raises:
        RuntimeError: If the package version is missing, invalid, or does not
            match the project version.
    """
    package_version = read_package_version(init_file)
    try:
        matches = normalize_version(package_version) == normalize_version(
            project_version
        )
    except ValueError as exc:
        raise RuntimeError(f"Cannot compare package versions: {exc}") from exc
    if not matches:
        raise RuntimeError(
            "Version mismatch between pyproject.toml "
            f"({project_version}) and astrbot/__init__.py ({package_version}). "
            "Update both files so they declare the same version."
        )


def read_package_version(init_file: str | Path) -> str:
    """Read ``__version__`` from a package ``__init__.py`` without importing it.

    Args:
        init_file: Path to the package ``__init__.py``.

    Returns:
        The declared package version string.

    Raises:
        RuntimeError: If no valid ``__version__`` assignment is found.
    """
    path = Path(init_file)
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        raise RuntimeError(f"Cannot read package version from {path}: {exc}") from exc
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "__version__"
            for target in node.targets
        ):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return node.value.value
    raise RuntimeError(f"No __version__ string assignment found in {path}")
