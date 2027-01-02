"""Core-owned task authorization, persistent workspaces and execution sessions.

A registered runtime reads its admitted turn's ``turn.context``. For scheduled
work, Core dispatches an opaque source and keeps the dispatch open until the
job completes. The runtime can then open a new context without a message::

    async with runtime.services.open_context(source) as ctx:
        report = await ctx.workspace.read("report.csv")
        output = await ctx.computer.fs.read("result.csv")

The first path always belongs to the persistent UMO workspace. The second
belongs to the selected environment, which may have its own filesystem.
A Core job uses ``execution_services.dispatch(None, umo, permissions, ...)``
and ``execution_services.open_context(source)``. Only the trusted dispatcher
chooses a principal, origin and authorization ceiling.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from uuid import uuid4
from weakref import WeakSet

from astrbot.core.agent_permissions import AgentPermissions, PrincipalType
from astrbot.core.computer import Computer, computer_client
from astrbot.core.computer.policy import (
    configured_local_policy,
    execution_policy,
    sandbox_execution,
    workspace_access,
)
from astrbot.core.workspace import (
    LocalAccess,
    LocalWorkspaceStorage,
    Workspace,
    WorkspaceBinding,
    WorkspaceStorage,
    bind_workspace,
    resolve_session_root,
)

if TYPE_CHECKING:
    from astrbot.core.agent.runtime import AgentTurn
    from astrbot.core.computer.base import ComputerBooter
    from astrbot.core.db import BaseDatabase
    from astrbot.core.skills.skill_manager import SkillInfo


class TaskSource:
    """Opaque receipt for one live Core dispatch. Only issued objects are accepted."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class _Grant:
    runtime: str
    umo: str
    permissions: AgentPermissions
    config: Callable[[], dict]
    active: Callable[[], bool]
    owner_active: Callable[[], bool]
    skills: list[SkillInfo] | None = None

    def current(self) -> tuple[dict, AgentPermissions]:
        if not self.owner_active() or not self.active():
            raise PermissionError("Task or runtime binding expired.")
        config = self.config()
        permissions = self.permissions
        principal = permissions.principal
        if principal is None:
            raise PermissionError("Task source identity is unavailable.")
        if (
            permissions.is_admin
            and principal.type == PrincipalType.USER
            and principal.id not in config.get("admins_id", [])
        ):
            permissions = AgentPermissions(principal=principal)
        return config.get("provider_settings", {}), permissions


class WorkspaceService:
    """Resolve the authorized persistent file view independently of execution."""

    def __init__(self, db: BaseDatabase | None = None):
        self._db = db

    def open(self, grant: _Grant) -> Workspace:
        """Resolve the current workspace and recheck access on each file operation."""

        @asynccontextmanager
        async def files() -> AsyncIterator[WorkspaceStorage]:
            settings, caller = grant.current()
            if workspace_access(settings, caller.role) == "off":
                raise PermissionError("Workspace access is disabled.")
            root = await resolve_session_root(grant.umo, self._db)

            def access() -> str:
                current, user = grant.current()
                return workspace_access(current, user.role)

            storage = LocalWorkspaceStorage(
                root,
                permission_check=lambda: access() != "off",
                write_check=lambda: access() == "read_write",
            )
            storage.check_access()
            yield storage

        return Workspace(files)


class ExecutionContext:
    """Two peer handles valid for the current task scope only."""

    def __init__(
        self,
        workspace: Workspace,
        computer: Computer,
        grant: _Grant,
        files: Callable[[], Awaitable[Computer]],
    ):
        self.workspace = workspace
        self.computer = computer
        self._grant = grant
        self._files = files

    def _authorization(self, umo: str) -> tuple[dict, AgentPermissions]:
        if self._grant.umo != umo:
            raise PermissionError("Task origin changed.")
        return self._grant.current()

    @property
    def session_id(self) -> str:
        """Identify the execution owner for task controls and cached capabilities."""
        return computer_client.session_key(self._grant.runtime, self._grant.umo)

    @property
    def permissions(self) -> AgentPermissions:
        """Return current task permissions capped by the original delegation."""
        return self._grant.current()[1]


class ComputerService:
    """Bind a provider lazily and own execution resources beyond individual turns."""

    def __init__(
        self,
        config: Callable[[str], dict],
        db: BaseDatabase | None = None,
        initialize: Callable[[ComputerBooter], Awaitable[None]] | None = None,
    ):
        self._config = config
        self._db = db
        self._initialize = initialize
        self._owners: dict[tuple[str, str], object] = {}
        self._primary: dict[str, str] = {}
        self._instances: dict[str, str] = {}
        self._transition = asyncio.Lock()

    def get_config(self, umo: str) -> dict:
        """Resolve a live profile using the full message origin."""
        return self._config(umo)

    def _primary_runtime(self, umo: str) -> str:
        return self._config(umo).get("agent", {}).get("runtime", "astrbot")

    async def reconcile(
        self, umo: str | None = None, *, closing: str | None = None
    ) -> None:
        """Invalidate the former owner before draining startup, sessions and timers."""
        async with self._transition:
            retiring = []
            for origin, previous in list(self._primary.items()):
                if umo is not None and origin != umo:
                    continue
                current = self._primary_runtime(origin)
                self._primary[origin] = current
                if previous != current:
                    retiring.append((previous, origin))
            if closing is not None:
                retiring.extend(key for key in self._owners if key[0] == closing)
            # Revoke every changed origin before the first potentially slow cleanup.
            releases = []
            for key in set(retiring):
                if self._owners.pop(key, None) is not None:
                    session_id = computer_client.session_key(*key)
                    self._instances[session_id] = uuid4().hex
                    releases.append(
                        computer_client.release_session(session_id, discard=True)
                    )
            if releases:
                await asyncio.gather(*releases)

    async def owner(self, runtime: str, umo: str) -> Callable[[], bool]:
        """Track the effective primary separately from a temporary delegate."""
        if self._primary.get(umo) != self._primary_runtime(umo):
            await self.reconcile(umo)
        async with self._transition:
            self._primary.setdefault(umo, self._primary_runtime(umo))
            key = (runtime, umo)
            token = self._owners.setdefault(key, object())

        def valid() -> bool:
            return self._owners.get(key) is token and (
                runtime != self._primary.get(umo)
                or runtime == self._primary_runtime(umo)
            )

        return valid

    async def close(self) -> None:
        """Stop serving old grants and close managed resources without deleting files."""
        async with self._transition:
            owners, self._owners = self._owners, {}
            self._primary.clear()
            for key in owners:
                await computer_client.release_session(
                    computer_client.session_key(*key), discard=False
                )

    def open(
        self,
        grant: _Grant,
        workspace: Workspace,
    ) -> ExecutionContext:
        """Create caller-scoped lazy handles without acquiring an execution environment."""
        session_id = computer_client.session_key(grant.runtime, grant.umo)

        async def bind(capability: str | None = None) -> Computer:
            settings, caller = grant.current()
            mode = settings.get("computer_use_runtime", "none")
            provider_name = settings.get("sandbox", {}).get("booter")
            executing = capability not in (None, "upload", "download")
            if mode == "none" and not executing:
                return Computer(workspace)
            if mode not in ("local", "sandbox"):
                raise PermissionError("Computer execution is disabled.")

            def validate() -> None:
                current, user = grant.current()
                if (
                    user != caller
                    or current.get("computer_use_runtime") != mode
                    or current.get("sandbox", {}).get("booter") != provider_name
                ):
                    raise PermissionError("Computer permissions changed.")
                if mode == "sandbox":
                    if (
                        current.get("computer_use_require_admin", True)
                        and not user.is_admin
                    ):
                        raise PermissionError(
                            "Sandbox access requires an administrator."
                        )
                    if executing and not sandbox_execution(current, user.role):
                        raise PermissionError(
                            "Execution requires workspace read-write and sandbox execution permissions."
                        )
                elif workspace_access(current, user.role) == "off":
                    raise PermissionError("Workspace access is disabled.")

            validate()
            if mode == "sandbox":
                provider = await computer_client.get_booter(
                    self,
                    session_id,
                    umo=grant.umo,
                    validate=validate,
                    instance_id=self._instances.get(session_id),
                    initialize=self._initialize
                    if sandbox_execution(settings, caller.role)
                    else None,
                )
                validate()
                bound = await bind_workspace(provider)
                binding = bound.binding
                if binding is None:
                    raise PermissionError("Missing sandbox binding.")
                binding.validate = validate

                def search() -> None:
                    validate()
                    latest, user = grant.current()
                    if not binding.supports("native_search") and not (
                        binding.supports("shell")
                        and sandbox_execution(latest, user.role)
                    ):
                        raise PermissionError(
                            "Search requires native search or permitted Shell access."
                        )

                binding.validate_search = search
                return bound

            policy = (execution_policy if executing else configured_local_policy)(
                settings, caller.role
            )
            if executing and (
                not policy.allow_execution
                or (
                    sys.platform == "win32"
                    and policy.requires_sandbox
                    and policy.filesystem_scope == "host"
                )
            ):
                raise PermissionError(
                    policy.execution_disabled_reason or "Local execution is disabled."
                )
            if policy.filesystem_scope == "none":
                if not executing:
                    return Computer(workspace)
                raise PermissionError("Local access is disabled.")
            root = await resolve_session_root(grant.umo, self._db)
            validate()

            # Long-running jobs must not retain an entire completed turn.
            authorization = (
                replace(grant, active=lambda: True, skills=None) if executing else grant
            )

            def unchanged() -> bool:
                try:
                    current, user = authorization.current()
                    return (
                        user == caller
                        and current.get("computer_use_runtime") == mode
                        and workspace_access(current, user.role) != "off"
                        and configured_local_policy(current, user.role) == policy
                    )
                except PermissionError:
                    return False

            def launch() -> bool:
                current, user = grant.current()
                latest = configured_local_policy(current, user.role)
                return (
                    unchanged()
                    and latest.shell_command_mode == policy.shell_command_mode
                    and latest.shell_commands == policy.shell_commands
                )

            if not launch():
                raise PermissionError("Local permissions changed.")
            access = LocalAccess(
                policy,
                session_id,
                caller.resource_owner,
                caller.is_admin,
                unchanged,
                plugin_skills=grant.skills or [],
                write_check=lambda: (
                    workspace_access(grant.current()[0], caller.role) == "read_write"
                ),
                launch_check=launch,
            )
            return await bind_workspace(
                computer_client.get_local_booter() if executing else None,
                root=root,
                access=access,
            )

        @asynccontextmanager
        async def files() -> AsyncIterator[WorkspaceStorage]:
            bound = await bind()
            async with bound.fs.open_storage() as storage:
                yield storage

        async def acquire(_operation: str, capability: str) -> WorkspaceBinding:
            bound = await bind(capability)
            if bound.binding is None:
                raise PermissionError("Execution is unavailable.")
            return bound.binding

        return ExecutionContext(
            workspace,
            Computer(
                Workspace(files),
                _acquire=acquire,
                _transfer=workspace,
                _caller=lambda: (session_id, grant.current()[1]),
            ),
            grant,
            bind,
        )


class RuntimeServices:
    """Runtime-facing entry point. Registration alone conveys no file or code grant."""

    def __init__(self, owner: ExecutionServices, name: str):
        self._owner = owner
        self._name = name

    async def close(self) -> None:
        """Retire this runtime's resources while leaving other owners untouched."""
        await self._owner.close_runtime(self._name)

    @asynccontextmanager
    async def open_context(self, source: TaskSource) -> AsyncIterator[ExecutionContext]:
        """Borrow services until the earlier of scope exit or dispatch cancellation."""
        grant = self._owner._sources.get(source)
        if grant is None or grant.runtime != self._name:
            raise PermissionError("Missing or mismatched task source.")
        live = True
        scoped = replace(grant, active=lambda: live and grant.active())
        scoped.current()
        try:
            yield self._owner.computer.open(scoped, self._owner.workspace.open(scoped))
        finally:
            live = False


_active: WeakSet[ExecutionServices] = WeakSet()


async def refresh_execution_services(umo: str | None = None) -> None:
    """Apply a profile, routing or override change to live execution owners."""
    for services in list(_active):
        await services.computer.reconcile(umo)
    local = computer_client.local_booter
    if local is not None:
        await local.retire_invalid_sessions()


class ExecutionServices:
    """Trusted Core dispatcher. Runtimes receive only their scoped RuntimeServices."""

    def __init__(
        self,
        config: Callable[[str], dict],
        runtimes: Mapping[str, object],
        *,
        db: BaseDatabase | None = None,
        initialize: Callable[[ComputerBooter], Awaitable[None]] | None = None,
    ):
        self.workspace = WorkspaceService(db)
        self.computer = ComputerService(config, db, initialize)
        self._runtimes = runtimes
        self._sources: dict[TaskSource, _Grant] = {}
        self._closed = False

    def open_context(
        self, source: TaskSource
    ) -> AbstractAsyncContextManager[ExecutionContext]:
        """Open a Core-issued task directly, including jobs without an agent runtime."""
        grant = self._sources.get(source)
        if grant is None:
            raise PermissionError("Invalid task source.")
        return RuntimeServices(self, grant.runtime).open_context(source)

    def for_runtime(self, name: str) -> RuntimeServices:
        """Bind an entry point to the registered runtime identity."""
        if name not in self._runtimes or self._closed:
            raise PermissionError("Unknown or closed runtime.")
        return RuntimeServices(self, name)

    @asynccontextmanager
    async def dispatch(
        self,
        runtime: str | None,
        umo: str,
        permissions: AgentPermissions,
        *,
        active: Callable[[], bool],
        skills: list[SkillInfo] | None = None,
    ) -> AsyncIterator[TaskSource]:
        """Issue a source for an admitted task, independent of any scheduler record.

        Args:
            runtime: Host-selected registered runtime or None for Core work.
            umo: Verified origin, never provided by the runtime.
            permissions: Core-resolved principal and delegation ceiling.
            active: Whether this dispatch is still live and has not been cancelled.
            skills: Plugin skills admitted for this dispatch.
        """
        if (
            not umo
            or not permissions.principal
            or (runtime is not None and runtime not in self._runtimes)
            or self._closed
            or not active()
        ):
            raise PermissionError("Invalid task dispatch.")
        runtime = runtime or ""
        registered = self._runtimes.get(runtime)
        _active.add(self)
        owner = await self.computer.owner(runtime, umo)
        source = TaskSource()
        self._sources[source] = _Grant(
            runtime,
            umo,
            permissions,
            lambda: self.computer.get_config(umo),
            lambda: source in self._sources and active(),
            lambda: (
                not self._closed
                and self._runtimes.get(runtime) is registered
                and owner()
            ),
            skills,
        )
        try:
            yield source
        finally:
            self._sources.pop(source, None)

    @asynccontextmanager
    async def turn(self, turn: AgentTurn, umo: str) -> AsyncIterator[None]:
        """Attach scoped handles after admission and drop them at settlement."""
        name = turn.session.runtime_name
        permissions = turn.input.permissions
        if not permissions.principal or name not in self._runtimes:
            yield
            return
        async with self.dispatch(
            name,
            umo,
            permissions,
            active=lambda: not turn.cancellation_requested and not turn.done,
            skills=turn.input.skills,
        ) as source:
            async with self.for_runtime(name).open_context(source) as ctx:
                turn.context = ctx
                try:
                    yield
                finally:
                    turn.context = None

    async def close_runtime(self, name: str) -> None:
        """Revoke only this registered runtime's execution environments."""
        await self.computer.reconcile(closing=name)

    async def close(self) -> None:
        """Invalidate all outstanding dispatches before closing host resources."""
        self._closed = True
        self._sources.clear()
        _active.discard(self)
        await self.computer.close()
        if not _active:
            await computer_client.shutdown_computers()
