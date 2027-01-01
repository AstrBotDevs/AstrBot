from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import time
import uuid
import weakref
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.skills.skill_manager import (
    SANDBOX_PLUGIN_SKILLS_DIR,
    SANDBOX_SKILLS_ROOT,
    SkillManager,
    sandbox_skill_directory,
)
from astrbot.core.utils.astrbot_path import (
    get_astrbot_path,
    get_astrbot_skills_path,
    get_astrbot_temp_path,
)
from astrbot.core.utils.runtime_env import resolve_windows_shell

from .base import ComputerBooter
from .providers.local import LocalBooter

if TYPE_CHECKING:
    from astrbot.core.star.context import Context

session_booter: dict[str, ComputerBooter] = {}
_session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
local_booter: ComputerBooter | None = None
_MANAGED_SKILLS_FILE = ".astrbot_managed_skills.json"


@dataclass(slots=True)
class _CUAIdleState:
    expires_at: float
    task: asyncio.Task


cua_idle_state: dict[str, _CUAIdleState] = {}


def get_cached_booter(session_id: str, provider: str) -> ComputerBooter | None:
    """Look up a session without starting it or extending its lifetime.

    Args:
        session_id: Unified message origin used to acquire the sandbox.
        provider: Configured sandbox provider.

    Returns:
        The cached computer, or None if the session is absent or belongs
        to a different provider.
    """
    booter = session_booter.get(session_id)
    name = getattr(booter, "provider_name", None)
    if isinstance(name, str) and name != provider:
        return None
    return booter


def get_cached_capabilities(session_id: str, provider: str) -> tuple[str, ...] | None:
    """Read sandbox capabilities without starting or refreshing a session.

    Args:
        session_id: Unified message origin used to acquire the sandbox.
        provider: Configured sandbox provider.

    Returns:
        Capabilities of a matching sandbox, or None if unknown or switched.
    """
    return getattr(get_cached_booter(session_id, provider), "capabilities", None)


def _get_cua_idle_timeout(config: dict) -> float:
    sandbox_cfg = config.get("provider_settings", {}).get("sandbox", {})
    value = sandbox_cfg.get("cua_idle_timeout", 0)
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(timeout, 0.0)


def _clear_cua_idle_state(session_id: str) -> None:
    state = cua_idle_state.pop(session_id, None)
    if state is not None and not state.task.done():
        state.task.cancel()


def _schedule_cua_idle_cleanup(session_id: str, timeout: float) -> None:
    _clear_cua_idle_state(session_id)
    if timeout <= 0:
        return
    expires_at = time.monotonic() + timeout

    async def _expire_when_idle() -> None:
        try:
            remaining = expires_at - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)

            lock = _session_locks.setdefault(session_id, asyncio.Lock())
            async with lock:
                state = cua_idle_state.get(session_id)
                if state is None or state.expires_at != expires_at:
                    return

                booter = get_cached_booter(session_id, "cua")
                if booter is not None:
                    try:
                        await booter.shutdown()
                        session_booter.pop(session_id, None)
                    except Exception as shutdown_err:
                        logger.warning(
                            "[Computer] Failed to shutdown idle CUA sandbox for session %s: %s",
                            session_id,
                            shutdown_err,
                        )
        except asyncio.CancelledError:
            raise
        finally:
            state = cua_idle_state.get(session_id)
            if state is not None and state.expires_at == expires_at:
                cua_idle_state.pop(session_id, None)

    task = asyncio.create_task(_expire_when_idle())
    cua_idle_state[session_id] = _CUAIdleState(expires_at=expires_at, task=task)


def _collect_sync_skill_dirs() -> list[tuple[PurePosixPath, Path]]:
    """Collect local and plugin-provided skills that should be synced."""
    from astrbot.core.star.star import PluginRuntimeKind, star_registry

    skills_root = Path(get_astrbot_skills_path())
    try:
        skill_manager = SkillManager(skills_root=str(skills_root))
    except OSError as exc:
        logger.warning("[Computer] Failed to initialize skill manager: %s", exc)
        return []

    active_plugins = {
        plugin.root_dir_name: plugin
        for plugin in star_registry
        if plugin.activated and plugin.root_dir_name
    }
    sync_dirs: list[tuple[PurePosixPath, Path]] = []
    for skill in skill_manager.list_skills(
        active_only=False,
        runtime="local",
        show_sandbox_path=False,
        include_same_names=True,
    ):
        if skill.source_type == "sandbox_only":
            continue
        skill_md = Path(skill.path)
        if not skill_md.is_file():
            continue
        if skill.source_type == "plugin":
            plugin = active_plugins.get(skill.plugin_name)
            if not plugin:
                continue
            # Never follow a linked SDK asset into another host directory
            # when copying the complete Skill tree to a sandbox.
            if plugin.runtime_kind == PluginRuntimeKind.SDK and (
                not skill.active
                or any(
                    p.is_symlink() or p.is_junction()
                    for p in skill_md.parent.rglob("*")
                )
            ):
                continue
        destination = sandbox_skill_directory(skill.name, skill.resource_ref.source_id)
        sync_dirs.append((destination, skill_md.parent))
    return sync_dirs


def _normalize_shell_exec_result(result: object) -> dict:
    if isinstance(result, dict):
        return result
    return {"exit_code": 0, "stdout": "", "stderr": ""}


def _discover_bay_credentials(endpoint: str) -> str:
    """Try to auto-discover Bay API key from credentials.json.

    Search order:
    1. BAY_DATA_DIR env var
    2. Mono-repo relative path: ../pkgs/bay/ (dev layout)
    3. Current working directory

    Returns:
        API key string, or empty string if not found.
    """
    candidates: list[Path] = []

    # 1. BAY_DATA_DIR env var
    bay_data_dir = os.environ.get("BAY_DATA_DIR")
    if bay_data_dir:
        candidates.append(Path(bay_data_dir) / "credentials.json")

    # 2. Mono-repo layout: AstrBot/../pkgs/bay/credentials.json
    astrbot_root = Path(get_astrbot_path())
    candidates.append(astrbot_root.parent / "pkgs" / "bay" / "credentials.json")

    # 3. Current working directory
    candidates.append(Path.cwd() / "credentials.json")

    for cred_path in candidates:
        if not cred_path.is_file():
            continue
        try:
            data = json.loads(cred_path.read_text())
            api_key = data.get("api_key", "")
            if api_key:
                # Optionally verify endpoint matches
                cred_endpoint = data.get("endpoint", "")
                if (
                    cred_endpoint
                    and endpoint
                    and cred_endpoint.rstrip("/") != endpoint.rstrip("/")
                ):
                    logger.warning(
                        "[Computer] credentials.json endpoint mismatch: "
                        "file=%s, configured=%s — using key anyway",
                        cred_endpoint,
                        endpoint,
                    )
                masked_key = f"{api_key[:4]}..." if len(api_key) >= 6 else "redacted"
                logger.info(
                    "[Computer] Auto-discovered Bay API key from %s (prefix=%s)",
                    cred_path,
                    masked_key,
                )
                return api_key
        except (json.JSONDecodeError, OSError) as exc:
            logger.debug("[Computer] Failed to read %s: %s", cred_path, exc)

    logger.debug("[Computer] No Bay credentials.json found in search paths")
    return ""


def _build_python_exec_command(script: str) -> str:
    return (
        "if command -v python3 >/dev/null 2>&1; then PYBIN=python3; "
        "elif command -v python >/dev/null 2>&1; then PYBIN=python; "
        "else echo 'python not found in sandbox' >&2; exit 127; fi; "
        "$PYBIN - <<'PY'\n"
        f"{script}\n"
        "PY"
    )


def _build_apply_sync_command() -> str:
    """Build shell command for sync stage only.

    This stage mutates sandbox files (managed skill replacement) but does not scan
    metadata. Keeping it separate allows callers to preserve old behavior while
    reusing the apply step independently.
    """
    script = f"""
import json
import shutil
import zipfile
from pathlib import Path

root = Path({SANDBOX_SKILLS_ROOT!r})
zip_path = root / "skills.zip"
tmp_extract = Path(f"{{root}}_tmp_extract")
managed_file = root / {_MANAGED_SKILLS_FILE!r}


def remove_tree(path: Path) -> None:
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def load_managed_skills() -> list[str]:
    if not managed_file.exists():
        return []
    try:
        payload = json.loads(managed_file.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    items = payload.get("managed_skills", [])
    if not isinstance(items, list):
        return []
    result: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
    return result


root.mkdir(parents=True, exist_ok=True)
for managed_name in load_managed_skills():
    remove_tree(root / managed_name)

current_managed: list[str] = []
if zip_path.exists():
    remove_tree(tmp_extract)
    tmp_extract.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(tmp_extract)
    for entry in sorted(tmp_extract.iterdir()):
        if not entry.is_dir():
            continue
        target = root / entry.name
        remove_tree(target)
        shutil.copytree(entry, target)
        current_managed.append(entry.name)

remove_tree(tmp_extract)
remove_tree(zip_path)
managed_file.write_text(
    json.dumps({{"managed_skills": current_managed}}, ensure_ascii=False, indent=2),
    encoding="utf-8",
)
print(json.dumps({{"managed_skills": current_managed}}, ensure_ascii=False))
""".strip()
    return _build_python_exec_command(script)


def _build_scan_command() -> str:
    """Build shell command for scan stage only.

    This stage is read-oriented: it scans SKILL.md metadata and returns the
    historical payload shape consumed by cache update logic.

    The scan resolves the absolute path of the skills root at runtime so
    that the LLM can reliably ``cat`` skill files regardless of cwd.
    Only the ``description`` field is extracted from frontmatter.
    """
    script = f"""
import json
from pathlib import Path

root = Path({SANDBOX_SKILLS_ROOT!r})
managed_file = root / {_MANAGED_SKILLS_FILE!r}

# Resolve absolute path at runtime so prompts always have a reliable path
root_abs = root.resolve()


# NOTE: This parser mirrors skill_manager._parse_frontmatter_description.
# Keep the two implementations in sync when changing parsing logic.
def parse_description(text: str) -> str:
    if not text.startswith("---"):
        return ""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    end_idx = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            end_idx = i
            break
    if end_idx is None:
        return ""

    frontmatter = "\\n".join(lines[1:end_idx])
    try:
        import yaml
    except ImportError:
        return ""

    try:
        payload = yaml.safe_load(frontmatter) or dict()
    except yaml.YAMLError:
        return ""
    if not isinstance(payload, dict):
        return ""

    description = payload.get("description", "")
    if not isinstance(description, str):
        return ""
    return description.strip()


def load_managed_skills() -> list[str]:
    if not managed_file.exists():
        return []
    try:
        payload = json.loads(managed_file.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, dict):
        return []
    items = payload.get("managed_skills", [])
    if not isinstance(items, list):
        return []
    result: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
    return result


def collect_skills() -> list[dict[str, str]]:
    skills: list[dict[str, str]] = []
    if not root.exists():
        return skills
    paths = [(path, None) for path in sorted(root.glob("*/SKILL.md"))]
    plugin_root = root / {SANDBOX_PLUGIN_SKILLS_DIR!r}
    paths.extend(
        (path, path.parent.parent.name)
        for path in sorted(plugin_root.glob("*/*/SKILL.md"))
    )
    for skill_md, plugin_dir in paths:
        if not skill_md.is_file():
            continue
        description = ""
        # Core gets plugin descriptions from the host inventory. Only
        # standalone sandbox skills need YAML parsing in this process.
        if plugin_dir is None:
            try:
                text = skill_md.read_text(encoding="utf-8")
                description = parse_description(text)
            except Exception:
                description = ""
        entry = {{
            "name": skill_md.parent.name,
            "description": description,
            "path": (root_abs / skill_md.relative_to(root)).as_posix(),
        }}
        if plugin_dir is not None:
            entry["plugin_dir"] = plugin_dir
        skills.append(entry)
    return skills


print(
    json.dumps(
        {{
            "managed_skills": load_managed_skills(),
            "skills": collect_skills(),
        }},
        ensure_ascii=False,
    )
)
""".strip()
    return _build_python_exec_command(script)


def _shell_exec_succeeded(result: dict) -> bool:
    if "success" in result:
        return bool(result.get("success"))
    exit_code = result.get("exit_code")
    return exit_code in (0, None)


def _format_exec_error_detail(result: dict) -> str:
    """Format shell execution details for better observability.

    Keep the message compact while still surfacing exit code and stderr/stdout.
    """
    exit_code = result.get("exit_code")
    stderr = str(result.get("stderr", "") or "").strip()
    stdout = str(result.get("stdout", "") or "").strip()
    stderr_text = stderr[:500]
    stdout_text = stdout[:300]
    return f"exit_code={exit_code}, stderr={stderr_text!r}, stdout_tail={stdout_text!r}"


def _decode_sync_payload(stdout: str) -> dict | None:
    text = stdout.strip()
    if not text:
        return None
    candidates = [text]
    candidates.extend([line.strip() for line in text.splitlines() if line.strip()])
    for candidate in reversed(candidates):
        try:
            payload = json.loads(candidate)
        except Exception:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def _update_sandbox_skills_cache(payload: dict | None) -> None:
    if not isinstance(payload, dict):
        return
    skills = payload.get("skills", [])
    if not isinstance(skills, list):
        return
    SkillManager().set_sandbox_skills_cache(skills)


async def _apply_skills_to_sandbox(booter: ComputerBooter) -> None:
    """Apply local skill bundle to sandbox filesystem only.

    This function is intentionally limited to file mutation. Metadata scanning is
    executed in a separate phase to keep failure domains clear.
    """
    logger.info("[Computer] Skill sync phase=apply start")
    apply_result = _normalize_shell_exec_result(
        await booter.shell.exec(_build_apply_sync_command())
    )
    if not _shell_exec_succeeded(apply_result):
        detail = _format_exec_error_detail(apply_result)
        logger.error("[Computer] Skill sync phase=apply failed: %s", detail)
        raise RuntimeError(f"Failed to apply sandbox skill sync strategy: {detail}")
    logger.info("[Computer] Skill sync phase=apply done")


async def _scan_sandbox_skills(booter: ComputerBooter) -> dict | None:
    """Scan sandbox skills and return normalized payload for cache update."""
    logger.info("[Computer] Skill sync phase=scan start")
    scan_result = _normalize_shell_exec_result(
        await booter.shell.exec(_build_scan_command())
    )
    if not _shell_exec_succeeded(scan_result):
        detail = _format_exec_error_detail(scan_result)
        logger.error("[Computer] Skill sync phase=scan failed: %s", detail)
        raise RuntimeError(f"Failed to scan sandbox skills after sync: {detail}")

    payload = _decode_sync_payload(str(scan_result.get("stdout", "") or ""))
    if payload is None:
        logger.warning("[Computer] Skill sync phase=scan returned empty payload")
    else:
        logger.info("[Computer] Skill sync phase=scan done")
    return payload


async def _sync_skills_to_sandbox(booter: ComputerBooter) -> None:
    """Sync local skills to sandbox and refresh cache.

    Backward-compatible orchestrator: keep historical behavior while internally
    splitting into `apply` and `scan` phases.
    """
    sync_skill_dirs = _collect_sync_skill_dirs()

    temp_dir = Path(get_astrbot_temp_path())
    temp_dir.mkdir(parents=True, exist_ok=True)
    # Plugin starts and sandbox boots can upload independent snapshots concurrently.
    bundle_root = temp_dir / f"skills_bundle_{uuid.uuid4().hex}"
    zip_path = bundle_root.with_suffix(".zip")

    try:
        if sync_skill_dirs:
            if zip_path.exists():
                zip_path.unlink()
            if bundle_root.exists():
                shutil.rmtree(bundle_root)
            bundle_root.mkdir(parents=True)
            for destination, skill_dir in sync_skill_dirs:
                target = bundle_root / destination
                shutil.copytree(skill_dir, target)
                # Legacy plugin directories can contain a lowercase skill.md.
                filenames = {entry.name for entry in target.iterdir()}
                if "SKILL.md" not in filenames and "skill.md" in filenames:
                    (target / "skill.md").rename(target / "SKILL.md")
            shutil.make_archive(str(bundle_root), "zip", str(bundle_root))
            # Force forward slashes for sandbox compatibility.
            remote_zip = (Path(SANDBOX_SKILLS_ROOT) / "skills.zip").as_posix()
            logger.info("Uploading skills bundle to sandbox...")
            await booter.shell.exec(f"mkdir -p {SANDBOX_SKILLS_ROOT}")
            upload_result = await booter.upload_file(str(zip_path), str(remote_zip))
            if not upload_result.get("success", False):
                raise RuntimeError("Failed to upload skills bundle to sandbox.")
        else:
            logger.info(
                "No local skills found. Keeping sandbox built-ins and refreshing metadata."
            )
            await booter.shell.exec(f"rm -f {SANDBOX_SKILLS_ROOT}/skills.zip")

        # Keep backward-compatible behavior while splitting lifecycle into two
        # observable phases: apply (filesystem mutation) + scan (metadata read).
        await _apply_skills_to_sandbox(booter)
        payload = await _scan_sandbox_skills(booter)
        _update_sandbox_skills_cache(payload)
        managed = payload.get("managed_skills", []) if isinstance(payload, dict) else []
        logger.info(
            "[Computer] Sandbox skill sync complete: managed=%d",
            len(managed),
        )
    finally:
        if bundle_root.exists():
            try:
                shutil.rmtree(bundle_root)
            except Exception:
                logger.warning(f"Failed to remove temp skills bundle: {bundle_root}")
        if zip_path.exists():
            try:
                zip_path.unlink()
            except Exception:
                logger.warning(f"Failed to remove temp skills zip: {zip_path}")


def create_session_booter(
    sandbox_cfg: dict,
    session_id: str,
) -> ComputerBooter:
    """Instantiate the configured sandbox booter without starting it."""
    booter_type = sandbox_cfg.get("booter", "shipyard_neo")
    if booter_type == "shipyard":
        from .providers.shipyard import ShipyardBooter

        return ShipyardBooter(
            endpoint_url=sandbox_cfg.get("shipyard_endpoint", ""),
            access_token=sandbox_cfg.get("shipyard_access_token", ""),
            ttl=sandbox_cfg.get("shipyard_ttl", 3600),
            session_num=sandbox_cfg.get("shipyard_max_sessions", 10),
        )
    if booter_type == "shipyard_neo":
        from .providers.shipyard_neo import ShipyardNeoBooter

        ep = sandbox_cfg.get("shipyard_neo_endpoint", "")
        token = sandbox_cfg.get(
            "shipyard_neo_access_token", ""
        ) or _discover_bay_credentials(ep)
        ttl = sandbox_cfg.get("shipyard_neo_ttl", 3600)
        profile = sandbox_cfg.get("shipyard_neo_profile", "python-default")
        logger.info(
            f"[Computer] Shipyard Neo config: endpoint={ep}, profile={profile}, ttl={ttl}"
        )
        return ShipyardNeoBooter(
            endpoint_url=ep,
            access_token=token,
            profile=profile,
            ttl=ttl,
            workspace_key=session_id,
        )
    if booter_type == "cua":
        from .providers.cua import CuaBooter, build_cua_booter_kwargs

        cua_kwargs = build_cua_booter_kwargs(sandbox_cfg)
        logger.info(
            f"[Computer] CUA config: image={cua_kwargs['image']}, "
            f"os_type={cua_kwargs['os_type']}, ttl={cua_kwargs['ttl']}"
        )
        return CuaBooter(**cua_kwargs)
    if booter_type == "boxlite":
        from .providers.boxlite import BoxliteBooter

        return BoxliteBooter()
    raise ValueError(f"Unknown booter type: {booter_type}")


async def get_booter(
    context: Context,
    session_id: str,
) -> ComputerBooter:
    config = context.get_config(umo=session_id)

    runtime = config.get("provider_settings", {}).get("computer_use_runtime", "none")
    if runtime == "local":
        return get_local_booter()
    elif runtime == "none":
        raise RuntimeError("Sandbox runtime is disabled by configuration.")

    sandbox_cfg = config.get("provider_settings", {}).get("sandbox", {})
    booter_type = sandbox_cfg.get("booter", "shipyard_neo")
    cua_idle_timeout = _get_cua_idle_timeout(config) if booter_type == "cua" else 0.0

    lock = _session_locks.setdefault(session_id, asyncio.Lock())
    async with lock:
        if session_id in session_booter:
            booter = session_booter[session_id]
            same_provider = get_cached_booter(session_id, booter_type) is not None
            auth_expired = False
            try:
                is_available = same_provider and await booter.available()
            except Exception as avail_err:
                if getattr(avail_err, "status_code", None) not in {401, 403}:
                    raise
                auth_expired = True
                is_available = False
            if not is_available:
                # Only reclaim a stale Neo sandbox on the same provider.
                # Switching providers or rotating credentials must preserve it.
                try:
                    if (
                        same_provider
                        and booter_type == "shipyard_neo"
                        and not auth_expired
                    ):
                        await booter.shutdown(delete_sandbox=True)
                    else:
                        await booter.shutdown()
                except Exception as shutdown_err:
                    logger.warning(
                        "[Computer] Error shutting down stale booter for session %s: %s",
                        session_id,
                        shutdown_err,
                    )
                _clear_cua_idle_state(session_id)
                session_booter.pop(session_id, None)
        if session_id not in session_booter:
            uuid_str = uuid.uuid5(uuid.NAMESPACE_DNS, session_id).hex
            logger.info(
                f"[Computer] Initializing booter: type={booter_type}, session={session_id}"
            )
            client = create_session_booter(sandbox_cfg, session_id)

            try:
                await client.boot(uuid_str)
                logger.info(
                    f"[Computer] Sandbox booted successfully: type={booter_type}, session={session_id}"
                )
                await _sync_skills_to_sandbox(client)
            except BaseException as e:
                logger.error(f"Error booting sandbox for session {session_id}: {e}")
                try:
                    if booter_type == "shipyard_neo":
                        await client.shutdown(delete_sandbox=True)
                    else:
                        await client.shutdown()
                except Exception as shutdown_error:
                    logger.warning(
                        "Failed to shutdown sandbox after boot error for session %s: %s",
                        session_id,
                        shutdown_error,
                    )
                _clear_cua_idle_state(session_id)
                raise e

            session_booter[session_id] = client
        if booter_type == "cua":
            _schedule_cua_idle_cleanup(session_id, cua_idle_timeout)
        return session_booter[session_id]


async def reset_session_sandbox(
    context: Context,
    session_id: str,
) -> tuple[bool, str | None]:
    """Reset only the configured provider's sandbox and persisted workspace.

    Returns ``(had_active_or_workspace, deleted_workspace_id)``.
    """
    sandbox_cfg = (
        context.get_config(umo=session_id)
        .get("provider_settings", {})
        .get("sandbox", {})
    )

    lock = _session_locks.setdefault(session_id, asyncio.Lock())
    async with lock:
        configured = create_session_booter(sandbox_cfg, session_id)
        workspace_id = await configured.reset_workspace(session_id)

        provider = sandbox_cfg.get("booter", "shipyard_neo")
        booter = get_cached_booter(session_id, provider)
        if booter is None or type(booter) is not type(configured):
            return workspace_id is not None, workspace_id

        _clear_cua_idle_state(session_id)
        if provider == "shipyard_neo" and workspace_id is None:
            await booter.shutdown(delete_sandbox=True)
        else:
            await booter.shutdown()
        session_booter.pop(session_id, None)
        return True, workspace_id


async def sync_skills_to_active_sandboxes() -> None:
    """Best-effort skills synchronization for all active sandbox sessions."""
    logger.info(
        "[Computer] Syncing skills to %d active sandbox(es)", len(session_booter)
    )
    # Serialize refreshes with boot and reset, including in-flight boots that
    # have selected a snapshot but have not yet published their session.
    for session_id in set(session_booter).union(_session_locks):
        try:
            async with _session_locks.setdefault(session_id, asyncio.Lock()):
                booter = session_booter.get(session_id)
                if booter and await booter.available():
                    await _sync_skills_to_sandbox(booter)
        except Exception as e:
            logger.warning(
                "Failed to sync skills to sandbox for session %s: %s",
                session_id,
                e,
            )


def get_local_booter() -> ComputerBooter:
    global local_booter
    if local_booter is None:
        local_booter = LocalBooter()
        if sys.platform == "win32":
            logger.info(
                "[Computer] Windows local runtime shell: %s",
                resolve_windows_shell(),
            )
    return local_booter


async def shutdown_local_booter() -> None:
    """Shut down managed local computer resources without creating a booter."""
    global local_booter
    if local_booter is None:
        return
    booter = local_booter
    local_booter = None
    try:
        await booter.shutdown()
    except Exception as exc:
        logger.warning("[Computer] Failed to shut down local booter: %s", exc)
