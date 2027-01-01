"""Local plugin directories shared by installation, startup and removal."""

from pathlib import Path

from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.utils.io import remove_dir


def plugin_data_dir(installation: Path, *, planned: bool = False) -> Path:
    """Return the data directory for a local installation without creating it.

    Args:
        installation: The plugin's directory under the local plugin store.
        planned: Only compute a slot's path. Validate each member at startup so
            an unsafe directory cannot block unrelated members of its group.

    Returns:
        Its sibling data path, independent of Python module or Runner identity.

    Raises:
        ValueError: An unsafe directory would be accessed.
    """
    root = Path(get_astrbot_data_path()) / "plugin_data"
    path = root / installation.name
    if not planned and (
        installation.name.casefold() in {"", ".", "..", ".owners"}
        or "\\" in installation.name
        or (path.exists() and not path.is_dir())
        or any(
            p.is_symlink() or p.is_junction()
            for p in (root, path, root / ".owners", root / ".owners" / path.name)
        )
    ):
        raise ValueError(f"Unsafe plugin data directory: {path}")
    return path


def prepare_plugin_data(
    installation: Path, plugin_id: str, *, sdk: bool = True
) -> Path:
    """Claim fresh local storage and retain unverified legacy files.

    Args:
        installation: The directory containing the installed plugin.
        plugin_id: Exact normalized author/name from the installed manifest.
        sdk: Consider legacy Runner storage only for an SDK installation.

    Returns:
        The data directory available to this installation.

    Raises:
        ValueError: The target belongs to another plugin.
    """
    path = plugin_data_dir(installation)
    owners = path.parent / ".owners"
    owner = owners / path.name
    if owner.exists() and owner.read_text(encoding="utf-8") != plugin_id:
        raise ValueError(f"Plugin data directory is already owned: {path}")

    # SDK versions predating explicit paths flattened the ID. A matching
    # basename alone is not proof: a_b/c and a/b_c both used a_b_c.
    legacy_name = plugin_id.replace("/", "_")
    if sdk and legacy_name != path.name and not any(c in legacy_name for c in "\\:\0"):
        legacy = path.parent / legacy_name
        previous = owners / legacy_name
        if (
            legacy.is_dir()
            and not legacy.is_symlink()
            and not legacy.is_junction()
            and not (installation.parent / legacy_name).exists()
        ):
            if (
                not path.exists()
                and not owner.exists()
                and not previous.is_symlink()
                and previous.is_file()
                and previous.read_text(encoding="utf-8") == plugin_id
            ):
                legacy.rename(path)
                try:
                    previous.rename(owner)
                except OSError:
                    path.rename(legacy)
                    raise
            else:
                logger.warning(
                    "Preserving legacy plugin data at %s without merging it into %s",
                    legacy,
                    path,
                )

    if not owner.exists():
        if "_" in path.name and path.exists() and any(path.iterdir()):
            # Never expose a previous Runner's ambiguous alias to a new plugin.
            raise ValueError(
                f"Cannot verify ownership of existing data at {path} for {plugin_id}. "
                "Back up the directory and verify its owner before retrying."
            )
        owners.mkdir(parents=True, exist_ok=True)
        with owner.open("x", encoding="utf-8") as stream:
            stream.write(plugin_id)
    path.mkdir(exist_ok=True)
    return path


def delete_plugin_data(installation: Path, plugin_id: str | None, *, sdk: bool) -> None:
    """Delete local installation data only when ownership can be established.

    Args:
        installation: Path of the uninstalled local plugin.
        plugin_id: Full ID recovered from the manifest, if available.
        sdk: Require an explicit ownership record for SDK directories.

    Raises:
        ValueError: The data directory is unsafe.
        OSError: A file could not be read or deleted.
    """
    path = plugin_data_dir(installation)
    owner = path.parent / ".owners" / path.name
    if owner.exists():
        if owner.read_text(encoding="utf-8") != plugin_id:
            logger.warning("Preserving another plugin's data at %s", path)
            return
    elif sdk or (
        "_" in path.name and (path.parent.parent / "sdk_assets" / path.name).is_dir()
    ):
        # A native installation name may match an older Runner's flattened
        # ID. Its Host asset namespace is evidence of a possible collision.
        if path.exists():
            logger.warning("Preserving unverified plugin data at %s", path)
        return
    remove_dir(str(path))
    owner.unlink(missing_ok=True)
    if not sdk:
        legacy = path.parent.parent / "plugins_data" / path.name
        if not legacy.parent.is_symlink() and not legacy.parent.is_junction():
            remove_dir(str(legacy))
