"""Host-owned membership for trusted local runners, scoped to one bulk load."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from astrbot.core import logger
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

from .planner import EnvironmentPlanner

if TYPE_CHECKING:
    from collections.abc import Iterable

    from astrbot_sdk.runtime.group import StdioRunnerGroup
    from astrbot_sdk.runtime.stdio_client import StdioPluginClient

    from ..runtime.base import PluginLoadCandidate
    from .supervisor import RunnerSupervisor


def local_runner_env(python: Path) -> dict[str, str]:
    """Keep Core off the child import and executable search paths.

    Args:
        python: Interpreter in the chosen local environment.

    Returns:
        Runner overrides applied after filtering inherited variables.
    """
    core_bin = Path(sys.executable).parent if sys.prefix != sys.base_prefix else None
    search = [p for p in os.get_exec_path() if p and Path(p) != core_bin]
    return {
        "ASTRBOT_SDK_DATA_DIR": str(Path(get_astrbot_data_path()) / "plugin_data"),
        "VIRTUAL_ENV": str(python.parent.parent),
        "PATH": os.pathsep.join([str(python.parent), *search]),
        "PYTHONSAFEPATH": "1",
    }


class RunnerPool:
    """Plan only installations explicitly trusted by the Host for this load."""

    def __init__(self, config_dir: Path, candidates: Iterable[PluginLoadCandidate]):
        """Match both a plugin ID and its local installation to a trust domain.

        Args:
            config_dir: Host configuration directory.
            candidates: Eligible local SDK installations, excluding disabled entries.
        """
        self._planner = EnvironmentPlanner()
        self._pending: dict[Path, tuple[asyncio.Lock, list[Path]]] = {}
        self._groups: dict[Path, SharedRunner] = {}
        policy_file = config_dir / "sdk_bridge_grants.json"
        if not policy_file.is_file():
            return
        try:
            policy = json.loads(policy_file.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            logger.warning("Skipping SDK grouping due to invalid Host policy: %s", exc)
            return
        if not isinstance(policy, dict):
            return
        try:
            from astrbot_sdk.runtime.metadata import parse_metadata

            from .policy import CAPABILITY_REGISTRY
        except ImportError:
            # Missing SDK dependencies are reported per plugin during startup.
            return
        candidates = list(candidates)
        domains = defaultdict(list)
        ids = Counter(c.manifest.plugin_id for c in candidates if c.manifest)
        for candidate in candidates:
            manifest = candidate.manifest
            if (
                not manifest
                or ids[manifest.plugin_id] != 1
                or candidate.directory.is_symlink()
            ):
                continue
            rule = policy.get(manifest.plugin_id)
            if (
                not isinstance(rule, dict)
                or rule.get("installation") != candidate.root_dir_name
            ):
                continue
            domain = rule.get("trust_group")
            if not isinstance(domain, str) or not domain.strip():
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
            domains[domain, prerequisites].append(candidate.directory)
        for roots in domains.values():
            if len(roots) > 1:
                self._pending.update(dict.fromkeys(roots, (asyncio.Lock(), roots)))

    def discard(self, root: Path) -> None:
        """Remove an installation that stopped before its plan was ready.

        Args:
            root: Directory that can now be reused by a replacement plugin.
        """
        self._pending.pop(root, None)

    async def for_plugin(self, root: Path) -> SharedRunner | None:
        """Prepare group environments once, outside the plugin startup semaphore.

        Args:
            root: Installation directory for this generation.

        Returns:
            A worker shared by trusted members, or None for independent execution.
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
                    self._groups.update(
                        dict.fromkeys(members, SharedRunner(members, python))
                    )
                for member in roots:
                    self._pending.pop(member, None)
                if not self._pending:
                    try:
                        await asyncio.to_thread(
                            self._planner.prune,
                            {g.python for g in self._groups.values()},
                        )
                    except OSError as exc:
                        logger.warning(
                            "Failed to prune SDK group environments: %s", exc
                        )
            return self._groups.get(root)


class SharedRunner:
    """Own the physical child while each member retains its own SDK session."""

    def __init__(self, roots: tuple[Path, ...], python: Path):
        self.python = python
        self._roots = list(roots)
        self._lock = asyncio.Lock()
        self._worker: StdioRunnerGroup | None = None
        self._last_crash: float | None = None
        self._split = False
        self.sessions: dict[Path, RunnerSupervisor] = {}

    async def connect(self, session: RunnerSupervisor) -> StdioPluginClient | None:
        """Claim a slot without waiting for other installations to initialize.

        Args:
            session: Owner of the logical channel and its capability dispatcher.

        Returns:
            A fresh plugin client, or None to fall back to a private environment.
        """
        from astrbot_sdk.errors import HostUnavailable

        async with self._lock:
            if self._worker is not None and not self._worker.is_running:
                lost, self._worker = self._worker, None
                now = time.monotonic()
                if (
                    self._last_crash is not None
                    and now - self._last_crash < session.timing.window_seconds
                ):
                    self._split = True
                    logger.warning(
                        "Repeated SDK group crashes, splitting %s", self._roots
                    )
                self._last_crash = now
                await lost.close()
            if self._split or (len(self._roots) < 2 and self._worker is None):
                return None
            if self._worker is None:
                try:
                    from astrbot_sdk.runtime.group import StdioRunnerGroup

                    self._worker = await StdioRunnerGroup.spawn(
                        self._roots,
                        python_executable=self.python,
                        env=local_runner_env(self.python),
                        logger=session.logger,
                    )
                except (ImportError, HostUnavailable) as exc:
                    # The worker proves protocol support before loading any plugin.
                    self._split = True
                    logger.warning("Using dedicated SDK runners: %s", exc)
                    return None
            client = self._worker.client(
                session.plugin_root,
                capability_handler=session.capability_handler,
                logger=session.logger,
                start_timeout=session.timing.start_timeout,
            )
            self.sessions[session.plugin_root] = session
            return client

    async def release(self, root: Path) -> None:
        """Retire a slot permanently and reap the last member's worker.

        Args:
            root: Installation stopped or moved to a private process.
        """
        async with self._lock:
            self.sessions.pop(root, None)
            if root in self._roots:
                self._roots.remove(root)
            if not self.sessions and self._worker is not None:
                worker, self._worker = self._worker, None
                await worker.close()
