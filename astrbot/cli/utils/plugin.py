import shutil
import tempfile
import uuid
from enum import Enum
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from zipfile import ZipFile

import click
import httpx
import yaml

from astrbot.core.config.default import PLUGIN_DEFAULT_REGISTRY_URL

from .version_comparator import VersionComparator


class PluginStatus(str, Enum):
    INSTALLED = "installed"
    NEED_UPDATE = "needs-update"
    NOT_INSTALLED = "not-installed"
    NOT_PUBLISHED = "unpublished"


LOCAL_PLUGIN_COPY_IGNORE = shutil.ignore_patterns(
    ".git",
    "__pycache__",
    "*.pyc",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    ".zed",
)


def _validate_plugin_dir_name(plugin_name: str, source_path: Path) -> str:
    plugin_name = plugin_name.strip()
    plugin_path = Path(plugin_name)
    has_separator = "/" in plugin_name or "\\" in plugin_name
    if (
        not plugin_name
        or plugin_name in {".", ".."}
        or plugin_path.is_absolute()
        or has_separator
        or plugin_path.name != plugin_name
    ):
        raise click.ClickException(
            f"Local plugin {source_path} metadata.yaml has invalid name: {plugin_name}"
        )
    return plugin_name


def download_repository(
    url: str,
    target_path: Path,
    proxy: str | None = None,
    *,
    revision: str | None = None,
) -> None:
    """Download repository source without requiring a local Git executable.

    Args:
        url: Supported repository URL.
        target_path: Directory that will receive the repository source.
        proxy: Optional URL-prefix mirror for the archive request.
        revision: Specific tag, branch, or commit to download.

    Raises:
        ValueError: If the repository URL is unsupported or invalid.
        httpx.HTTPError: If the repository archive cannot be downloaded.
    """
    from astrbot.core.repository import GitHubRepository

    temp_dir = Path(tempfile.mkdtemp())
    try:
        repository = GitHubRepository.parse(url)
        reference = (
            f"revision {revision}"
            if revision is not None
            else f"branch {repository.branch}"
            if repository.branch
            else "default reference HEAD"
        )
        click.echo(
            f"Downloading {repository.owner}/{repository.name} from GitHub {reference}"
        )
        download_url = (
            repository.revision_archive_url(revision)
            if revision is not None
            else repository.archive_url
        )
        if proxy:
            download_url = f"{proxy.rstrip('/')}/{download_url}"

        with httpx.Client(follow_redirects=True, trust_env=True) as client:
            response = client.get(download_url)
            response.raise_for_status()
            zip_content = BytesIO(response.content)
        with ZipFile(zip_content) as z:
            z.extractall(temp_dir)
            namelist = z.namelist()
            root_dir = Path(namelist[0]).parts[0] if namelist else ""
            if target_path.exists():
                shutil.rmtree(target_path)
            shutil.move(temp_dir / root_dir, target_path)
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


def resolve_contract_repository(source: str) -> tuple[str, str | None]:
    """Resolve a WebUI marketplace link to its plugin repository.

    Args:
        source: Repository URL or WebUI marketplace details or install link.

    Returns:
        The repository URL and the marketplace plugin ID, when present.

    Raises:
        ValueError: If the marketplace link, registry, or entry is invalid.
        httpx.HTTPError: If downloading the marketplace index fails.
    """
    link = urlsplit(source)
    route = urlsplit(link.fragment) if link.fragment else link
    query = parse_qs(route.query, keep_blank_values=True)
    path = route.path.rstrip("/")
    if path == "/extension/plugins" and "market_plugin_id" in query:
        plugin_ids = query["market_plugin_id"]
    elif path.startswith(("/extension/plugins/market/", "/extension/market/")):
        plugin_ids = [unquote(path.split("/market/", 1)[1])]
    else:
        return source, None
    if (
        len(plugin_ids) != 1
        or len(plugin_ids[0].split("/")) != 2
        or not all(plugin_ids[0].split("/"))
        or "install_url" in query
    ):
        raise ValueError("Expected one marketplace plugin ID in the form author/name")
    plugin_id = plugin_ids[0]
    registry_urls = query.get("registry_url", [PLUGIN_DEFAULT_REGISTRY_URL])
    registry_url = registry_urls[0]
    registry = urlsplit(registry_url)
    if (
        len(registry_urls) != 1
        or registry.scheme != "https"
        or not registry.hostname
        or registry.username is not None
        or registry.fragment
    ):
        raise ValueError("Expected one HTTPS marketplace registry URL")
    with httpx.Client(follow_redirects=True) as client:
        response = client.get(registry_url)
        response.raise_for_status()
        entries = response.json()
    if isinstance(entries, dict):
        for key, entry in entries.items():
            if key == "$meta" or not isinstance(entry, dict):
                continue
            name = entry.get("name") or key
            if plugin_id in {key, f"{entry.get('author')}/{name}"}:
                repo = entry.get("repo")
                if isinstance(repo, str) and repo.strip():
                    return repo, plugin_id
                break
    raise ValueError(f"Marketplace entry {plugin_id!r} has no repository")


def load_yaml_metadata(plugin_dir: Path) -> dict:
    """Load plugin metadata from metadata.yaml file

    Args:
        plugin_dir: Plugin directory path

    Returns:
        dict: Dictionary containing metadata, or empty dict if loading fails

    """
    yaml_path = plugin_dir / "metadata.yaml"
    if yaml_path.exists():
        try:
            return yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
        except Exception as e:
            click.echo(f"Failed to read {yaml_path}: {e}", err=True)
    return {}


def build_plug_list(plugins_dir: Path) -> list:
    """Build plugin list containing local and online plugin information

    Args:
        plugins_dir (Path): Plugin directory path

    Returns:
        list: List of dicts containing plugin information

    """
    # Get local plugin info
    result = []
    if plugins_dir.is_dir():
        for plugin_dir in plugins_dir.iterdir():
            if not plugin_dir.is_dir():
                continue

            # Load metadata from metadata.yaml
            metadata = load_yaml_metadata(plugin_dir)

            if "desc" not in metadata and "description" in metadata:
                metadata["desc"] = metadata["description"]

            # If metadata loaded successfully, add to result list
            if metadata and all(
                k in metadata for k in ["name", "desc", "version", "author", "repo"]
            ):
                result.append(
                    {
                        "name": str(metadata.get("name", "")),
                        "desc": str(metadata.get("desc", "")),
                        "version": str(metadata.get("version", "")),
                        "author": str(metadata.get("author", "")),
                        "repo": str(metadata.get("repo", "")),
                        "status": PluginStatus.INSTALLED,
                        "local_path": str(plugin_dir),
                    },
                )

    # Get online plugin list
    online_plugins_dict = {}
    try:
        with httpx.Client() as client:
            resp = client.get(PLUGIN_DEFAULT_REGISTRY_URL)
            resp.raise_for_status()
            data = resp.json()
            for plugin_id, plugin_info in data.items():
                if plugin_id == "$meta":
                    continue
                online_plugins_dict[str(plugin_id)] = {
                    "name": str(plugin_id),
                    "desc": str(plugin_info.get("desc", "")),
                    "version": str(plugin_info.get("version", "")),
                    "author": str(plugin_info.get("author", "")),
                    "repo": str(plugin_info.get("repo", "")),
                    "status": PluginStatus.NOT_INSTALLED,
                    "local_path": None,
                }
    except Exception as e:
        click.echo(f"Failed to get online plugin list: {e}", err=True)

    # Compare with online plugins and update status
    for local_plugin in result:
        online_plugin = online_plugins_dict.pop(local_plugin["name"], None)
        if online_plugin is None:
            # Local plugin is not published online
            local_plugin["status"] = PluginStatus.NOT_PUBLISHED
            continue

        if (
            VersionComparator.compare_version(
                local_plugin["version"],
                online_plugin["version"],
            )
            < 0
        ):
            local_plugin["status"] = PluginStatus.NEED_UPDATE

    # Add uninstalled online plugins
    result.extend(online_plugins_dict.values())

    return result


def _cleanup_local_plugin_target(target_path: Path) -> None:
    if target_path.is_symlink() or target_path.is_file():
        target_path.unlink(missing_ok=True)
    elif target_path.exists():
        shutil.rmtree(target_path, ignore_errors=True)


def _copy_local_plugin(source_path: Path, plugins_dir: Path, target_path: Path) -> None:
    temp_target = plugins_dir / f".{target_path.name}.tmp-{uuid.uuid4().hex}"
    try:
        shutil.copytree(source_path, temp_target, ignore=LOCAL_PLUGIN_COPY_IGNORE)
        temp_target.rename(target_path)
    except FileExistsError:
        raise click.ClickException(
            f"Plugin {target_path.name} already exists"
        ) from None
    except Exception:
        raise
    finally:
        if temp_target.exists() or temp_target.is_symlink():
            _cleanup_local_plugin_target(temp_target)


def install_local_plugin(
    source_path: Path,
    plugins_dir: Path,
    editable: bool = False,
) -> None:
    """Install a plugin from a local directory."""
    source_path = source_path.expanduser().resolve()
    plugins_dir = plugins_dir.resolve()

    if not source_path.exists() or not source_path.is_dir():
        raise click.ClickException(f"Local plugin path does not exist: {source_path}")

    metadata = load_yaml_metadata(source_path)
    plugin_name = metadata.get("name")
    if not isinstance(plugin_name, str) or not plugin_name.strip():
        raise click.ClickException(
            f"Local plugin {source_path} must contain metadata.yaml with a valid name"
        )
    plugin_name = _validate_plugin_dir_name(plugin_name, source_path)

    target_path = plugins_dir / plugin_name
    if target_path.exists():
        raise click.ClickException(f"Plugin {plugin_name} already exists")

    try:
        plugins_dir.mkdir(parents=True, exist_ok=True)
        if editable:
            try:
                target_path.symlink_to(source_path, target_is_directory=True)
            except OSError as e:
                raise click.ClickException(
                    f"Failed to create symlink for editable install: {e}. "
                    "On Windows, you may need to run as Administrator or enable Developer Mode."
                ) from e
        else:
            _copy_local_plugin(source_path, plugins_dir, target_path)
        click.echo(f"Plugin {plugin_name} installed successfully from {source_path}")
    except FileExistsError:
        raise click.ClickException(f"Plugin {plugin_name} already exists") from None
    except click.ClickException:
        raise
    except Exception as e:
        if editable and target_path.is_symlink():
            _cleanup_local_plugin_target(target_path)
        raise click.ClickException(
            f"Error installing local plugin {plugin_name}: {e}"
        ) from e


def manage_plugin(
    plugin: dict,
    plugins_dir: Path,
    is_update: bool = False,
    proxy: str | None = None,
) -> None:
    """Install or update a plugin

    Args:
        plugin (dict): Plugin info dict
        plugins_dir (Path): Plugins directory
        is_update (bool, optional): Whether this is an update operation. Defaults to False
        proxy (str, optional): Proxy server address

    """
    plugin_name = plugin["name"]
    repo_url = plugin["repo"]

    # If updating and local path exists, use it directly
    if is_update and plugin.get("local_path"):
        target_path = Path(plugin["local_path"])
    else:
        target_path = plugins_dir / plugin_name

    backup_path = Path(f"{target_path}_backup") if is_update else None

    # Check if plugin exists
    if is_update and not target_path.exists():
        raise click.ClickException(
            f"Plugin {plugin_name} is not installed and cannot be updated"
        )

    # Backup existing plugin
    if is_update and backup_path is not None and backup_path.exists():
        shutil.rmtree(backup_path)
    if is_update and backup_path is not None:
        shutil.copytree(target_path, backup_path)

    try:
        click.echo(
            f"{'Updating' if is_update else 'Downloading'} plugin {plugin_name} from {repo_url}...",
        )
        download_repository(repo_url, target_path, proxy)

        # Update succeeded, delete backup
        if is_update and backup_path is not None and backup_path.exists():
            shutil.rmtree(backup_path)
        click.echo(
            f"Plugin {plugin_name} {'updated' if is_update else 'installed'} successfully"
        )
    except Exception as e:
        if target_path.exists():
            shutil.rmtree(target_path, ignore_errors=True)
        if is_update and backup_path is not None and backup_path.exists():
            shutil.move(backup_path, target_path)
        raise click.ClickException(
            f"Error {'updating' if is_update else 'installing'} plugin {plugin_name}: {e}",
        )
