"""Allocate SDK supervisors, keeping one bulk plan separate from live resources."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from typing import TYPE_CHECKING

from astrbot.core import logger

from .planner import EnvironmentPlanner

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from ..runtime.base import PluginLoadCandidate
    from .supervisor import RunnerSupervisor
    from .ws_listener import ExternalRunnerListener


class RunnerPlan:
    """Group compatible local plugins that declare only basic capabilities."""

    def __init__(self, candidates: Iterable[PluginLoadCandidate]):
        """Collect eligible plugins with the same startup prerequisites.

        Args:
            candidates: Eligible local SDK installations, excluding disabled entries.
        """
        self._planner = EnvironmentPlanner()
        self._pending: dict[Path, tuple[asyncio.Lock, list[Path]]] = {}
        self._groups: dict[Path, tuple[tuple[Path, ...], Path]] = {}
        self.runners: dict[tuple[Path, ...], RunnerSupervisor] = {}
        try:
            from astrbot_sdk.runtime.metadata import parse_metadata

            from .policy import CAPABILITY_REGISTRY
        except ImportError:
            # Missing SDK dependencies are reported per plugin during startup.
            return
        candidates = list(candidates)
        by_prerequisites = defaultdict(list)
        ids = Counter(c.manifest.plugin_id for c in candidates if c.manifest)
        for candidate in candidates:
            manifest = candidate.manifest
            if (
                not manifest
                or ids[manifest.plugin_id] != 1
                or candidate.directory.is_symlink()
            ):
                continue
            try:
                declared = parse_metadata(candidate.declaration or {})
            except Exception:
                # Normal plugin startup will report invalid manifests.
                continue
            if (
                declared.plugin_id != manifest.plugin_id
                or declared.runtime.language != "python"
                or any(
                    CAPABILITY_REGISTRY.get(cap) != "basic"
                    for cap in declared.capabilities.all_ids
                )
            ):
                continue
            # Do not install a consumer's packages until its required providers
            # have passed the manager's checks. Peers share the same prerequisites.
            prerequisites = tuple(sorted(declared.dependencies.items()))
            by_prerequisites[prerequisites].append(candidate.directory)
        for roots in by_prerequisites.values():
            if len(roots) > 1:
                self._pending.update(dict.fromkeys(roots, (asyncio.Lock(), roots)))

    def discard(self, root: Path) -> None:
        """Remove an installation that stopped before its plan was ready.

        Args:
            root: Directory that can now be reused by a replacement plugin.
        """
        self._pending.pop(root, None)

    async def for_plugin(self, root: Path) -> tuple[tuple[Path, ...], Path] | None:
        """Prepare group environments once, outside the plugin startup semaphore.

        Args:
            root: Installation directory for this generation.

        Returns:
            Shared roots and interpreter, or None for independent execution.
        """
        pending = self._pending.get(root)
        if pending is None:
            return self._groups.get(root)
        lock, roots = pending
        async with lock:
            if root in self._pending:
                try:
                    plans = await self._planner.plan(
                        [member for member in roots if member in self._pending]
                    )
                except Exception:
                    logger.exception(
                        "Could not plan SDK group, using dedicated runners"
                    )
                    plans = []
                for members, python in plans:
                    # Cancellation may have freed a path for an upgrade while
                    # uv was running. Do not publish that environment.
                    if not all(member in self._pending for member in members):
                        continue
                    self._groups.update(dict.fromkeys(members, (members, python)))
                for member in roots:
                    self._pending.pop(member, None)
                if not self._pending:
                    try:
                        await asyncio.to_thread(
                            self._planner.prune,
                            {python for _, python in self._groups.values()},
                        )
                    except OSError as exc:
                        logger.warning(
                            "Failed to prune SDK group environments: %s", exc
                        )
            return self._groups.get(root)


class RunnerPool:
    """Own manager-wide listener slots and the local startup budget."""

    def __init__(self) -> None:
        self.listeners: dict[tuple[str, int], ExternalRunnerListener] = {}
        self._local_starts = asyncio.Semaphore(4)

    def dedicated(self) -> RunnerSupervisor:
        """Allocate a private environment for a new or separated installation."""
        from .runners import LocalRunner
        from .supervisor import RunnerSupervisor

        return RunnerSupervisor(LocalRunner(), startup_limit=self._local_starts)

    async def for_plugin(
        self, candidate: PluginLoadCandidate, plan: RunnerPlan | None
    ) -> RunnerSupervisor:
        """Choose the supervisor without opening a connection or claiming a slot.

        Args:
            candidate: Installation selected by the plugin manager.
            plan: Fresh bulk plan, absent for targeted changes.

        Returns:
            The supervisor shared by exactly the members of this Runner.
        """
        from .runners import ExternalRunner, LocalRunner
        from .supervisor import RunnerSupervisor

        if candidate.external is not None:
            assert candidate.listen
            return RunnerSupervisor(
                ExternalRunner(
                    self.listeners, candidate.listen, candidate.external["token"]
                )
            )
        root = candidate.directory
        if plan is not None and (group := await plan.for_plugin(root)):
            roots, python = group
            if roots not in plan.runners:
                plan.runners[roots] = RunnerSupervisor(
                    LocalRunner(python),
                    planned_roots=roots,
                    startup_limit=self._local_starts,
                    fallback=self.dedicated,
                )
            return plan.runners[roots]
        return self.dedicated()
