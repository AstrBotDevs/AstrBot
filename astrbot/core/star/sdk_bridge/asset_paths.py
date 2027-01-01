"""Host filesystem boundaries for SDK plugin assets."""

from pathlib import Path

from astrbot_plugin.errors import InvalidRequest
from astrbot_plugin.resources import validate_path


def plugin_asset_dir(root: Path, plugin_id: str) -> Path:
    """Resolve a plugin's author/name namespace without creating directories.

    Args:
        root: Core's SDK asset root.
        plugin_id: Normalized author/name from the plugin manifest.

    Returns:
        The plugin's directory below the asset root.

    Raises:
        ValueError: An identity is unsafe or a directory redirects elsewhere.
    """
    try:
        validate_path(plugin_id)
    except InvalidRequest as exc:
        raise ValueError("Invalid plugin asset path") from exc
    author, _, name = plugin_id.partition("/")
    if not name or "/" in name or author.casefold() in {".resources", ".history"}:
        raise ValueError("Expected an author/name plugin ID")
    directory = root / author / name
    for parent in (root, directory.parent, directory):
        if parent.is_symlink() or parent.is_junction():
            raise ValueError("Unexpected link in plugin asset path")
    return directory
