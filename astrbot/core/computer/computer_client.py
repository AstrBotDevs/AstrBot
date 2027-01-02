"""Acquire and recycle computers. Only publish sessions after initialization."""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from astrbot.core import logger

from .base import ComputerBooter, HostComputer, session_capabilities
from .providers.registry import (
    DEFAULT_SANDBOX,
    HOST_CAPABILITIES,
    create_host,
    sandbox_provider,
)


class ComputerConfig(Protocol):
    """Live profile lookup independent of an agent or plugin context."""

    def get_config(self, umo: str) -> dict: ...


def session_key(runtime: str, umo: str) -> str:
    """Preserve established sandbox volumes while separating other runtime owners."""
    if runtime == "astrbot" and not umo.startswith("runtime/"):
        return umo
    return f"runtime/{len(runtime)}/{runtime}/{umo}"


session_booter: dict[str, ComputerBooter] = {}
_session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
    weakref.WeakValueDictionary()
)
local_booter: HostComputer | None = None


@dataclass(slots=True)
class _IdleState:
    expires_at: float
    task: asyncio.Task


idle_state: dict[str, _IdleState] = {}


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
    if isinstance(name, str) and name != provider.lower():
        return None
    return booter


def get_cached_capabilities(session_id: str, provider: str) -> frozenset[str] | None:
    """Read sandbox capabilities without starting or refreshing a session.

    Args:
        session_id: Unified message origin used to acquire the sandbox.
        provider: Configured sandbox provider.

    Returns:
        Capabilities of a matching sandbox, or None if unknown or switched.
    """
    session = get_cached_booter(session_id, provider)
    return session_capabilities(session) if session is not None else None


def tool_capabilities(
    runtime: str, name: str | None, session_id: str | None
) -> frozenset[str]:
    """Resolve the advertised tool surface without booting or touching a session."""
    if runtime == "local":
        return (
            session_capabilities(local_booter)
            if local_booter is not None
            else HOST_CAPABILITIES
        )
    if runtime != "sandbox":
        return frozenset()
    name = (name or DEFAULT_SANDBOX).lower()
    active = get_cached_capabilities(session_id, name) if session_id else None
    return active if active is not None else sandbox_provider(name).defaults


def _idle_timeout(value: object) -> float:
    if not isinstance(value, (str, float, int)):
        return 0.0
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(timeout, 0.0)


def _clear_idle_state(session_id: str) -> None:
    state = idle_state.pop(session_id, None)
    if state is not None and not state.task.done():
        state.task.cancel()


def _schedule_idle_cleanup(
    session_id: str, timeout: float, session: ComputerBooter
) -> None:
    _clear_idle_state(session_id)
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
                state = idle_state.get(session_id)
                if state is None or state.expires_at != expires_at:
                    return

                if session_booter.get(session_id) is session:
                    try:
                        await session.shutdown()
                        session_booter.pop(session_id, None)
                    except Exception as shutdown_err:
                        logger.warning(
                            "[Computer] Failed to shutdown idle sandbox for session %s: %s",
                            session_id,
                            shutdown_err,
                        )
        except asyncio.CancelledError:
            raise
        finally:
            state = idle_state.get(session_id)
            if state is not None and state.expires_at == expires_at:
                idle_state.pop(session_id, None)

    task = asyncio.create_task(_expire_when_idle())
    idle_state[session_id] = _IdleState(expires_at=expires_at, task=task)


def create_session_booter(
    sandbox_cfg: dict,
    session_id: str,
) -> ComputerBooter:
    """Instantiate the configured sandbox booter without starting it."""
    name = sandbox_cfg.get("booter", DEFAULT_SANDBOX)
    instance = sandbox_provider(name).create(sandbox_cfg, session_id)
    if isinstance(instance, HostComputer):
        raise PermissionError("Cannot use a host computer as a sandbox.")
    return instance


async def get_booter(
    context: ComputerConfig,
    session_id: str,
    *,
    umo: str | None = None,
    validate: Callable[[], None] | None = None,
    instance_id: str | None = None,
    initialize: Callable[[ComputerBooter], Awaitable[None]] | None = None,
) -> ComputerBooter:
    """Acquire a session and initialize it before publishing it to concurrent callers.

    Args:
        context: Host configuration for this session.
        session_id: Session identity.
        umo: Configuration origin when distinct from the execution key.
        validate: Authorization check after queueing and before publishing.
        instance_id: Instance identity after an explicit release.
        initialize: Optional application provisioning under the session lock.

    Returns:
        A running computer for the configured runtime.
    """
    config = context.get_config(umo=umo or session_id)

    runtime = config.get("provider_settings", {}).get("computer_use_runtime", "none")
    if runtime == "local":
        return get_local_booter()
    if runtime != "sandbox":
        raise RuntimeError("Sandbox runtime is disabled by configuration.")

    sandbox_cfg = config.get("provider_settings", {}).get("sandbox", {})
    booter_type = sandbox_cfg.get("booter", DEFAULT_SANDBOX).lower()
    spec = sandbox_provider(booter_type)
    timeout = (
        _idle_timeout(sandbox_cfg.get(spec.idle_timeout_key, 0))
        if spec.idle_timeout_key
        else 0
    )

    lock = _session_locks.setdefault(session_id, asyncio.Lock())
    async with lock:
        if validate:
            validate()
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
                # Switching providers and expired credentials must preserve remote state.
                try:
                    if same_provider and not auth_expired:
                        await getattr(booter, "discard", booter.shutdown)()
                    else:
                        await booter.shutdown()
                except Exception as shutdown_err:
                    logger.warning(
                        "[Computer] Error shutting down stale booter for session %s: %s",
                        session_id,
                        shutdown_err,
                    )
                _clear_idle_state(session_id)
                session_booter.pop(session_id, None)
        if session_id not in session_booter:
            if validate:
                validate()
            uuid_str = instance_id or uuid.uuid5(uuid.NAMESPACE_DNS, session_id).hex
            logger.info(
                f"[Computer] Initializing booter: type={booter_type}, session={session_id}"
            )
            client = create_session_booter(sandbox_cfg, session_id)

            try:
                await client.boot(uuid_str)
                logger.info(
                    f"[Computer] Sandbox booted successfully: type={booter_type}, session={session_id}"
                )
                if validate:
                    validate()
                if initialize is not None:
                    await initialize(client)
                if validate:
                    validate()
            except BaseException as e:
                logger.error(f"Error booting sandbox for session {session_id}: {e}")
                try:
                    await getattr(client, "discard", client.shutdown)()
                except Exception as shutdown_error:
                    logger.warning(
                        "Failed to shutdown sandbox after boot error for session %s: %s",
                        session_id,
                        shutdown_error,
                    )
                _clear_idle_state(session_id)
                raise

            session_booter[session_id] = client
        if validate:
            validate()
        session = session_booter[session_id]
        _schedule_idle_cleanup(session_id, timeout, session)
        return session


async def reset_session_sandbox(
    context: ComputerConfig,
    session_id: str,
    *,
    umo: str | None = None,
) -> tuple[bool, str | None]:
    """Reset only the configured provider's sandbox and persisted workspace.

    Returns ``(had_active_or_workspace, deleted_workspace_id)``.
    """
    sandbox_cfg = (
        context.get_config(umo=umo or session_id)
        .get("provider_settings", {})
        .get("sandbox", {})
    )

    lock = _session_locks.setdefault(session_id, asyncio.Lock())
    async with lock:
        configured = create_session_booter(sandbox_cfg, session_id)
        workspace_id = await configured.reset_workspace(session_id)

        provider = sandbox_cfg.get("booter", DEFAULT_SANDBOX).lower()
        booter = get_cached_booter(session_id, provider)
        if booter is None:
            return workspace_id is not None, workspace_id

        _clear_idle_state(session_id)
        if workspace_id is None:
            await getattr(booter, "discard", booter.shutdown)()
        else:
            await booter.shutdown()
        session_booter.pop(session_id, None)
        return True, workspace_id


async def visit_active_sessions(
    operation: Callable[[ComputerBooter], Awaitable[None]],
) -> None:
    """Run a best-effort operation serialized with session startup and reset."""
    # Serialize refreshes with boot and reset, including in-flight boots that
    # have selected a snapshot but have not yet published their session.
    for session_id in set(session_booter).union(_session_locks):
        try:
            async with _session_locks.setdefault(session_id, asyncio.Lock()):
                booter = session_booter.get(session_id)
                if booter and await booter.available():
                    await operation(booter)
        except Exception as e:
            logger.warning(
                "Failed to refresh sandbox for session %s: %s",
                session_id,
                e,
            )


async def initialize_computers(profiles: Iterable[dict]) -> None:
    """Prepare host isolation before any runtime or plugin can use it.

    Args:
        profiles: Loaded profiles, including those using third-party runtimes.
    """
    if sys.platform != "win32" or not any(
        profile.get("provider_settings", {}).get("computer_use_runtime") == "local"
        for profile in profiles
    ):
        return
    try:
        from .process_sandbox.windows_setup import initialize_windows_sandbox

        await asyncio.to_thread(initialize_windows_sandbox)
    except Exception as exc:
        logger.warning("Windows Local sandbox is unavailable: %s", exc)


def get_local_booter() -> HostComputer:
    global local_booter
    if local_booter is None:
        local_booter = create_host()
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


async def release_session(session_id: str, *, discard: bool) -> None:
    """Retire one runtime's cached instance without resetting its storage."""
    async with _session_locks.setdefault(session_id, asyncio.Lock()):
        _clear_idle_state(session_id)
        booter = session_booter.pop(session_id, None)
        if booter is not None:
            try:
                if discard:
                    await booter.discard()
                else:
                    await booter.shutdown()
            except Exception:
                logger.exception("Could not confirm remote cleanup for %s", session_id)
    if local_booter is not None:
        await local_booter.release_owner(session_id)


async def shutdown_computers() -> None:
    """Drain in-flight startups and release process-wide provider resources."""
    for key in set(session_booter).union(_session_locks, idle_state):
        await release_session(key, discard=False)
    await shutdown_local_booter()
