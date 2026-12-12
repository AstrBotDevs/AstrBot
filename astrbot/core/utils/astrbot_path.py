"""Centralized AstrBot path helpers.

Project path:
- Fixed to the source tree location.

Root path:
- Defaults to the current working directory.
- Can be overridden with the ``ASTRBOT_ROOT`` environment variable.

Data subdirectories:
- Most runtime data lives under ``<root>/data``.
- A few tool-runtime files intentionally live under the system temporary
  directory as ``.astrbot``.
"""

import os
import tempfile
from functools import lru_cache
from pathlib import Path

from astrbot.core.utils.runtime_env import is_packaged_desktop_runtime


@lru_cache(maxsize=64)
def _realpath_cached(raw_path: str) -> str:
    """Resolve and cache ``os.path.realpath`` for static AstrBot directory roots."""
    return os.path.realpath(raw_path)


def _resolve_static_path(raw_path: str) -> str:
    """Normalize relative inputs against cwd before cached realpath lookup."""
    if not os.path.isabs(raw_path):
        raw_path = os.path.abspath(raw_path)
    return _realpath_cached(raw_path)


def get_astrbot_path() -> str:
    """Return the AstrBot project source path."""
    return _resolve_static_path(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../../"),
    )


def get_astrbot_root() -> str:
    """Return the AstrBot root directory."""
    if path := os.environ.get("ASTRBOT_ROOT"):
        return _resolve_static_path(path)
    if is_packaged_desktop_runtime():
        return _resolve_static_path(os.path.join(os.path.expanduser("~"), ".astrbot"))
    return _resolve_static_path(os.getcwd())


def get_astrbot_data_path() -> str:
    """Return the AstrBot data directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_root(), "data"))


def get_astrbot_config_path() -> str:
    """Return the AstrBot config directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "config"))


def get_astrbot_plugin_path() -> str:
    """Return the AstrBot plugin directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "plugins"))


def get_astrbot_builtin_plugin_path() -> str:
    """Return the AstrBot built-in plugin directory path."""
    return _resolve_static_path(
        os.path.join(get_astrbot_path(), "astrbot", "builtin_stars")
    )


def get_astrbot_plugin_data_path() -> str:
    """Return the AstrBot plugin data directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "plugin_data"))


def get_astrbot_t2i_templates_path() -> str:
    """Return the AstrBot T2I templates directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "t2i_templates"))


def get_astrbot_webchat_path() -> str:
    """Return the AstrBot WebChat data directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "webchat"))


def get_astrbot_temp_path() -> str:
    """Return the AstrBot temporary data directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "temp"))


def get_astrbot_skills_path() -> str:
    """Return the AstrBot skills directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "skills"))


def get_astrbot_workspaces_path() -> str:
    """Return the AstrBot workspaces directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "workspaces"))


def get_astrbot_system_tmp_path() -> str:
    """Return the shared system temporary directory used by local tools.

    The directory is the ``.astrbot`` entry of the system temporary
    directory. When the system temporary directory is unusable, Python falls
    back to the current working directory, which is where ``astrbot init``
    leaves the ``.astrbot`` marker file. In that case a sibling directory is
    used so the marker file is never shadowed by a directory.

    Returns:
        Absolute path of the shared system temporary directory.
    """
    system_tmp = Path(tempfile.gettempdir())
    candidate = system_tmp / ".astrbot"
    if candidate.is_file():
        candidate = system_tmp / ".astrbot-tmp"
    return _resolve_static_path(str(candidate))


def get_astrbot_site_packages_path() -> str:
    """Return the AstrBot third-party site-packages directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "site-packages"))


def get_astrbot_knowledge_base_path() -> str:
    """Return the AstrBot knowledge base root path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "knowledge_base"))


def get_astrbot_backups_path() -> str:
    """Return the AstrBot backups directory path."""
    return _resolve_static_path(os.path.join(get_astrbot_data_path(), "backups"))
