"""Runner supervision: crash restarts, backoff, circuit breaking, liveness.

Each supervisor owns a single plugin session. Local sessions can share
a physical worker through the Runner pool. Unexpected exits trigger a
restart with exponential backoff. A crash storm opens the circuit instead of
retrying forever. A periodic protocol ping kills unresponsive runners so
they go through the same crash path. Deliberate stops never restart.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astrbot_sdk.capabilities import CapabilitySet
from astrbot_sdk.errors import HostUnavailable
from astrbot_sdk.runtime.stdio_client import PluginHandshake, StdioPluginClient
from astrbot_sdk.runtime.transport import WebSocketTransport
from astrbot_sdk.runtime.ws_client import WSPluginClient

from astrbot.api.util import get_astrbot_version
from astrbot.core.utils.plugin_scope import current_invocation_id, plugin_failure

from .pool import SharedRunner, local_runner_env
from .venv import ensure_plugin_venv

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
    """Supervise a plugin session across dedicated or pooled worker generations."""

    def __init__(
        self,
        plugin_root: Path,
        *,
        python_executable: Path | str | None,
        env: Mapping[str, str],
        grants: CapabilitySet,
        config: Any,
        capability_handler: Any,
        logger: logging.Logger,
        on_circuit_open: Callable[[], None] | None = None,
        on_runner_exit: Callable[[], Awaitable[None]] | None = None,
        timing: SupervisorTiming | None = None,
        group: SharedRunner | None = None,
    ) -> None:
        """Initialize the supervisor for one plugin.

        Args:
            plugin_root: Plugin directory the runner loads.
            python_executable: Local plugin venv Python, or None for an external Runner.
            env: Extra environment for the runner (over the whitelist).
            grants: Capability grants passed to every start.
            config: Plugin config passed to every start.
            capability_handler: Runner-to-Host capability dispatcher.
            logger: Logger for lifecycle events.
            on_circuit_open: Called once when the circuit opens.
            on_runner_exit: Clear connection-owned state before restarting.
            timing: Optional timing overrides.
            group: Owner of the shared local process for a trusted installation.
        """
        self.group = group
        self.plugin_root = plugin_root
        self.python_executable = python_executable
        self.env = dict(env)
        self.grants = grants
        self.config = config
        self._config_lock = asyncio.Lock()
        self.capability_handler = capability_handler
        self.logger = logger
        self.on_circuit_open = on_circuit_open
        self.on_runner_exit = on_runner_exit
        self.on_restart: Callable[[PluginHandshake], None] | None = None
        self.timing = timing or SupervisorTiming()
        self._client: StdioPluginClient | None = None
        self._stopping = False
        self._failed = False
        self._started_at = 0.0
        self.restart_count = 0
        self.next_retry_at: float | None = None
        self.last_heartbeat_at: float | None = None
        self.missed_heartbeats = 0
        self.last_exit_code: int | None = None
        self.last_error: dict[str, Any] | None = None
        self._consecutive = 0
        self._crashes: list[float] = []
        self._lifecycle_task: asyncio.Task | None = None
        self._health_task: asyncio.Task | None = None

    @property
    def failed(self) -> bool:
        """Whether the circuit is open."""
        return self._failed

    async def _make_client(self) -> StdioPluginClient:
        """Create the next client; external supervisors await a redial here."""
        if self.group is not None:
            client = await self.group.connect(self)
            if client is not None:
                return client
            await self.group.release(self.plugin_root)
            self.group = None
            self.python_executable = None
        if self.python_executable is None:
            # Never use the shared venv once this session has left its group.
            self.python_executable = await ensure_plugin_venv(
                self.plugin_root, self.logger
            )
            self.env = local_runner_env(self.python_executable)
        return StdioPluginClient(
            self.plugin_root,
            python_executable=self.python_executable,
            capability_handler=self.capability_handler,
            logger=self.logger,
            env=self.env,
            start_timeout=self.timing.start_timeout,
        )

    async def start(self) -> PluginHandshake:
        """Start the runner and return its handshake.

        First-start failures propagate (the plugin fails to load); only
        restarts after a successful first start are supervised.
        """
        self._client = await self._make_client()
        self._client.astrbot_version = get_astrbot_version()
        self._client.sdk_versions = SUPPORTED_SDK_VERSIONS
        self._client.invocation_id_provider = current_invocation_id.get
        self._started_at = time.monotonic()
        async with self._config_lock:
            handshake = await self._client.start(
                granted_capabilities=self.grants,
                config=self.config,
            )
        self._lifecycle_task = asyncio.create_task(self._lifecycle())
        self._health_task = asyncio.create_task(self._health_loop())
        return handshake

    async def reconfigure(self, config: Any) -> None:
        """Apply values to the current Runner and retain them for reconnects.

        Args:
            config: Latest saved plugin configuration.
        """
        async with self._config_lock:
            self.config = config
            client = self._client
            if client is not None and client.is_running:
                await client.reconfigure(config)

    async def stop(self) -> None:
        """Stop the runner deliberately; no restart is scheduled."""
        self._stopping = True
        for task in (self._lifecycle_task, self._health_task):
            if task is not None:
                task.cancel()
        for task in (self._lifecycle_task, self._health_task):
            if task is not None:
                await asyncio.gather(task, return_exceptions=True)
        self._lifecycle_task = None
        self._health_task = None
        try:
            if self._client is not None:
                if self._client.handshake is None and self.group is None:
                    self._client.kill_process()
                await self._client.close()
        finally:
            self._client = None
            if self.group is not None:
                await self.group.release(self.plugin_root)
                self.group = None

    def require_client(self) -> StdioPluginClient:
        """Return the running client or fail the invocation fast."""
        if self._failed:
            raise CircuitOpenError(
                f"plugin runner for {self.plugin_root.name} is unavailable: "
                "circuit opened after repeated crashes"
            )
        if self._client is None or not self._client.is_running:
            raise HostUnavailable(
                f"plugin runner for {self.plugin_root.name} is restarting"
            )
        return self._client

    def _register_crash(self) -> bool:
        """Record one crash; returns False when the circuit should open."""
        now = time.monotonic()
        if now - self._started_at >= self.timing.stable_seconds:
            self._consecutive = 0
        self._consecutive += 1
        self._crashes = [
            stamp for stamp in self._crashes if now - stamp < self.timing.window_seconds
        ]
        self._crashes.append(now)
        return len(self._crashes) < self.timing.max_crashes

    async def _lifecycle(self) -> None:
        """Watch the runner and restart it after unexpected exits."""
        while not self._stopping:
            client = self._client
            code = await client.wait_exited() if client is not None else None
            if self._stopping or self._client is not client:
                return
            self._client = None
            if client is not None:
                self.last_exit_code = code
                if self.missed_heartbeats < self.timing.ping_max_misses:
                    reason = "runner_disconnected" if code is None else "runner_exited"
                    self.last_error = {"at": time.time(), "code": reason}
            if self.on_runner_exit is not None:
                await self.on_runner_exit()
            if code is not None:
                self.logger.warning(
                    f"Plugin runner for {self.plugin_root.name} exited "
                    f"unexpectedly (code={code})",
                )
            if not self._register_crash():
                self._failed = True
                self.logger.error(
                    f"Plugin runner for {self.plugin_root.name} crashed "
                    f"{self.timing.max_crashes} times within "
                    f"{self.timing.window_seconds:.0f}s; circuit opened",
                )
                if self.on_circuit_open is not None:
                    self.on_circuit_open()
                return
            delay = min(
                self.timing.max_backoff,
                self.timing.base_backoff * (2 ** (self._consecutive - 1)),
            )
            delay *= 0.5 + random.random() * 0.5
            self.next_retry_at = time.time() + delay
            self.logger.info(
                f"Restarting plugin runner for {self.plugin_root.name} "
                f"in {delay:.1f}s (attempt {self._consecutive})",
            )
            await asyncio.sleep(delay)
            self.next_retry_at = None
            if self._stopping:
                return
            client = None
            try:
                self._started_at = time.monotonic()
                client = await self._make_client()
                client.astrbot_version = get_astrbot_version()
                client.sdk_versions = SUPPORTED_SDK_VERSIONS
                client.invocation_id_provider = current_invocation_id.get
                async with self._config_lock:
                    handshake = await client.start(
                        granted_capabilities=self.grants,
                        config=self.config,
                    )
                    self._client = client
                    if self.on_restart:
                        self.on_restart(handshake)
                    self.restart_count += 1
                    self.last_heartbeat_at = None
                    self.missed_heartbeats = 0
            except asyncio.CancelledError:
                # A reconnecting client is not owned by stop() until start returns.
                if client is not None:
                    if client.handshake is None and self.group is None:
                        client.kill_process()
                    await client.close()
                raise
            except Exception as exc:  # noqa: BLE001 - any start failure counts
                self.last_error = plugin_failure(exc)
                self.logger.error(
                    f"Plugin runner for {self.plugin_root.name} failed to "
                    f"restart: {exc}",
                )
                if client is not None:
                    await client.close()
                    if self.group is not None:
                        # A failed handshake consumes this generation's slot.
                        # Retry independently without restarting healthy peers.
                        await self.group.release(self.plugin_root)
                        self.group = None
                        self.python_executable = None
                # The next loop iteration registers this failed attempt.
                self._client = None
                continue
            self.logger.info(
                f"Plugin runner for {self.plugin_root.name} restarted",
            )

    async def _health_loop(self) -> None:
        """Kill runners that stop answering protocol pings."""
        while not self._stopping:
            await asyncio.sleep(self.timing.ping_interval)
            client = self._client
            if client is None or self._stopping or self._failed:
                continue
            # One ping per physical process. Leadership passes to the next
            # ready member when a plugin stops or is being reloaded.
            peers = [self]
            if self.group is not None:
                peers = [
                    peer
                    for peer in self.group.sessions.values()
                    if peer._client is not None
                    and peer._client.handshake is not None
                    and peer._client.is_running
                    and not peer._stopping
                ]
                if not peers or peers[0] is not self:
                    continue
            try:
                await asyncio.wait_for(client.ping(), timeout=self.timing.ping_timeout)
            except Exception:  # noqa: BLE001 - any ping failure is a miss
                if client is not self._client or self._stopping:
                    continue
                for peer in peers:
                    peer.missed_heartbeats += 1
                if self.missed_heartbeats >= self.timing.ping_max_misses:
                    for peer in peers:
                        peer.last_error = {
                            "at": time.time(),
                            "code": "heartbeat_timeout",
                        }
                    self.logger.error(
                        f"Plugin runner for {self.plugin_root.name} is "
                        "unresponsive; killing it",
                    )
                    client.kill_process()
            else:
                if client is self._client:
                    for peer in peers:
                        peer.last_heartbeat_at = time.time()
                        peer.missed_heartbeats = 0


class ExternalRunnerSupervisor(RunnerSupervisor):
    """Supervise one externally spawned Runner connected over WebSocket.

    The Runner process lifecycle belongs to the operator (systemd, Docker,
    a remote machine). After a disconnect the supervisor backs off and
    waits for the Runner to redial instead of respawning anything.
    """

    def __init__(
        self,
        name: str,
        *,
        claims: asyncio.Queue[WebSocketTransport],
        grants: CapabilitySet,
        config: Any,
        capability_handler: Any,
        logger: logging.Logger,
        on_circuit_open: Callable[[], None] | None = None,
        on_runner_exit: Callable[[], Awaitable[None]] | None = None,
        timing: SupervisorTiming | None = None,
    ) -> None:
        """Initialize the supervisor for one external plugin slot.

        Args:
            name: External plugin name used in logs and registry paths.
            claims: Queue yielding accepted transports for this slot.
            grants: Capability grants passed to every start.
            config: Plugin config passed to every start.
            capability_handler: Runner-to-Host capability dispatcher.
            logger: Logger for lifecycle events.
            on_circuit_open: Called once when the circuit opens.
            on_runner_exit: Clear connection-owned state before restarting.
            timing: Optional timing overrides.
        """
        super().__init__(
            Path(name),
            python_executable=None,
            env={},
            grants=grants,
            config=config,
            capability_handler=capability_handler,
            logger=logger,
            on_circuit_open=on_circuit_open,
            on_runner_exit=on_runner_exit,
            timing=timing,
        )
        self._claims = claims

    @property
    def waiting_for_connection(self) -> bool:
        """Whether the initial connection has yet to arrive."""
        return self._client is None

    async def _make_client(self) -> WSPluginClient:
        """Wait for the Runner to dial in and wrap its connection."""
        transport = await self._claims.get()
        while transport.closed:
            transport = await self._claims.get()
        return WSPluginClient(
            transport,
            capability_handler=self.capability_handler,
            logger=self.logger,
            start_timeout=self.timing.start_timeout,
        )
