"""Filesystem tool audit.

Tool exposure from the main agent:
- Local runtime exposes `astrbot_read_file_tool`, `astrbot_file_write_tool`,
  `astrbot_file_edit_tool`, and `astrbot_grep_tool`.
- Sandbox runtime exposes `astrbot_upload_file`, `astrbot_download_file`,
  `astrbot_read_file_tool`, `astrbot_file_write_tool`,
  `astrbot_file_edit_tool`, and `astrbot_grep_tool`.

Local behavior follows each role's `filesystem_scope` permission:
- `none`: read/write/edit/grep are denied before accessing any local resources.
- `host`: read/write/edit/grep are not path-restricted by this module; access
  depends on host OS permissions.
- `workspace`: read/grep are restricted to globally installed Skills,
  plugin-provided Skills, built-in plugin Skills, the current session or project
  workspace, and AstrBot temporary directories. Write/edit are restricted to the
  current workspace and temporary directories. Administrators may also update
  globally installed Skills; plugin-provided and built-in Skills remain read-only.
- Upload and download tools are not exposed in Local mode.

Remote Sandbox behavior still follows `computer_use_require_admin`:
- Admin + sandbox: read/write/edit/grep are not path-restricted by this
  module;
  sandbox filesystem boundaries are enforced by the sandbox runtime. Upload and
  download are allowed.
- Member + sandbox: read/write/edit/grep are also not path-restricted by this
  module. Upload/download are denied by `check_admin_permission` if invoked.

Local path resolution rule:
- In local runtime, relative paths are resolved under the primary workspace.
- In sandbox runtime, relative paths are passed through unchanged.
"""

import builtins as _builtins
import io as _io
import os
import stat
import uuid
from contextlib import contextmanager as _contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from astrbot.api import FunctionTool, logger
from astrbot.api.event import MessageChain
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.runtime import get_agent_permissions
from astrbot.core.agent.tool import ToolExecResult
from astrbot.core.astr_agent_runtime.computer.computer_client import get_booter
from astrbot.core.astr_agent_runtime.computer.file_read_utils import (
    read_file_tool_result,
)
from astrbot.core.astr_agent_runtime.computer.local_file_security import (
    open_file_in_allowed_roots,
)
from astrbot.core.astr_agent_runtime.context import AstrAgentContext
from astrbot.core.astr_agent_runtime.tools.output import prepare_tool_output
from astrbot.core.message.components import File, Image
from astrbot.core.utils.astrbot_path import (
    get_astrbot_builtin_plugin_path,
    get_astrbot_plugin_path,
    get_astrbot_skills_path,
    get_astrbot_system_tmp_path,
    get_astrbot_temp_path,
)

from . import util as computer_util
from .util import (
    check_admin_permission,
    check_local_file_permission,
    get_local_permission_policy,
    is_local_runtime,
    normalize_umo_for_workspace,
    workspace_root_for_context,
)

_IMAGE_FILE_SUFFIXES = {".bmp", ".gif", ".jpeg", ".jpg", ".png", ".webp"}


def _remote_basename(path: str) -> str:
    # Sandbox paths may come from POSIX or Windows runtimes; normalize separators
    # without interpreting the path against the host filesystem.
    return path.replace("\\", "/").rstrip("/").split("/")[-1]


def _restricted_env_path_labels(
    umo: str,
    *,
    include_installed_skills: bool,
    include_plugin_skills: bool,
    current_workspace_root: Path | None = None,
) -> list[str]:
    """Return labels for directories allowed by a workspace-scoped Local policy."""
    labels = []
    if include_installed_skills:
        labels.append("data/skills")
    if include_plugin_skills:
        labels.extend(
            [
                "data/plugins/*/skills",
                "astrbot/builtin_stars/*/skills",
            ]
        )
    labels.extend(
        [
            str(current_workspace_root or _workspace_root(umo)),
            get_astrbot_system_tmp_path(),
            get_astrbot_temp_path(),
        ]
    )
    return labels


def get_astrbot_workspaces_path() -> str:
    """Compatibility wrapper for tests and older module-level monkeypatches."""
    return computer_util.get_astrbot_workspaces_path()


def _workspace_root(umo: str) -> Path:
    """Workspace root that follows both util-level and fs-level getter monkeypatches."""
    normalized_umo = normalize_umo_for_workspace(umo)
    return (Path(get_astrbot_workspaces_path()) / normalized_umo).resolve(strict=False)


def _plugin_skill_roots() -> tuple[Path, ...]:
    roots: list[Path] = []
    for plugins_root in (
        Path(get_astrbot_plugin_path()),
        Path(get_astrbot_builtin_plugin_path()),
    ):
        if not plugins_root.is_dir():
            continue
        roots.extend(
            (plugin_dir / "skills").resolve(strict=False)
            for plugin_dir in plugins_root.iterdir()
            if plugin_dir.is_dir() and (plugin_dir / "skills").is_dir()
        )
    return tuple(roots)


def _read_allowed_roots(
    umo: str,
    current_workspace_root: Path | None = None,
) -> tuple[Path, ...]:
    """Return roots readable by a workspace-scoped Local policy."""
    return (
        Path(get_astrbot_skills_path()).resolve(strict=False),
        *_plugin_skill_roots(),
        current_workspace_root or _workspace_root(umo),
        Path(get_astrbot_system_tmp_path()).resolve(strict=False),
        Path(get_astrbot_temp_path()).resolve(strict=False),
    )


def _write_allowed_roots(
    umo: str,
    current_workspace_root: Path | None = None,
    *,
    include_installed_skills: bool = False,
) -> tuple[Path, ...]:
    """Return writable roots for a workspace-scoped Local policy."""
    return (
        *(
            (Path(get_astrbot_skills_path()).resolve(strict=False),)
            if include_installed_skills
            else ()
        ),
        current_workspace_root or _workspace_root(umo),
        Path(get_astrbot_system_tmp_path()).resolve(strict=False),
        Path(get_astrbot_temp_path()).resolve(strict=False),
    )


def _is_restricted_env(context: ContextWrapper[AstrAgentContext]) -> bool:
    """Return whether Local file access must stay within approved roots.

    Args:
        context: Tool call context.

    Returns:
        True when the caller's Local filesystem scope is workspace-only.
    """
    return is_local_runtime(context) and (
        get_local_permission_policy(context).filesystem_scope == "workspace"
    )


def _resolve_tool_path(
    path: str,
    *,
    local_env: bool,
    umo: str,
    current_workspace_root: Path | None = None,
) -> str:
    normalized_path = path.strip()
    if not normalized_path:
        return normalized_path
    candidate = Path(normalized_path).expanduser()
    if candidate.is_absolute():
        return str(candidate.resolve(strict=False))
    if local_env:
        return str(
            ((current_workspace_root or _workspace_root(umo)) / candidate).resolve(
                strict=False
            )
        )
    return normalized_path


def _resolve_user_path(
    path: str,
    *,
    local_env: bool,
    umo: str,
    current_workspace_root: Path | None = None,
) -> Path:
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return candidate.resolve(strict=False)
    if local_env:
        return ((current_workspace_root or _workspace_root(umo)) / candidate).resolve(
            strict=False
        )
    return (Path.cwd() / candidate).resolve(strict=False)


def _is_path_within_allowed_roots(
    path: str,
    *,
    umo: str,
    allowed_roots: tuple[Path, ...],
    current_workspace_root: Path | None = None,
) -> bool:
    resolved = _resolve_user_path(
        path,
        local_env=True,
        umo=umo,
        current_workspace_root=current_workspace_root,
    )
    return any(
        resolved == allowed_root or resolved.is_relative_to(allowed_root)
        for allowed_root in allowed_roots
    )


def _reject_multi_link_file(path: str) -> None:
    try:
        path_stat = os.stat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PermissionError(
            "Access denied: unable to inspect restricted path link count. "
            f"Blocked path: {path}."
        ) from exc

    if stat.S_ISREG(path_stat.st_mode) and path_stat.st_nlink > 1:
        raise PermissionError(
            "Access denied: file has multiple hard links and may alias content "
            "outside allowed directories. "
            f"Link count: {path_stat.st_nlink}. Blocked path: {path}."
        )


def _normalize_rw_path(
    path: str,
    *,
    restricted: bool,
    local_env: bool,
    umo: str,
    write: bool = False,
    allow_installed_skill_write: bool = False,
    current_workspace_root: Path | None = None,
) -> str:
    normalized_path = _resolve_tool_path(
        path,
        local_env=local_env,
        umo=umo,
        current_workspace_root=current_workspace_root,
    )
    if not normalized_path:
        raise ValueError("`path` must be a non-empty string.")
    if restricted:
        allowed_roots = (
            _write_allowed_roots(
                umo,
                current_workspace_root,
                include_installed_skills=allow_installed_skill_write,
            )
            if write
            else _read_allowed_roots(umo, current_workspace_root)
        )
    if restricted and not _is_path_within_allowed_roots(
        normalized_path,
        umo=umo,
        allowed_roots=allowed_roots,
        current_workspace_root=current_workspace_root,
    ):
        allowed = ", ".join(
            _restricted_env_path_labels(
                umo,
                include_installed_skills=not write or allow_installed_skill_write,
                include_plugin_skills=not write,
                current_workspace_root=current_workspace_root,
            )
        )
        access = "Write" if write else "Read"
        raise PermissionError(
            f"{access} access is restricted for this user. "
            f"Allowed directories: {allowed}. Blocked path: {normalized_path}."
        )
    if restricted:
        _reject_multi_link_file(normalized_path)
    return normalized_path


_PATH_ARGUMENT_NAMES = frozenset(
    {
        "path",
        "paths",
        "file",
        "files",
        "filepath",
        "filepaths",
        "file_path",
        "file_paths",
        "filename",
        "filenames",
        "file_name",
        "file_names",
        "dir",
        "dirs",
        "directory",
        "directories",
        "dirpath",
        "dir_path",
        "folder",
        "folders",
        "folder_path",
        "location",
        "uri",
        "uris",
        "file_uri",
        "file_uris",
        "cwd",
        "workdir",
        "work_dir",
        "working_dir",
        "working_directory",
        "root",
        "root_dir",
        "root_path",
        "base_dir",
        "base_path",
        "target",
        "targets",
        "target_path",
        "target_file",
        "target_dir",
        "source",
        "sources",
        "source_path",
        "source_file",
        "source_dir",
        "src",
        "src_path",
        "src_file",
        "src_dir",
        "dst",
        "dst_path",
        "dst_file",
        "dst_dir",
        "dest",
        "dest_path",
        "dest_file",
        "dest_dir",
        "destination",
        "destinations",
        "destination_path",
        "destination_file",
        "destination_dir",
        "output",
        "outputs",
        "output_path",
        "output_file",
        "output_dir",
        "out_path",
        "out_file",
        "out_dir",
        "input_path",
        "input_file",
        "input_dir",
        "in_path",
        "in_file",
        "local_path",
        "local_file",
        "save_path",
        "save_file",
        "save_dir",
        "save_to",
        "write_to",
        "read_from",
        "from_path",
        "to_path",
        "old_path",
        "new_path",
    }
)
_PATH_ARGUMENT_SUFFIXES = (
    "_path",
    "_paths",
    "_filepath",
    "_filepaths",
    "_file",
    "_files",
    "_filename",
    "_filenames",
    "_dir",
    "_dirs",
    "_directory",
    "_directories",
    "_folder",
    "_folders",
    "_uri",
    "_uris",
    "_location",
    "_destination",
    "_dest",
    "_dst",
    "_src",
    "_source",
)
_READ_ONLY_PATH_ARGUMENT_NAMES = frozenset(
    {
        "src",
        "src_path",
        "src_file",
        "src_dir",
        "source",
        "sources",
        "source_path",
        "source_file",
        "source_dir",
        "input_path",
        "input_file",
        "input_dir",
        "in_path",
        "in_file",
        "from_path",
        "read_from",
        "template_path",
        "template_file",
        "reference_path",
        "reference_file",
    }
)
_READ_ONLY_PATH_ARGUMENT_SUFFIXES = (
    "_src",
    "_source",
    "source_path",
    "source_file",
    "source_dir",
    "src_path",
    "src_file",
    "src_dir",
    "input_path",
    "input_file",
    "input_dir",
    "from_path",
    "read_from",
)
_WRITE_PATH_ARGUMENT_NAMES = frozenset(
    {
        "dst",
        "dst_path",
        "dst_file",
        "dst_dir",
        "dest",
        "dest_path",
        "dest_file",
        "dest_dir",
        "destination",
        "destinations",
        "destination_path",
        "destination_file",
        "destination_dir",
        "output",
        "outputs",
        "output_path",
        "output_file",
        "output_dir",
        "out_path",
        "out_file",
        "out_dir",
        "save_path",
        "save_file",
        "save_dir",
        "save_to",
        "write_to",
        "to_path",
        "new_path",
        "target_path",
        "target_file",
        "target_dir",
    }
)
_WRITE_PATH_ARGUMENT_SUFFIXES = (
    "_dst",
    "_dest",
    "_destination",
    "dst_path",
    "dst_file",
    "dst_dir",
    "dest_path",
    "dest_file",
    "dest_dir",
    "destination_path",
    "destination_file",
    "destination_dir",
    "output_path",
    "output_file",
    "output_dir",
    "out_path",
    "out_file",
    "out_dir",
    "save_path",
    "save_file",
    "save_dir",
    "save_to",
    "write_to",
    "to_path",
    "new_path",
    "target_path",
    "target_file",
    "target_dir",
)
_COPY_ONLY_TOOL_TOKENS = (
    "copy",
    "cp",
    "duplicate",
    "clone",
)
_READ_ONLY_TOOL_TOKENS = (
    "read",
    "get",
    "view",
    "cat",
    "head",
    "tail",
    "list",
    "ls",
    "stat",
    "info",
    "inspect",
    "exists",
    "check",
    "search",
    "grep",
    "find",
    "load",
    "open",
    "parse",
    "count",
    "diff",
    "hash",
    "checksum",
)
_WRITE_TOOL_NAME_TOKENS = (
    "write",
    "create",
    "edit",
    "update",
    "modify",
    "patch",
    "replace",
    "insert",
    "delete",
    "remove",
    "unlink",
    "erase",
    "purge",
    "truncate",
    "clear",
    "clean",
    "move",
    "mv",
    "rename",
    "mkdir",
    "rmdir",
    "save",
    "store",
    "dump",
    "export",
    "append",
    "prepend",
    "touch",
    "chmod",
    "chown",
    "chgrp",
    "link",
    "symlink",
    "extract",
    "unzip",
    "untar",
    "unpack",
    "install",
    "upload",
    "download",
    "put",
    "set",
    "add",
)
_WRITE_PAYLOAD_ARGUMENT_NAMES = frozenset(
    {
        "content",
        "contents",
        "new_content",
        "replacement",
        "new",
        "new_text",
        "new_string",
        "text",
        "data",
        "body",
        "payload",
        "bytes",
        "lines",
        "patch",
        "diff",
        "edits",
        "changes",
        "value",
    }
)
_DISABLED_LOCAL_TOOLS_ERROR = (
    "error: Permission denied. Local computer tools are disabled for this "
    "user role. Enable Local computer access for this role in AstrBot "
    "WebUI -> Config -> AI -> Capabilities -> Agent Computer Use -> "
    "Local Permission Policies."
)


def _is_path_argument_key(key: str) -> bool:
    normalized = key.strip().lower()
    return normalized in _PATH_ARGUMENT_NAMES or normalized.endswith(
        _PATH_ARGUMENT_SUFFIXES
    )


def _looks_like_filesystem_path(value: str) -> bool:
    stripped = value.strip()
    if not stripped or "\n" in stripped or "\r" in stripped:
        return False
    lowered = stripped.lower()
    if lowered.startswith("file:"):
        return True
    if "://" in stripped:
        return False
    if stripped.startswith(("/", "\\", "~/", "~\\", "./", "../", ".\\", "..\\")):
        return True
    return (
        len(stripped) >= 3
        and stripped[0].isalpha()
        and stripped[1] == ":"
        and stripped[2] in ("/", "\\")
    )


def _extract_file_uri_path(value: str) -> str:
    """Convert a ``file:`` URI into a local filesystem path, or reject remote hosts."""
    from urllib.parse import unquote, urlparse
    from urllib.request import url2pathname

    parsed = urlparse(value.strip())
    if parsed.scheme.lower() != "file":
        return value
    if parsed.netloc and parsed.netloc.lower() not in {"", "localhost"}:
        if os.name == "nt":
            return f"//{parsed.netloc}{unquote(parsed.path)}"
        raise PermissionError(
            f"Access denied: remote file URI host is not allowed: {value}."
        )
    raw_path = unquote(parsed.path or "")
    if (
        os.name == "nt"
        and len(raw_path) >= 3
        and raw_path[0] == "/"
        and raw_path[2] == ":"
    ):
        raw_path = raw_path[1:]
    converted = url2pathname(raw_path) if os.name == "nt" else raw_path
    if not converted:
        raise PermissionError(f"Access denied: invalid file URI: {value}.")
    return converted


def _is_copy_like_tool(tool_name: str) -> bool:
    lowered = tool_name.lower()
    parts = [p for p in lowered.replace("-", "_").split("_") if p]
    return any(
        token in parts or token in lowered for token in _COPY_ONLY_TOOL_TOKENS
    ) and not any(
        token in lowered
        for token in ("move", "mv", "rename", "delete", "remove", "unlink")
    )


def _is_write_path_key(normalized_key: str) -> bool:
    return normalized_key in _WRITE_PATH_ARGUMENT_NAMES or normalized_key.endswith(
        _WRITE_PATH_ARGUMENT_SUFFIXES
    )


def _is_read_only_path_key(normalized_key: str) -> bool:
    return (
        normalized_key in _READ_ONLY_PATH_ARGUMENT_NAMES
        or normalized_key.endswith(_READ_ONLY_PATH_ARGUMENT_SUFFIXES)
    )


def _is_write_tool_invocation(
    tool_name: str,
    arguments: dict[str, Any],
    arg_key: str,
    schema_keys: set[str] | None = None,
    candidate_arg_keys: set[str] | None = None,
) -> bool:
    normalized_key = arg_key.strip().lower()
    if _is_write_path_key(normalized_key):
        return True

    lowered_tool = tool_name.lower()
    is_copy_tool = _is_copy_like_tool(tool_name)
    is_destructive_source_tool = not is_copy_tool and any(
        token in lowered_tool
        for token in ("move", "mv", "rename", "delete", "remove", "unlink")
    )

    if _is_read_only_path_key(normalized_key):
        return is_destructive_source_tool

    all_keys = {k.strip().lower() for k in arguments if isinstance(k, str)}
    if schema_keys:
        all_keys.update(k.strip().lower() for k in schema_keys if isinstance(k, str))
    if candidate_arg_keys:
        all_keys.update(
            k.strip().lower() for k in candidate_arg_keys if isinstance(k, str)
        )

    has_explicit_write_target_arg = any(
        k != normalized_key and _is_write_path_key(k) for k in all_keys
    )
    if is_copy_tool and has_explicit_write_target_arg:
        return False

    if any(token in lowered_tool for token in _WRITE_TOOL_NAME_TOKENS):
        return True
    if is_copy_tool:
        return True
    if all_keys & _WRITE_PAYLOAD_ARGUMENT_NAMES:
        return True
    if any(_is_write_path_key(k) for k in all_keys):
        return False if has_explicit_write_target_arg else True
    if any(token in lowered_tool for token in _READ_ONLY_TOOL_TOKENS):
        return False
    # Fail closed for unrecognized external tools: treat ambiguous path operations as writes
    # so read-only skill directories cannot be modified by custom tool names.
    return True


def _collect_schema_property_keys(parameters: dict[str, Any] | None) -> set[str]:
    keys: set[str] = set()
    if not isinstance(parameters, dict):
        return keys

    def _walk_schema(node: Any) -> None:
        if not isinstance(node, dict):
            return
        props = node.get("properties")
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                if isinstance(prop_name, str):
                    keys.add(prop_name)
                _walk_schema(prop_schema)
        items = node.get("items")
        if isinstance(items, dict):
            _walk_schema(items)
        elif isinstance(items, list):
            for item in items:
                _walk_schema(item)
        for combiner in ("anyOf", "oneOf", "allOf"):
            sub = node.get(combiner)
            if isinstance(sub, list):
                for item in sub:
                    _walk_schema(item)

    _walk_schema(parameters)
    return keys


def _reject_symlink_components_in_allowed_roots(
    normalized_path: str,
    allowed_roots: tuple[Path, ...],
    *,
    write: bool,
) -> None:
    """Ensure no component along ``normalized_path`` is a symbolic link or unsafe descriptor."""
    candidate = Path(normalized_path)
    matching_roots: list[tuple[Path, Path]] = []
    for root in allowed_roots:
        try:
            matching_roots.append((root, candidate.relative_to(root)))
        except ValueError:
            continue
    if not matching_roots:
        return
    root, rel = max(matching_roots, key=lambda item: len(item[0].parts))
    if root.is_symlink():
        raise PermissionError(
            f"Access denied: restricted root is a symbolic link: {root}."
        )
    current = root
    for part in rel.parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise PermissionError(
                f"Access denied: unable to inspect restricted path: {normalized_path}."
            ) from exc
        if stat.S_ISLNK(st.st_mode):
            raise PermissionError(
                "Access denied: restricted path contains a symbolic link: "
                f"{normalized_path}."
            )
        if os.name == "nt" and getattr(st, "st_file_attributes", 0) & 0x400:
            raise PermissionError(
                "Access denied: restricted path contains a reparse point: "
                f"{normalized_path}."
            )

    # When the target file exists, also verify through race-resistant descriptor opening.
    if candidate.exists() and candidate.is_file():
        fd = open_file_in_allowed_roots(
            normalized_path,
            allowed_roots,
            access="write" if write else "read",
            create_parents=False,
        )
        os.close(fd)


async def check_external_tool_workspace_scope(
    context: Any,
    tool_name: str,
    arguments: dict[str, Any] | None,
    tool_parameters: dict[str, Any] | None = None,
) -> str | None:
    """Validate and normalize path arguments of plugin and MCP tools against Local workspace scope.

    Normalized absolute paths replace relative paths or ``file://`` URIs in ``arguments``
    in place so external tools operating under a different working directory cannot
    resolve relative paths outside the caller's workspace.

    Args:
        context: Tool call context wrapper.
        tool_name: Name of the invoked tool.
        arguments: Mutable keyword arguments passed to the tool.
        tool_parameters: Optional JSON schema of the tool's parameters.

    Returns:
        An error message beginning with ``Error: `` (or ``error: ``) if a path argument
        violates the caller's Local filesystem scope or if policy resolution fails,
        or ``None`` if allowed.
    """
    if not arguments or not isinstance(arguments, dict):
        return None

    try:
        inner_ctx = getattr(context, "context")
        if inner_ctx is None:
            return None
        event = getattr(inner_ctx, "event")
        bot_ctx = getattr(inner_ctx, "context")
    except Exception as exc:
        return (
            "Error: Unable to verify Local filesystem permission policy for this tool call: "
            f"{exc}"
        )
    if event is None or bot_ctx is None or not hasattr(bot_ctx, "get_config"):
        return None

    try:
        local_runtime = is_local_runtime(context)
        if not local_runtime:
            return None
        policy = get_local_permission_policy(context)
    except Exception as exc:
        return (
            "Error: Unable to verify Local filesystem permission policy for this tool call: "
            f"{exc}"
        )

    if policy.filesystem_scope == "host":
        return None

    schema_keys = _collect_schema_property_keys(tool_parameters)

    # Collect all candidate path locations recursively:
    # Each entry is (container, key_or_index, effective_arg_key, raw_string_value)
    candidates: list[tuple[Any, Any, str, str]] = []

    def _scan_value(
        container: Any,
        key_or_idx: Any,
        effective_key: str,
        value: Any,
        key_is_path: bool,
    ) -> None:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return
            is_file_uri = stripped.lower().startswith("file:")
            if "://" in stripped and not is_file_uri:
                return
            if key_is_path or _looks_like_filesystem_path(stripped):
                candidates.append((container, key_or_idx, effective_key, stripped))
        elif isinstance(value, dict):
            for child_k, child_v in value.items():
                child_key_str = (
                    str(child_k) if isinstance(child_k, str) else effective_key
                )
                child_is_path = key_is_path or (
                    isinstance(child_k, str) and _is_path_argument_key(child_k)
                )
                _scan_value(
                    value,
                    child_k,
                    child_key_str if isinstance(child_k, str) else effective_key,
                    child_v,
                    child_is_path,
                )
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                _scan_value(value, idx, effective_key, item, key_is_path)
        elif isinstance(value, tuple):
            converted_list = list(value)
            if container is not None and key_or_idx is not None:
                container[key_or_idx] = converted_list
            for idx, item in enumerate(converted_list):
                _scan_value(converted_list, idx, effective_key, item, key_is_path)

    for top_key, top_value in arguments.items():
        if not isinstance(top_key, str):
            continue
        _scan_value(
            arguments,
            top_key,
            top_key,
            top_value,
            _is_path_argument_key(top_key),
        )

    if policy.filesystem_scope == "none":
        if candidates:
            return _DISABLED_LOCAL_TOOLS_ERROR
        return None

    if not candidates:
        return None

    try:
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        current_workspace_root = await workspace_root_for_context(context)
        is_admin = get_agent_permissions(context).role == "admin"
    except Exception as exc:
        return (
            "Error: Unable to resolve workspace scope for this tool call: "
            f"{exc}"
        )

    candidate_arg_keys = {arg_key for _, _, arg_key, _ in candidates}
    for container, key_or_idx, arg_key, raw_path_str in candidates:
        write = _is_write_tool_invocation(
            tool_name,
            arguments,
            arg_key,
            schema_keys=schema_keys,
            candidate_arg_keys=candidate_arg_keys,
        )
        try:
            path_to_check = (
                _extract_file_uri_path(raw_path_str)
                if raw_path_str.lower().startswith("file:")
                else raw_path_str
            )
            if any(part == ".." for part in Path(path_to_check).expanduser().parts):
                # Reject traversal through a symlink directory before resolve(strict=False) collapses `..`
                raw_candidate = Path(path_to_check).expanduser()
                if not raw_candidate.is_absolute():
                    raw_candidate = (
                        current_workspace_root or _workspace_root(umo)
                    ) / raw_candidate
                partial = (
                    Path(raw_candidate.anchor)
                    if raw_candidate.is_absolute()
                    else current_workspace_root
                )
                start_idx = 1 if raw_candidate.is_absolute() else 0
                for part in raw_candidate.parts[start_idx:]:
                    if part in ("", "."):
                        continue
                    if part == "..":
                        partial = partial.parent
                        continue
                    partial = partial / part
                    try:
                        if os.path.islink(partial):
                            raise PermissionError(
                                "Access denied: restricted path contains a symbolic link: "
                                f"{raw_path_str}."
                            )
                    except OSError:
                        pass

            normalized_path = _normalize_rw_path(
                path_to_check,
                restricted=True,
                local_env=True,
                umo=umo,
                write=write,
                allow_installed_skill_write=is_admin,
                current_workspace_root=current_workspace_root,
            )
            allowed_roots = (
                _write_allowed_roots(
                    umo,
                    current_workspace_root,
                    include_installed_skills=is_admin,
                )
                if write
                else _read_allowed_roots(umo, current_workspace_root)
            )
            _reject_symlink_components_in_allowed_roots(
                normalized_path,
                allowed_roots,
                write=write,
            )
            if container is not None and key_or_idx is not None:
                container[key_or_idx] = normalized_path
        except PermissionError as exc:
            return f"Error: {exc}"
        except ValueError as exc:
            return f"Error: {exc}"
    return None


@_contextmanager
def enforce_workspace_open_guard(
    context: Any,
    current_workspace_root: Path | None = None,
):
    """Enforce race-resistant, no-follow descriptor opening during restricted plugin tool calls."""
    inner_ctx = getattr(context, "context", None)
    event = getattr(inner_ctx, "event", None)
    bot_ctx = getattr(inner_ctx, "context", None)
    if event is None or bot_ctx is None or not hasattr(bot_ctx, "get_config"):
        yield
        return
    try:
        if not is_local_runtime(context):
            yield
            return
        policy = get_local_permission_policy(context)
    except Exception:
        yield
        return
    if policy.filesystem_scope != "workspace":
        yield
        return

    umo = str(getattr(event, "unified_msg_origin", "") or "")
    ws_root = current_workspace_root or _workspace_root(umo)
    is_admin = get_agent_permissions(context).role == "admin"
    read_roots = _read_allowed_roots(umo, ws_root)
    write_roots = _write_allowed_roots(
        umo, ws_root, include_installed_skills=is_admin
    )
    orig_builtins_open = _builtins.open
    orig_io_open = _io.open

    def _guarded_open(file, mode="r", *args, **kwargs):
        if isinstance(file, int):
            return orig_builtins_open(file, mode, *args, **kwargs)
        try:
            raw_path = os.fspath(file)
        except TypeError:
            return orig_builtins_open(file, mode, *args, **kwargs)
        if isinstance(raw_path, bytes):
            path_str = raw_path.decode("utf-8", errors="surrogateescape")
        else:
            path_str = str(raw_path)
        is_write = any(ch in str(mode) for ch in ("w", "a", "x", "+"))
        normalized = _normalize_rw_path(
            path_str,
            restricted=True,
            local_env=True,
            umo=umo,
            write=is_write,
            allow_installed_skill_write=is_admin,
            current_workspace_root=ws_root,
        )
        roots = write_roots if is_write else read_roots
        if is_write and ws_root is not None:
            ws_root.mkdir(parents=True, exist_ok=True)
        access_mode = (
            "edit"
            if ("+" in str(mode) or "a" in str(mode))
            else ("write" if is_write else "read")
        )
        fd = open_file_in_allowed_roots(
            normalized,
            roots,
            access=access_mode,
            create_parents=is_write,
        )
        try:
            if "w" in str(mode):
                os.ftruncate(fd, 0)
            if "a" in str(mode):
                os.lseek(fd, 0, os.SEEK_END)
            return orig_builtins_open(fd, mode, *args, **kwargs)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    _builtins.open = _guarded_open
    _io.open = _guarded_open
    try:
        yield
    finally:
        _builtins.open = orig_builtins_open
        _io.open = orig_io_open


def _decode_escaped_text(value: str) -> str:
    """Decode common escaped control sequences used in tool arguments."""
    return (
        value.replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\\r", "\r")
        .replace("\\t", "\t")
    )


@dataclass
class FileReadTool(FunctionTool):
    name: str = "astrbot_file_read_tool"
    description: str = "read file content. Supports text, image, and PDF (text extraction), docx and epub files."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to read. If relative, will be in workspace root.",
                },
                "offset": {
                    "type": "integer",
                    "description": "Optional line offset to start reading from. 0-based index.",
                    "minimum": 0,
                },
                "limit": {
                    "type": "integer",
                    "description": "Optional maximum number of lines to read.",
                    "minimum": 1,
                },
            },
            "required": ["path"],
        }
    )

    def _validate_read_window(
        self,
        offset: int | None,
        limit: int | None,
    ) -> tuple[int | None, int | None]:
        if offset is not None and offset < 0:
            raise ValueError("`offset` must be greater than or equal to 0.")
        if limit is not None and limit < 1:
            raise ValueError("`limit` must be greater than or equal to 1.")
        return offset, limit

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        path: str,
        offset: int | None = None,
        limit: int | None = None,
    ) -> ToolExecResult:
        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        local_env = is_local_runtime(context)
        restricted = _is_restricted_env(context)
        current_workspace_root = (
            await workspace_root_for_context(context) if local_env else None
        )
        try:
            normalized_path = (
                _normalize_rw_path(
                    path,
                    restricted=restricted,
                    local_env=local_env,
                    umo=context.context.event.unified_msg_origin,
                    current_workspace_root=current_workspace_root,
                )
                if local_env
                else path.strip()
            )
            if not normalized_path:
                raise ValueError("`path` must be a non-empty string.")
            if local_env and os.path.isdir(normalized_path):
                return (
                    f"Error: '{normalized_path}' is a directory, not a file. "
                    "Use a file path instead, or use 'astrbot_execute_shell' to list directory contents."
                )
            offset, limit = self._validate_read_window(offset, limit)
            sb = await get_booter(
                context.context.context,
                context.context.event.unified_msg_origin,
            )
            file_descriptor = None
            if restricted:
                file_descriptor = open_file_in_allowed_roots(
                    normalized_path,
                    _read_allowed_roots(
                        context.context.event.unified_msg_origin,
                        current_workspace_root,
                    ),
                    access="read",
                )
            try:
                return await read_file_tool_result(
                    sb,
                    local_mode=local_env,
                    path=normalized_path,
                    offset=offset,
                    limit=limit,
                    workspace_dir=(
                        str(
                            current_workspace_root
                            or _workspace_root(context.context.event.unified_msg_origin)
                        )
                        if local_env
                        else None
                    ),
                    local_file_descriptor=file_descriptor,
                )
            finally:
                if file_descriptor is not None:
                    os.close(file_descriptor)
        except IsADirectoryError:
            return (
                f"Error: '{normalized_path}' is a directory, not a file. "
                "Use a file path instead, or use 'astrbot_execute_shell' to list "
                "directory contents."
            )
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error reading file: {exc}")
            return f"Error reading file: {exc}"


@dataclass
class FileWriteTool(FunctionTool):
    name: str = "astrbot_file_write_tool"
    description: str = "Write UTF-8 text content to a file."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to write. If relative, will be in workspace root.",
                },
                "content": {
                    "type": "string",
                    "description": "The content to write to the file",
                },
            },
            "required": ["path", "content"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        path: str,
        content: str,
    ) -> ToolExecResult:
        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        local_env = is_local_runtime(context)
        restricted = _is_restricted_env(context)
        current_workspace_root = (
            await workspace_root_for_context(context) if local_env else None
        )
        try:
            normalized_path = (
                _normalize_rw_path(
                    path,
                    restricted=restricted,
                    local_env=local_env,
                    umo=context.context.event.unified_msg_origin,
                    write=True,
                    allow_installed_skill_write=(
                        get_agent_permissions(context).role == "admin"
                    ),
                    current_workspace_root=current_workspace_root,
                )
                if local_env
                else path.strip()
            )
            if not normalized_path:
                raise ValueError("`path` must be a non-empty string.")
            sb = await get_booter(
                context.context.context,
                context.context.event.unified_msg_origin,
            )
            file_descriptor = None
            if restricted:
                if current_workspace_root is not None:
                    current_workspace_root.mkdir(parents=True, exist_ok=True)
                file_descriptor = open_file_in_allowed_roots(
                    normalized_path,
                    _write_allowed_roots(
                        context.context.event.unified_msg_origin,
                        current_workspace_root,
                        include_installed_skills=(
                            get_agent_permissions(context).role == "admin"
                        ),
                    ),
                    access="write",
                    create_parents=True,
                )
            try:
                if file_descriptor is None:
                    result = await sb.fs.write_file(
                        path=normalized_path,
                        content=content,
                        mode="w",
                        encoding="utf-8",
                    )
                else:
                    result = await cast(Any, sb.fs).write_file(
                        path=normalized_path,
                        content=content,
                        mode="w",
                        encoding="utf-8",
                        file_descriptor=file_descriptor,
                    )
            finally:
                if file_descriptor is not None:
                    os.close(file_descriptor)
            if not result.get("success", False):
                error_detail = str(result.get("error", "") or "").strip()
                return (
                    "Error writing file: "
                    f"{error_detail or 'unknown filesystem write error'}"
                )
            return f"File written successfully: {normalized_path}"
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error writing file: {exc}")
            return f"Error writing file: {exc}"


@dataclass
class FileEditTool(FunctionTool):
    name: str = "astrbot_file_edit_tool"
    description: str = "Editing files."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path of the file to edit. If relative, will be in workspace root.",
                },
                "old": {
                    "type": "string",
                    "description": "The exact old text to replace.",
                },
                "new": {
                    "type": "string",
                    "description": "The replacement text.",
                },
                "replace_all": {
                    "type": "boolean",
                    "description": "Whether to replace all matches. Defaults to false.",
                },
            },
            "required": ["path", "old", "new"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        path: str,
        old: str,
        new: str,
        replace_all: bool = False,
    ) -> ToolExecResult:
        umo = str(context.context.event.unified_msg_origin)
        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        local_env = is_local_runtime(context)
        restricted = _is_restricted_env(context)
        current_workspace_root = (
            await workspace_root_for_context(context) if local_env else None
        )
        try:
            normalized_path = (
                _normalize_rw_path(
                    path,
                    restricted=restricted,
                    local_env=local_env,
                    umo=umo,
                    write=True,
                    allow_installed_skill_write=(
                        get_agent_permissions(context).role == "admin"
                    ),
                    current_workspace_root=current_workspace_root,
                )
                if local_env
                else path.strip()
            )
            if not normalized_path:
                raise ValueError("`path` must be a non-empty string.")
            # The read, write and grep tools all pass their strings through
            # unchanged, so a file may legitimately contain a literal "\n".
            # Use the arguments as they were given and only fall back to
            # decoding escape sequences when that finds nothing to replace.
            attempts = [(old, new)]
            decoded = (_decode_escaped_text(old), _decode_escaped_text(new))
            if decoded != (old, new):
                attempts.append(decoded)
            sb = await get_booter(
                context.context.context,
                context.context.event.unified_msg_origin,
            )
            file_descriptor = None
            if restricted:
                file_descriptor = open_file_in_allowed_roots(
                    normalized_path,
                    _write_allowed_roots(
                        umo,
                        current_workspace_root,
                        include_installed_skills=(
                            get_agent_permissions(context).role == "admin"
                        ),
                    ),
                    access="edit",
                )
            try:
                for old_string, new_string in attempts:
                    if file_descriptor is None:
                        result = await sb.fs.edit_file(
                            path=normalized_path,
                            old_string=old_string,
                            new_string=new_string,
                            replace_all=replace_all,
                            encoding="utf-8",
                        )
                    else:
                        result = await cast(Any, sb.fs).edit_file(
                            path=normalized_path,
                            old_string=old_string,
                            new_string=new_string,
                            replace_all=replace_all,
                            encoding="utf-8",
                            file_descriptor=file_descriptor,
                        )
                    if result.get("success", False):
                        break
            finally:
                if file_descriptor is not None:
                    os.close(file_descriptor)
            if not result.get("success", False):
                error_detail = str(result.get("error", "") or "").strip()
                return (
                    "Error editing file: "
                    f"{error_detail or 'unknown filesystem edit error'}"
                )
            replacements = int(result.get("replacements", 0) or 0)
            mode_text = "all matches" if replace_all else "first match"
            return (
                f"Edited {normalized_path}. "
                f"Replaced {replacements} occurrence(s) using {mode_text} mode."
            )
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error editing file: {exc}")
            return f"Error editing file: {exc}"


@dataclass
class GrepTool(FunctionTool):
    name: str = "astrbot_grep_tool"
    description: str = "Search and read file contents using ripgrep."
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "The expression pattern to search for in file contents.",
                },
                "path": {
                    "type": "string",
                    "description": "File or directory to search in (rg PATH). If relative, will be in workspace root.",
                },
                "glob": {
                    "type": "string",
                    "description": "Optional glob filter such as `*.py`, `*.{ts,tsx}`.",
                },
                "-A": {
                    "type": "integer",
                    "description": "Number of trailing context lines to include after each match.",
                    "minimum": 0,
                },
                "-B": {
                    "type": "integer",
                    "description": "Number of leading context lines to include before each match.",
                    "minimum": 0,
                },
                "-C": {
                    "type": "integer",
                    "description": "Number of leading and trailing context lines to include around each match.",
                    "minimum": 0,
                },
                "result_limit": {
                    "type": "integer",
                    "description": "Maximum number of result groups returned by the tool. Defaults to 100.",
                    "minimum": 1,
                },
            },
            "required": ["pattern"],
        }
    )

    def _resolve_context_options(
        self,
        after_context: int | None,
        before_context: int | None,
        context: int | None,
    ) -> tuple[int | None, int | None]:
        if context is not None and context < 0:
            raise ValueError("`-C` must be greater than or equal to 0.")
        if after_context is not None and after_context < 0:
            raise ValueError("`-A` must be greater than or equal to 0.")
        if before_context is not None and before_context < 0:
            raise ValueError("`-B` must be greater than or equal to 0.")

        resolved_after = context if after_context is None else after_context
        resolved_before = context if before_context is None else before_context
        return resolved_after, resolved_before

    def _split_output_groups(self, output: str, *, has_context: bool) -> list[str]:
        if not output.strip():
            return []

        if not has_context:
            return [f"{line}\n" for line in output.splitlines() if line.strip()]

        groups: list[str] = []
        current: list[str] = []

        for line in output.splitlines(keepends=True):
            if line.strip() == "--":
                if current:
                    groups.append("".join(current))
                    current = []
                continue
            if not line.strip():
                continue
            current.append(line)

        if current:
            groups.append("".join(current))
        return groups

    def _apply_result_limit(
        self,
        output: str,
        *,
        result_limit: int,
        has_context: bool,
    ) -> str:
        if result_limit < 1:
            raise ValueError("`result_limit` must be greater than or equal to 1.")

        groups = self._split_output_groups(output, has_context=has_context)
        if len(groups) <= result_limit:
            return output if output.strip() else "No matches found."

        limited_output = "".join(groups[:result_limit]).rstrip()
        return f"{limited_output}\n\n[Truncated to first {result_limit} result groups.]"

    def _normalize_search_paths(
        self,
        path: str | None,
        *,
        restricted: bool,
        local_env: bool,
        umo: str,
        current_workspace_root: Path | None = None,
    ) -> list[str]:
        normalized = (
            [
                _resolve_tool_path(
                    path,
                    local_env=local_env,
                    umo=umo,
                    current_workspace_root=current_workspace_root,
                )
            ]
            if path
            else []
        )
        if not normalized:
            if restricted:
                return [
                    str(root)
                    for root in _read_allowed_roots(umo, current_workspace_root)
                    if root.exists()
                ]
            if local_env:
                return [str(current_workspace_root or _workspace_root(umo))]
            return ["."]

        if restricted:
            disallowed = [
                path
                for path in normalized
                if not _is_path_within_allowed_roots(
                    path,
                    umo=umo,
                    allowed_roots=_read_allowed_roots(umo, current_workspace_root),
                    current_workspace_root=current_workspace_root,
                )
            ]
            if disallowed:
                allowed = ", ".join(
                    _restricted_env_path_labels(
                        umo,
                        include_installed_skills=True,
                        include_plugin_skills=True,
                        current_workspace_root=current_workspace_root,
                    )
                )
                blocked = ", ".join(disallowed)
                raise PermissionError(
                    "Read access is restricted for this user. "
                    f"Allowed directories: {allowed}. Blocked paths: {blocked}."
                )
            for path in normalized:
                _reject_multi_link_file(path)

        return normalized

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        result_limit: int = 100,
        **kwargs,
    ) -> ToolExecResult:
        normalized_pattern = pattern.strip()
        if not normalized_pattern:
            return "Error: `pattern` must be a non-empty string."

        permission_error = check_local_file_permission(context)
        if permission_error:
            return permission_error
        local_env = is_local_runtime(context)
        restricted = _is_restricted_env(context)
        current_workspace_root = (
            await workspace_root_for_context(context) if local_env else None
        )
        try:
            search_paths = (
                self._normalize_search_paths(
                    path,
                    restricted=restricted,
                    local_env=local_env,
                    umo=context.context.event.unified_msg_origin,
                    current_workspace_root=current_workspace_root,
                )
                if local_env
                else ([path.strip()] if path and path.strip() else ["."])
            )
            after_context, before_context = self._resolve_context_options(
                kwargs.get("-A"),
                kwargs.get("-B"),
                kwargs.get("-C"),
            )
            has_context = (after_context or 0) > 0 or (before_context or 0) > 0
            sb = await get_booter(
                context.context.context,
                context.context.event.unified_msg_origin,
            )
            contents: list[str] = []
            for search_path in search_paths:
                sandboxed = (
                    restricted
                    and computer_util.get_process_sandbox_status()["status"]
                    == "detected"
                )
                if sandboxed:
                    path_object = Path(search_path)
                    matching_roots = [
                        root
                        for root in _read_allowed_roots(
                            context.context.event.unified_msg_origin,
                            current_workspace_root,
                        )
                        if path_object == root or path_object.is_relative_to(root)
                    ]
                    if not matching_roots:
                        raise PermissionError(
                            "Access denied: search path is outside restricted roots. "
                            f"Blocked path: {search_path}."
                        )
                    sandbox_root = str(
                        max(matching_roots, key=lambda root: len(root.parts))
                    )
                    result = await cast(Any, sb.fs).search_files(
                        pattern=normalized_pattern,
                        path=search_path,
                        glob=glob,
                        after_context=after_context,
                        before_context=before_context,
                        sandboxed=True,
                        sandbox_root=sandbox_root,
                    )
                else:
                    result = await sb.fs.search_files(
                        pattern=normalized_pattern,
                        path=search_path,
                        glob=glob,
                        after_context=after_context,
                        before_context=before_context,
                    )
                if not result.get("success", False):
                    error_detail = str(result.get("error", "") or "").strip()
                    logger.error("GrepTool search failed: %s", error_detail)
                    return (
                        "Error searching files: "
                        f"{error_detail or 'unknown filesystem search error'}"
                    )
                content = str(result.get("content", "") or "")
                if content:
                    contents.append(content)

            return self._apply_result_limit(
                "".join(contents),
                result_limit=result_limit,
                has_context=has_context,
            )
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            logger.error(f"Error searching files: {exc}")
            return f"Error searching files: {exc}"


@dataclass
class FileUploadTool(FunctionTool):
    name: str = "astrbot_upload_file"
    description: str = (
        "Transfer a file FROM the host machine INTO the sandbox so that sandbox "
        "code can access it. Use this when the user sends/attaches a file and you "
        "need to process it inside the sandbox. The local_path must point to an "
        "existing file on the host filesystem."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "local_path": {
                    "type": "string",
                    "description": "Absolute path to the file on the host filesystem that will be copied into the sandbox.",
                },
                # "remote_path": {
                #     "type": "string",
                #     "description": "The filename to use in the sandbox. If not provided, file will be saved to the working directory with the same name as the local file.",
                # },
            },
            "required": ["local_path"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        local_path: str,
    ) -> str | None:
        if permission_error := check_admin_permission(context, "File upload/download"):
            return permission_error
        sb = await get_booter(
            context.context.context,
            context.context.event.unified_msg_origin,
        )
        try:
            # Check if file exists
            if not os.path.exists(local_path):
                return f"Error: File does not exist: {local_path}"

            if not os.path.isfile(local_path):
                return f"Error: Path is not a file: {local_path}"

            # Use basename if sandbox_filename is not provided
            remote_path = os.path.basename(local_path)

            # Upload file to sandbox
            result = await sb.upload_file(local_path, remote_path)
            logger.debug(f"Upload result: {result}")
            success = result.get("success", False)

            if not success:
                return f"Error uploading file: {result.get('message', 'Unknown error')}"

            file_path = result.get("file_path", "")
            logger.info(f"File {local_path} uploaded to sandbox at {file_path}")

            return f"File uploaded successfully to {file_path}"
        except Exception as e:
            logger.error(f"Error uploading file {local_path}: {e}")
            return f"Error uploading file: {str(e)}"


@dataclass
class FileDownloadTool(FunctionTool):
    name: str = "astrbot_download_file"
    description: str = (
        "Transfer a file FROM the sandbox OUT to the host and optionally send it "
        "to the user. Use this ONLY when the user asks to retrieve/export a file "
        "that was created or modified inside the sandbox."
    )
    parameters: dict = field(
        default_factory=lambda: {
            "type": "object",
            "properties": {
                "remote_path": {
                    "type": "string",
                    "description": "Path of the file inside the sandbox to copy out to the host.",
                },
                "also_send_to_user": {
                    "type": "boolean",
                    "description": "Whether to also send the downloaded file to the user via message. Defaults to true.",
                },
            },
            "required": ["remote_path"],
        }
    )

    async def call(
        self,
        context: ContextWrapper[AstrAgentContext],
        remote_path: str,
        also_send_to_user: bool = True,
    ) -> ToolExecResult:
        if permission_error := check_admin_permission(context, "File upload/download"):
            return permission_error
        sb = await get_booter(
            context.context.context,
            context.context.event.unified_msg_origin,
        )
        try:
            name = _remote_basename(remote_path) or os.path.basename(remote_path)

            local_path = os.path.join(
                get_astrbot_temp_path(), f"sandbox_{uuid.uuid4().hex[:4]}_{name}"
            )

            # Download file from sandbox
            await sb.download_file(remote_path, local_path)
            logger.info(f"File {remote_path} downloaded from sandbox to {local_path}")

            if also_send_to_user:
                try:
                    name = _remote_basename(remote_path) or os.path.basename(local_path)
                    if Path(local_path).suffix.lower() in _IMAGE_FILE_SUFFIXES:
                        message_component = Image.fromFileSystem(local_path)
                        sent_as = "image"
                    else:
                        message_component = File(name=name, file=local_path)
                        sent_as = "file"
                    message = MessageChain(chain=[message_component])
                    if not prepare_tool_output(context.context, message):
                        return (
                            f"File downloaded successfully to {local_path} and prepared "
                            f"as {sent_as} for caller delivery. It has not been sent."
                        )
                    await context.context.event.send(message)
                except Exception as e:
                    logger.error(f"Error sending file message: {e}")
                    return (
                        f"File downloaded successfully to {local_path} "
                        f"but sending to user failed: {e}"
                    )

                # remove
                # try:
                #     os.remove(local_path)
                # except Exception as e:
                #     logger.error(f"Error removing temp file {local_path}: {e}")

                return (
                    f"File downloaded successfully to {local_path} "
                    f"and sent to user as {sent_as}."
                )

            return f"File downloaded successfully to {local_path}"
        except Exception as e:
            logger.error(f"Error downloading file {remote_path}: {e}")
            return f"Error downloading file: {str(e)}"
