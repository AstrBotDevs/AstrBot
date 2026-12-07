"""On-demand read and single-file upload handlers for ``astrbot://skill/...`` URIs."""

from __future__ import annotations

import os
import shlex
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.agent.tool import ToolExecResult
from astrbot.core.astr_agent_runtime.computer.computer_client import get_booter
from astrbot.core.astr_agent_runtime.computer.file_read_utils import (
    read_file_bytes_tool_result,
    read_file_tool_result,
    resolve_sandbox_skill_file_path,
)
from astrbot.core.astr_agent_runtime.computer.local_file_security import (
    open_file_in_allowed_roots,
)
from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
    SandboxInstance,
    sandbox_registry,
)
from astrbot.core.skills.skill_uri import (
    ParsedSkillURI,
    SkillCatalog,
    SkillCatalogEntry,
    build_managed_sandbox_skill_path,
    parse_skill_uri,
    remote_skill_resolvers,
    workspace_registry,
)
from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

if TYPE_CHECKING:
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.astr_agent_runtime.computer.booters.base import ComputerBooter
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext


async def _resolve_request_catalog(
    context: ContextWrapper[AstrAgentContext],
) -> SkillCatalog:
    """Return the request-scoped filtered catalog, enforcing empty catalogs strictly."""
    catalog = getattr(context.context, "skill_catalog", None)
    if catalog is not None:
        return catalog

    # Fallback only for callers that construct AstrAgentContext directly without
    # running apply_skills; uses the exact same runtime/session filtering rules.
    from astrbot.core.skills.skill_manager import SkillManager
    from astrbot.core.star import agent_capabilities as plugins

    umo = context.context.event.unified_msg_origin
    cfg = context.context.context.get_config(umo=umo).get("provider_settings", {})
    runtime = str(cfg.get("computer_use_runtime", "none"))
    manager = SkillManager()
    skills = manager.list_skills(
        active_only=True,
        runtime=runtime,
        include_same_names=True,
        session_id=umo,
    )
    if context.context.plugin_skills is not None:
        skills = [
            *[s for s in skills if s.source_type != "plugin"],
            *context.context.plugin_skills,
        ]
    skills = plugins.filter_skills(skills, cfg)
    workspace_root: Path | None = None
    if runtime == "local":
        from astrbot.core.astr_agent_runtime.tools.computer_tools.util import (
            workspace_root_for_context,
        )

        workspace_root = await workspace_root_for_context(context)
    return await manager.build_catalog_async(
        skills=skills,
        workspace_root=workspace_root,
        include_remote=True,
    )


def _resolve_local_backed_target(
    entry: SkillCatalogEntry,
    parsed: ParsedSkillURI,
) -> tuple[Path, Path]:
    """Verify lifecycle and build the candidate path inside a host-backed skill root."""
    if entry.source_type == "workspace":
        if not entry.source_id or workspace_registry.resolve(entry.source_id) is None:
            raise RuntimeError(
                f"Workspace skill source '{entry.source_id}' is no longer active."
            )
    if entry.local_root is None:
        raise FileNotFoundError(f"Skill root is unavailable for URI: {parsed.uri}")
    skill_root = entry.local_root.resolve(strict=True)
    target = skill_root.joinpath(*parsed.parts)
    if (
        parsed.relative_path == "SKILL.md"
        and not target.exists()
        and (skill_root / "skill.md").is_file()
    ):
        target = skill_root / "skill.md"
    return skill_root, target


async def _authorize_sandbox_instance(
    *,
    umo: str,
    sandbox_id: str,
    role_label: str,
) -> SandboxInstance:
    """Verify a sandbox instance is active, owned by ``umo``, and reachable."""
    instance = sandbox_registry.get_for_session(umo, sandbox_id)
    if instance is None:
        if sandbox_registry.is_destroyed(sandbox_id):
            raise RuntimeError(
                f"{role_label} sandbox '{sandbox_id}' has been destroyed and its URIs are no longer valid."
            )
        raise PermissionError(
            f"{role_label} sandbox '{sandbox_id}' is not registered or not authorized for this session."
        )
    if not await instance.booter.available():
        sandbox_registry.unregister(sandbox_id)
        raise RuntimeError(
            f"{role_label} sandbox '{sandbox_id}' is no longer available."
        )
    return instance


async def read_skill_uri_resource(
    context: ContextWrapper[AstrAgentContext],
    raw_uri: str,
    *,
    offset: int | None = None,
    limit: int | None = None,
) -> ToolExecResult:
    """Read a file identified by an ``astrbot://skill/...`` URI without any upload/copy.

    Args:
        context: Tool call context carrying session ownership and filtered catalog.
        raw_uri: Skill file URI to read.
        offset: Optional 0-based line offset.
        limit: Optional maximum number of lines to return.

    Returns:
        File contents, image payload, or a descriptive error string.
    """
    parsed = parse_skill_uri(raw_uri)
    catalog = await _resolve_request_catalog(context)
    entry, parsed = catalog.resolve_entry(parsed)
    umo = context.context.event.unified_msg_origin

    if entry.source_type in {"data", "plugin", "workspace"}:
        skill_root, target = _resolve_local_backed_target(entry, parsed)
        fd = open_file_in_allowed_roots(
            str(target),
            (skill_root,),
            access="read",
        )
        try:
            return await read_file_tool_result(
                None,
                local_mode=True,
                path=str(target),
                offset=offset,
                limit=limit,
                workspace_dir=None,
                local_file_descriptor=fd,
            )
        finally:
            os.close(fd)

    if entry.source_type == "sandbox":
        if not entry.source_id or not entry.sandbox_root:
            raise RuntimeError(
                f"Sandbox skill URI is not bound to a sandbox root: {parsed.uri}"
            )
        instance = await _authorize_sandbox_instance(
            umo=umo,
            sandbox_id=entry.source_id,
            role_label="Source",
        )
        verified_path = await resolve_sandbox_skill_file_path(
            instance.booter,
            skill_root=entry.sandbox_root,
            relative_path=parsed.relative_path,
        )
        return await read_file_tool_result(
            instance.booter,
            local_mode=False,
            path=verified_path,
            offset=offset,
            limit=limit,
        )

    if entry.source_type == "remote":
        if not entry.source_id:
            raise RuntimeError(f"Remote skill URI missing provider ID: {parsed.uri}")
        registered = remote_skill_resolvers.get(entry.source_id)
        resolver = entry.remote_resolver
        if registered is None or (resolver is not None and registered is not resolver):
            raise PermissionError(
                f"Remote skill provider '{entry.source_id}' is not registered."
            )
        raw_bytes = await registered.read_file(entry.name, parsed.relative_path)
        return await read_file_bytes_tool_result(
            raw_bytes,
            filename=parsed.parts[-1],
            offset=offset,
            limit=limit,
        )

    raise PermissionError(f"Unsupported skill source type: {entry.source_type!r}")


async def _read_verified_single_file_bytes(
    entry: SkillCatalogEntry,
    parsed: ParsedSkillURI,
) -> bytes:
    """Read a single authorized local/plugin/workspace/remote file into memory safely."""
    if entry.source_type in {"data", "plugin", "workspace"}:
        skill_root, target = _resolve_local_backed_target(entry, parsed)
        fd = open_file_in_allowed_roots(
            str(target),
            (skill_root,),
            access="read",
        )
        try:
            with os.fdopen(os.dup(fd), "rb") as file_obj:
                file_obj.seek(0)
                return file_obj.read()
        finally:
            os.close(fd)

    if entry.source_type == "remote":
        if not entry.source_id:
            raise RuntimeError(f"Remote skill URI missing provider ID: {parsed.uri}")
        registered = remote_skill_resolvers.get(entry.source_id)
        if registered is None or (
            entry.remote_resolver is not None
            and registered is not entry.remote_resolver
        ):
            raise PermissionError(
                f"Remote skill provider '{entry.source_id}' is not registered."
            )
        return await registered.read_file(entry.name, parsed.relative_path)

    raise PermissionError(
        f"Cannot read upload source bytes for source type {entry.source_type!r}."
    )


async def resolve_target_sandbox(
    context: ContextWrapper[AstrAgentContext],
    *,
    sandbox_id: str | None = None,
    booter_getter=None,
) -> tuple[ComputerBooter, str | None]:
    """Resolve and authorize a target sandbox booter and its registered ID.

    Args:
        context: Tool call context carrying session ownership.
        sandbox_id: Optional explicit sandbox ID; defaults to the session-bound sandbox.
        booter_getter: Optional async callable resolving the default session booter.

    Returns:
        Tuple of ``(booter, sandbox_id)``.
    """
    umo = context.context.event.unified_msg_origin
    if sandbox_id is not None:
        normalized_id = sandbox_id.strip()
        if not normalized_id:
            raise ValueError("`sandbox_id` must be a non-empty string when provided.")
        instance = await _authorize_sandbox_instance(
            umo=umo,
            sandbox_id=normalized_id,
            role_label="Target",
        )
        return instance.booter, instance.sandbox_id

    getter = booter_getter or get_booter
    booter = await getter(context.context.context, umo)
    instance = sandbox_registry.find_by_booter(
        booter
    ) or sandbox_registry.get_primary_for_session(umo)
    return booter, (instance.sandbox_id if instance is not None else None)


async def upload_skill_uri_resource(
    context: ContextWrapper[AstrAgentContext],
    raw_uri: str,
    *,
    sandbox_id: str | None = None,
    booter_getter=None,
) -> str:
    """Upload a single authorized Skill URI file into a managed sandbox directory.

    Args:
        context: Tool call context carrying session ownership and filtered catalog.
        raw_uri: Skill file URI (must point to a single file, not a directory).
        sandbox_id: Optional target sandbox instance ID.
        booter_getter: Optional async callable resolving the default session booter.

    Returns:
        User/agent-facing confirmation containing the runnable sandbox file path,
        or an error message string.
    """
    parsed = parse_skill_uri(raw_uri)
    catalog = await _resolve_request_catalog(context)
    entry, parsed = catalog.resolve_entry(parsed)
    umo = context.context.event.unified_msg_origin

    target_booter, target_sandbox_id = await resolve_target_sandbox(
        context, sandbox_id=sandbox_id, booter_getter=booter_getter
    )

    if entry.source_type == "sandbox":
        if not entry.source_id or not entry.sandbox_root:
            raise RuntimeError(
                f"Sandbox skill URI is not bound to a sandbox root: {parsed.uri}"
            )
        source_instance = await _authorize_sandbox_instance(
            umo=umo,
            sandbox_id=entry.source_id,
            role_label="Source",
        )
        if target_sandbox_id is None or source_instance.sandbox_id != target_sandbox_id:
            target_label = target_sandbox_id or "session-default"
            return (
                "Error: Direct cross-sandbox skill file copy is not supported in v1 "
                f"(source sandbox '{source_instance.sandbox_id}' differs from target "
                f"sandbox '{target_label}')."
            )
        verified_path = await resolve_sandbox_skill_file_path(
            source_instance.booter,
            skill_root=entry.sandbox_root,
            relative_path=parsed.relative_path,
        )
        return (
            f"Skill file is already present in target sandbox '{target_sandbox_id}' "
            f"at {verified_path}"
        )

    managed_remote_path = build_managed_sandbox_skill_path(entry, parsed)
    file_bytes = await _read_verified_single_file_bytes(entry, parsed)

    temp_root = Path(get_astrbot_temp_path())
    temp_root.mkdir(parents=True, exist_ok=True)
    staged_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="astrbot_skill_upload_",
            suffix=f"_{parsed.parts[-1]}",
            dir=temp_root,
            delete=False,
        ) as tmp_file:
            tmp_file.write(file_bytes)
            staged_path = Path(tmp_file.name)

        parent_posix = PurePosixPath(managed_remote_path).parent.as_posix()
        shell = getattr(target_booter, "shell", None)
        if parent_posix and parent_posix != "." and shell is not None:
            try:
                await shell.exec(f"mkdir -p {shlex.quote(parent_posix)}")
            except Exception as mkdir_exc:
                logger.debug(
                    "[Skills] Best-effort mkdir -p %s failed before upload: %s",
                    parent_posix,
                    mkdir_exc,
                )

        result = await target_booter.upload_file(str(staged_path), managed_remote_path)
        if not isinstance(result, dict) or not result.get("success", False):
            detail = (
                result.get("message") or result.get("error") or "Unknown error"
                if isinstance(result, dict)
                else "Invalid upload response"
            )
            return f"Error uploading skill file: {detail}"

        sandbox_file_path = str(result.get("file_path") or managed_remote_path)
        logger.info(
            "[Skills] Uploaded single skill file %s -> sandbox=%s path=%s",
            parsed.uri,
            target_sandbox_id or "default",
            sandbox_file_path,
        )
        return f"File uploaded successfully to {sandbox_file_path}"
    finally:
        if staged_path is not None and staged_path.exists():
            try:
                staged_path.unlink()
            except OSError:
                logger.warning("Failed to remove staged skill file: %s", staged_path)
