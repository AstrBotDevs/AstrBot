from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest
from astrbot_plugin.capabilities import CapabilityGrant, CapabilitySet
from astrbot_plugin.errors import HostUnavailable
from astrbot_plugin.events import MessageEvent

from astrbot.core.star.sdk_bridge.convert import to_sdk_event
from astrbot.core.star.sdk_bridge.runners import LocalRunner
from astrbot.core.star.sdk_bridge.session import PluginSession
from astrbot.core.star.sdk_bridge.supervisor import (
    CircuitOpenError,
    RunnerSupervisor,
    SupervisorTiming,
)
from tests.unit.sdk_runtime import core_event, write_sdk_plugin


def make_event() -> MessageEvent:
    return to_sdk_event(core_event("ok"))


async def no_capabilities(
    grant: CapabilityGrant,
    operation: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    raise AssertionError(f"unexpected capability call: {grant.id} {operation}")


async def wait_for_client(
    session: PluginSession,
    timeout: float = 10.0,
    old_client: Any = None,
) -> None:
    async with asyncio.timeout(timeout):
        while True:
            try:
                if session.require_client() is not old_client:
                    return
            except HostUnavailable:
                pass
            await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_wedged_runner_restarts_then_repeated_crashes_open_circuit(tmp_path):
    plugin_root = tmp_path / "wedged"
    write_sdk_plugin(
        plugin_root,
        """
import time
from astrbot_plugin import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("wedge")
    async def wedge(self, event: MessageEvent):
        time.sleep(60)
        yield event.plain_result("unreachable")
""",
    )
    opened = asyncio.Event()
    supervisor = RunnerSupervisor(
        LocalRunner(Path(sys.executable)),
        timing=SupervisorTiming(
            max_crashes=2,
            base_backoff=0.05,
            ping_interval=0.1,
            ping_timeout=0.2,
            ping_max_misses=2,
        ),
    )
    session = PluginSession(
        supervisor,
        plugin_root,
        grants=CapabilitySet.from_ids("storage.kv", "assets.transfer", "message.send"),
        config=None,
        capability_handler=no_capabilities,
        on_circuit_open=opened.set,
    )
    try:
        await session.start()
        first = session.require_client()
        wedged = asyncio.create_task(anext(first.invoke("wedge", make_event())))
        try:
            await wait_for_client(session, timeout=20, old_client=first)
        finally:
            wedged.cancel()
            await asyncio.gather(wedged, return_exceptions=True)
        replacement = session.require_client()
        assert session.restart_count == 1
        assert supervisor.last_error["code"] == "heartbeat_timeout"
        assert supervisor.missed_heartbeats == 0
        assert await replacement.ping()
        await supervisor.runner.abort()
        await asyncio.wait_for(opened.wait(), timeout=15)
        assert supervisor.failed and supervisor.next_retry_at is None
        with pytest.raises(CircuitOpenError):
            session.require_client()
    finally:
        await session.stop()


class _AbruptCloseClient:
    async def close(self) -> None:
        from websockets.exceptions import ConnectionClosedError

        raise ConnectionClosedError(None, None)


@pytest.mark.asyncio
async def test_session_teardown_tolerates_abrupt_close(tmp_path):
    supervisor = RunnerSupervisor(LocalRunner(Path(sys.executable)))
    session = PluginSession(
        supervisor,
        tmp_path / "closed",
        grants=CapabilitySet.from_ids("storage.kv"),
        config=None,
        capability_handler=no_capabilities,
    )
    session.established = True
    supervisor._members[session.root] = session

    session.client = _AbruptCloseClient()  # type: ignore[assignment]
    await session.disconnect()
    assert session.client is None

    session.client = _AbruptCloseClient()  # type: ignore[assignment]
    await session.stop()
    assert session.client is None
    assert session.root not in supervisor._members


@pytest.mark.asyncio
async def test_supervisor_recovers_when_member_disconnect_fails(tmp_path, monkeypatch):
    class FakeRunner:
        transfer_dir = None
        transport = "stdio"
        initial_state = "starting"
        offline_state = "restarting"

        def __init__(self) -> None:
            self.open_calls = 0
            self.closed_calls = 0
            self._closed = asyncio.Event()

        async def open(self, roots) -> None:
            self.open_calls += 1
            self._closed = asyncio.Event()

        async def wait_closed(self) -> int:
            await self._closed.wait()
            return 1

        async def abort(self) -> None:
            self._closed.set()

        async def close(self, *, final: bool = False) -> None:
            self.closed_calls += 1
            self._closed.set()

    runner = FakeRunner()
    supervisor = RunnerSupervisor(
        runner,
        timing=SupervisorTiming(base_backoff=0.01, max_backoff=0.02),
    )
    supervisor._opened = True
    restored: list[str] = []
    recovered = asyncio.Event()
    sessions = []
    for name in ("one", "two"):
        session = PluginSession(
            supervisor,
            tmp_path / name,
            grants=CapabilitySet.from_ids("storage.kv"),
            config=None,
            capability_handler=no_capabilities,
        )
        session.established = True
        session.client = _AbruptCloseClient()  # type: ignore[assignment]
        supervisor._members[session.root] = session
        sessions.append(session)

        async def fake_initialize(s=session) -> None:
            restored.append(s.root.name)
            if len(restored) == 2 and runner.open_calls >= 1:
                recovered.set()

        monkeypatch.setattr(session, "initialize", fake_initialize)

    supervisor.watch()
    try:
        runner._closed.set()
        await asyncio.wait_for(recovered.wait(), timeout=5)
        assert supervisor._lifecycle_task is not None
        assert not supervisor._lifecycle_task.done()
    finally:
        for session in sessions:
            session.stopping = True
        for task in (supervisor._lifecycle_task, supervisor._health_task):
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *(t for t in (supervisor._lifecycle_task, supervisor._health_task) if t),
            return_exceptions=True,
        )
