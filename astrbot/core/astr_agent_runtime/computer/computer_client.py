import asyncio
import json
import os
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from astrbot.api import logger
from astrbot.core.skills.skill_manager import (
    SANDBOX_PLUGIN_SKILLS_DIR,
    SANDBOX_SKILLS_ROOT,
)
from astrbot.core.star.context import Context
from astrbot.core.utils.astrbot_path import get_astrbot_path
from astrbot.core.utils.runtime_env import resolve_windows_shell

from .booters.base import ComputerBooter
from .booters.local import LocalBooter
from .sandbox_registry import (
    SandboxInstance,
    SandboxPresetSkill,
    sandbox_registry,
)

session_booter: dict[str, ComputerBooter] = {}
local_booter: ComputerBooter | None = None
_MANAGED_SKILLS_FILE = ".astrbot_managed_skills.json"


@dataclass(slots=True)
class _CUAIdleState:
    expires_at: float
    task: asyncio.Task


cua_idle_state: dict[str, _CUAIdleState] = {}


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

            state = cua_idle_state.get(session_id)
            if state is None or state.expires_at != expires_at:
                return

            booter = session_booter.get(session_id)
            if booter is not None:
                sandbox_registry.unregister_by_booter(booter)
                try:
                    await booter.shutdown()
                except Exception as shutdown_err:
                    logger.warning(
                        "[Computer] Failed to shutdown idle CUA sandbox for session %s: %s",
                        session_id,
                        shutdown_err,
                    )
                finally:
                    session_booter.pop(session_id, None)
        except asyncio.CancelledError:
            raise
        finally:
            state = cua_idle_state.get(session_id)
            if state is not None and state.expires_at == expires_at:
                cua_idle_state.pop(session_id, None)

    task = asyncio.create_task(_expire_when_idle())
    cua_idle_state[session_id] = _CUAIdleState(expires_at=expires_at, task=task)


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


def _extract_native_sandbox_presets(
    payload: dict | None,
) -> tuple[SandboxPresetSkill, ...]:
    """Extract only native sandbox preset skills from a read-only scan payload."""
    if not isinstance(payload, dict):
        return ()
    managed = {
        str(item).strip()
        for item in payload.get("managed_skills", [])
        if isinstance(item, str) and item.strip()
    }
    raw_skills = payload.get("skills", [])
    if not isinstance(raw_skills, list):
        return ()
    seen: dict[str, SandboxPresetSkill] = {}
    for item in raw_skills:
        if not isinstance(item, dict):
            continue
        if item.get("plugin_dir"):
            continue
        name = str(item.get("name", "") or "").strip()
        if not name or name in managed:
            continue
        path = str(item.get("path", "") or "").strip()
        if not path:
            continue
        description = str(item.get("description", "") or "")
        seen[name] = SandboxPresetSkill.from_scan_item(
            name=name,
            description=description,
            sandbox_path=path,
        )
    return tuple(seen[key] for key in sorted(seen))


async def _scan_sandbox_skills(booter: ComputerBooter) -> dict | None:
    """Scan native sandbox skills without modifying or uploading host skills."""
    logger.info("[Computer] Sandbox preset skill scan start")
    scan_result = _normalize_shell_exec_result(
        await booter.shell.exec(_build_scan_command())
    )
    if not _shell_exec_succeeded(scan_result):
        detail = _format_exec_error_detail(scan_result)
        logger.error("[Computer] Sandbox preset skill scan failed: %s", detail)
        raise RuntimeError(f"Failed to scan sandbox preset skills: {detail}")

    payload = _decode_sync_payload(str(scan_result.get("stdout", "") or ""))
    if payload is None:
        logger.warning("[Computer] Sandbox preset skill scan returned empty payload")
    else:
        logger.info("[Computer] Sandbox preset skill scan done")
    return payload


async def _scan_sandbox_preset_skills(
    booter: ComputerBooter,
) -> tuple[SandboxPresetSkill, ...]:
    """Discover native sandbox preset skills for one sandbox instance without uploads."""
    try:
        payload = await _scan_sandbox_skills(booter)
    except Exception as exc:
        logger.warning(
            "[Computer] Skipping sandbox preset skill discovery due to scan error: %s",
            exc,
        )
        return ()
    return _extract_native_sandbox_presets(payload)


async def _sync_skills_to_sandbox(
    booter: ComputerBooter,
) -> tuple[SandboxPresetSkill, ...]:
    """Discover native sandbox preset skills on boot without uploading host skills.

    Retains the internal hook name for boot-lifecycle callers and tests while
    strictly performing read-only preset discovery (zero host skill uploads).
    """
    return await _scan_sandbox_preset_skills(booter)


def register_session_sandbox(
    session_id: str,
    booter: ComputerBooter,
    *,
    booter_type: str = "",
    preset_skills: Sequence[SandboxPresetSkill] = (),
    sandbox_id: str | None = None,
    set_primary: bool = False,
) -> SandboxInstance:
    """Register an active sandbox booter for a session in the per-instance registry.

    Args:
        session_id: Owning session UMO.
        booter: Booted sandbox booter.
        booter_type: Backend name (e.g. ``shipyard_neo``).
        preset_skills: Native preset skills discovered inside this sandbox.
        sandbox_id: Optional explicit ID; defaults to a fresh opaque ``sbx-...`` ID.
        set_primary: Whether to also make this sandbox the session's default booter.

    Returns:
        The registered ``SandboxInstance``.
    """
    instance = sandbox_registry.register(
        session_id,
        booter,
        booter_type=booter_type,
        preset_skills=preset_skills,
        sandbox_id=sandbox_id,
        set_primary=set_primary,
    )
    if set_primary:
        session_booter[session_id] = booter
    return instance


async def destroy_sandbox_instance(
    sandbox_id: str,
    *,
    delete_sandbox: bool = False,
) -> bool:
    """Destroy one sandbox instance and immediately invalidate all of its Skill URIs.

    Args:
        sandbox_id: Active sandbox instance identifier.
        delete_sandbox: Passed to ``ShipyardNeoBooter.shutdown`` when supported.

    Returns:
        True if an active sandbox instance was unregistered and shut down.
    """
    instance = sandbox_registry.unregister(sandbox_id)
    if instance is None:
        return False

    if session_booter.get(instance.session_id) is instance.booter:
        session_booter.pop(instance.session_id, None)
        _clear_cua_idle_state(instance.session_id)

    try:
        if instance.booter_type == "shipyard_neo":
            await instance.booter.shutdown(delete_sandbox=delete_sandbox)
        else:
            await instance.booter.shutdown()
    except Exception as shutdown_err:
        logger.warning(
            "[Computer] Failed to shutdown sandbox %s: %s",
            sandbox_id,
            shutdown_err,
        )
    return True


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

    if session_id in session_booter:
        booter = session_booter[session_id]
        if not await booter.available():
            # Clean up old booter before rebuilding so sandbox resources
            # on Bay (containers, volumes, networks) are not leaked and stale
            # sandbox URIs are invalidated immediately.
            sandbox_registry.unregister_by_booter(booter)
            try:
                if booter_type == "shipyard_neo":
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
        if booter_type == "shipyard":
            from .booters.shipyard import ShipyardBooter

            ep = sandbox_cfg.get("shipyard_endpoint", "")
            token = sandbox_cfg.get("shipyard_access_token", "")
            ttl = sandbox_cfg.get("shipyard_ttl", 3600)
            max_sessions = sandbox_cfg.get("shipyard_max_sessions", 10)

            client = ShipyardBooter(
                endpoint_url=ep, access_token=token, ttl=ttl, session_num=max_sessions
            )
        elif booter_type == "shipyard_neo":
            from .booters.shipyard_neo import ShipyardNeoBooter

            ep = sandbox_cfg.get("shipyard_neo_endpoint", "")
            token = sandbox_cfg.get("shipyard_neo_access_token", "")
            ttl = sandbox_cfg.get("shipyard_neo_ttl", 3600)
            profile = sandbox_cfg.get("shipyard_neo_profile", "python-default")

            # Auto-discover token from Bay's credentials.json if not configured
            if not token:
                token = _discover_bay_credentials(ep)

            logger.info(
                f"[Computer] Shipyard Neo config: endpoint={ep}, profile={profile}, ttl={ttl}"
            )
            client = ShipyardNeoBooter(
                endpoint_url=ep,
                access_token=token,
                profile=profile,
                ttl=ttl,
            )
        elif booter_type == "cua":
            from .booters.cua import CuaBooter, build_cua_booter_kwargs

            cua_kwargs = build_cua_booter_kwargs(sandbox_cfg)
            logger.info(
                f"[Computer] CUA config: image={cua_kwargs['image']}, "
                f"os_type={cua_kwargs['os_type']}, ttl={cua_kwargs['ttl']}"
            )
            client = CuaBooter(**cua_kwargs)
        elif booter_type == "boxlite":
            from .booters.boxlite import BoxliteBooter

            client = BoxliteBooter()
        else:
            raise ValueError(f"Unknown booter type: {booter_type}")

        try:
            await client.boot(uuid_str)
            logger.info(
                f"[Computer] Sandbox booted successfully: type={booter_type}, session={session_id}"
            )
            preset_skills = (await _sync_skills_to_sandbox(client)) or ()
            instance = sandbox_registry.register(
                session_id,
                client,
                booter_type=booter_type,
                preset_skills=preset_skills,
                set_primary=True,
            )
            logger.info(
                f"[Computer] Registered sandbox instance {instance.sandbox_id} "
                f"with {len(preset_skills)} native preset skill(s) "
                "(no eager host skill upload)"
            )
        except Exception as e:
            logger.error(f"Error booting sandbox for session {session_id}: {e}")
            sandbox_registry.unregister_by_booter(client)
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


async def sync_skills_to_active_sandboxes() -> None:
    """Refresh read-only native preset catalogs for active sandboxes without uploading host skills."""
    active_instances = sandbox_registry.list_all_active()
    logger.info(
        "[Computer] Refreshing native preset catalogs for %d active sandbox(es)",
        len(active_instances),
    )
    for instance in active_instances:
        try:
            if not await instance.booter.available():
                sandbox_registry.unregister(instance.sandbox_id)
                continue
            presets = await _scan_sandbox_preset_skills(instance.booter)
            sandbox_registry.update_presets(instance.sandbox_id, presets)
        except Exception as e:
            logger.warning(
                "Failed to refresh sandbox preset catalog for %s: %s",
                instance.sandbox_id,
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
