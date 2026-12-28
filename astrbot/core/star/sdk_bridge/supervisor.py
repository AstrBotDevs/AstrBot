"""Monitor each physical Runner once, independently of the channel transport."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import HostUnavailable

from astrbot.core import logger
from astrbot.core.utils.plugin_scope import plugin_failure

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from .runners import Runner
    from .session import PluginSession


# Out-of-range SDK packages are allowed to try the negotiated RPC protocol.
SUPPORTED_SDK_VERSIONS = ">=0.0.1a1,<1.0"


class CircuitOpenError(RuntimeError):
    """The runner crashed too often; invocations fail fast until reload."""


@dataclass(frozen=True, slots=True)
class SupervisorTiming:
    """Tunable supervisor constants (overridable in tests)."""

    window_seconds: float = 60.0
    max_crashes: int = 5
    stable_seconds: float = 60.0
    base_backoff: float = 1.0
    max_backoff: float = 30.0
    ping_interval: float = 15.0
    ping_timeout: float = 5.0
    ping_max_misses: int = 3
    # Heavy plugins (large static datasets, dataset downloads at import) can
    # exceed a minute before answering the initialize handshake.
    start_timeout: float = 180.0


class RunnerSupervisor:
    """Own one Runner's membership, health checks and recovery policy."""

    def __init__(
        self,
        runner: Runner,
        *,
        planned_roots: tuple[Path, ...] = (),
        startup_limit: asyncio.Semaphore | None = None,
        fallback: Callable[[], RunnerSupervisor] | None = None,
        timing: SupervisorTiming | None = None,
    ) -> None:
        """Configure a physical Runner before the first session attaches.

        Args:
            runner: Resource owner that opens channels for this Runner.
            planned_roots: Reserve these slots together on initial startup.
            startup_limit: Shared budget for installations with startup work.
            fallback: Allocate a private Runner if sharing fails.
            timing: Optional timing overrides.
        """
        self.runner = runner
        self._planned_roots = planned_roots
        self.startup_limit = startup_limit
        self._fallback = fallback
        self.timing = timing or SupervisorTiming()
        self._lock = asyncio.Lock()
        self._members: dict[Path, PluginSession] = {}
        self._opened = False
        self._accepting = True
        self._started_at = 0.0
        self._consecutive = 0
        self._crashes: list[float] = []
        self._lifecycle_task: asyncio.Task[None] | None = None
        self._health_task: asyncio.Task[None] | None = None
        self.failed = False
        self.next_retry_at: float | None = None
        self.last_heartbeat_at: float | None = None
        self.missed_heartbeats = 0
        self.last_exit_code: int | None = None
        self.last_error: dict[str, Any] | None = None

    async def attach(self, session: PluginSession) -> None:
        """Open the first generation once. Member handshakes run outside the lock.

        Args:
            session: Newly started installation from this load plan.
        """
        async with self._lock:
            if self._accepting and not self._opened:
                try:
                    await self.runner.open(self._planned_roots or (session.root,))
                except HostUnavailable as exc:
                    if self._fallback is None:
                        raise
                    # No plugin has been imported when group negotiation fails.
                    self._accepting = False
                    logger.warning("Using dedicated SDK runners: %s", exc)
                else:
                    self._opened = True
                    self._started_at = time.monotonic()
            if self._accepting:
                self._members[session.root] = session
                return

        # A late starter must never reclaim a slot after a crash or final stop.
        if self._fallback is None:
            raise HostUnavailable("Runner has stopped")
        session.supervisor = self._fallback()
        await session.supervisor.attach(session)

    def watch(self) -> None:
        """Start one exit watcher and heartbeat loop for all established sessions."""
        if self._lifecycle_task is None:
            self._lifecycle_task = asyncio.create_task(self._lifecycle())
            self._health_task = asyncio.create_task(self._health_loop())

    async def detach(self, session: PluginSession) -> None:
        """Stop supervision and release the physical Runner on last detach.

        Args:
            session: Installation being stopped, possibly during initial startup.
        """
        async with self._lock:
            self._members.pop(session.root, None)
            if self._members:
                return
            self._accepting = False
            tasks = [t for t in (self._lifecycle_task, self._health_task) if t]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self._lifecycle_task = self._health_task = None
            if not session.established:
                await self.runner.abort()
            await self.runner.close(final=True)
            self._opened = False

    def _separate(self, session: PluginSession) -> None:
        """Transfer a disconnected member to a fresh supervised Runner.

        Args:
            session: Previously established member whose old slot is retired.
        """
        assert self._fallback is not None
        self._members.pop(session.root)
        dedicated = self._fallback()
        dedicated.timing = self.timing
        dedicated.last_error = self.last_error
        dedicated.last_exit_code = self.last_exit_code
        session.supervisor = dedicated
        dedicated._members[session.root] = session
        dedicated.watch()

    async def _backoff(self, failed_at: float) -> bool:
        """Count one physical failure and wait unless the circuit opens.

        Args:
            failed_at: Monotonic failure time, before potentially slow cleanup.

        Returns:
            Whether another recovery attempt should be made.
        """
        if failed_at - self._started_at >= self.timing.stable_seconds:
            self._consecutive = 0
        self._consecutive += 1
        self._crashes = [
            stamp
            for stamp in self._crashes
            if failed_at - stamp < self.timing.window_seconds
        ]
        self._crashes.append(failed_at)
        names = [root.name for root in self._members]
        if len(self._crashes) >= self.timing.max_crashes:
            self.failed = True
            logger.error("Runner for %s crashed repeatedly, circuit opened", names)
            for session in self._members.values():
                if session.on_circuit_open:
                    session.on_circuit_open()
            return False
        delay = min(
            self.timing.max_backoff,
            self.timing.base_backoff * (2 ** (self._consecutive - 1)),
        )
        delay *= 0.5 + random.random() * 0.5
        self.next_retry_at = time.time() + delay
        logger.info("Reconnecting Runner for %s in %.1fs", names, delay)
        try:
            await asyncio.sleep(delay)
        finally:
            self.next_retry_at = None
        return True

    async def _lifecycle(self) -> None:
        """Observe the physical link and recover all surviving members together."""
        try:
            while self._members and not self.failed:
                if self._opened:
                    code = await self.runner.wait_closed()
                    failed_at = time.monotonic()
                    self._opened = False
                    self._accepting = False
                    active = [
                        s
                        for s in self._members.values()
                        if s.established and not s.stopping
                    ]
                    if not active:
                        # The last shutdown hook may close its link before detach.
                        return
                    self.last_exit_code = code
                    if self.missed_heartbeats < self.timing.ping_max_misses:
                        reason = (
                            "runner_disconnected" if code is None else "runner_exited"
                        )
                        self.last_error = {"at": time.time(), "code": reason}
                    logger.warning(
                        "Runner for %s disconnected (code=%s)",
                        [root.name for root in self._members],
                        code,
                    )
                    await asyncio.gather(
                        *(s.disconnect() for s in active),
                        return_exceptions=True,
                    )
                    await self.runner.close()
                    if not await self._backoff(failed_at):
                        return
                members = [
                    s
                    for s in self._members.values()
                    if s.established and not s.stopping
                ]
                if not members:
                    return
                if self._fallback and (len(self._crashes) >= 2 or len(members) == 1):
                    # One crash is counted once, regardless of the number of peers.
                    for session in members:
                        self._separate(session)
                    return
                self._started_at = time.monotonic()
                try:
                    await self.runner.open(tuple(s.root for s in members))
                except Exception as exc:
                    self.last_error = plugin_failure(exc)
                    logger.error("Failed to reopen Runner: %s", exc)
                    if self._fallback is not None:
                        for session in members:
                            if not session.stopping:
                                self._separate(session)
                        return
                    if not await self._backoff(time.monotonic()):
                        return
                    continue
                self._opened = True
                self.last_heartbeat_at = None
                self.missed_heartbeats = 0
                async with asyncio.TaskGroup() as group:
                    for session in members:
                        if not session.stopping:
                            session.connecting = group.create_task(
                                self._restore(session)
                            )
                if not self._members:
                    await self.runner.close(final=True)
        finally:
            if self._health_task is not None:
                self._health_task.cancel()

    async def _restore(self, session: PluginSession) -> None:
        """Restore one peer without waiting for other members to initialize.

        Args:
            session: Previously established installation in this generation.
        """
        try:
            await session.initialize()
        except Exception as exc:
            failed_at = time.monotonic()
            logger.error("Failed to restore plugin %s: %s", session.root.name, exc)
            await session.disconnect()
            if self._fallback is not None:
                # A failed initialize consumes one slot. Leave healthy peers alone.
                if not session.stopping:
                    self._separate(session)
                    session.supervisor.last_error = plugin_failure(exc)
            else:
                self.last_error = plugin_failure(exc)
                self._opened = False
                await self.runner.abort()
                await self.runner.close()
                await self._backoff(failed_at)
        finally:
            session.connecting = None

    async def _health_loop(self) -> None:
        """Ping one ready channel per physical Runner, including during recovery."""
        while True:
            await asyncio.sleep(self.timing.ping_interval)
            for session in self._members.values():
                client = session.client
                if (
                    not session.stopping
                    and client is not None
                    and client.handshake is not None
                    and client.is_running
                ):
                    break
            else:
                continue
            try:
                await asyncio.wait_for(client.ping(), timeout=self.timing.ping_timeout)
            except Exception:
                # Removing a member during its ping says nothing about the worker.
                if session.stopping or session.client is not client:
                    continue
                self.missed_heartbeats += 1
                if self.missed_heartbeats >= self.timing.ping_max_misses:
                    self.last_error = {"at": time.time(), "code": "heartbeat_timeout"}
                    logger.error("Runner for %s is unresponsive", session.root.name)
                    await self.runner.abort()
            else:
                if session.client is client:
                    self.last_heartbeat_at = time.time()
                    self.missed_heartbeats = 0
