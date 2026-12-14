from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Any

import pytest
from astrbot_sdk.capabilities import CapabilityGrant, CapabilitySet
from astrbot_sdk.errors import HostUnavailable
from astrbot_sdk.events import MessageEvent

from astrbot.core.star.sdk_bridge.convert import to_sdk_event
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
    supervisor: RunnerSupervisor,
    timeout: float = 10.0,
    old_client: Any = None,
) -> None:
    async with asyncio.timeout(timeout):
        while True:
            try:
                if supervisor.require_client() is not old_client:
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
from astrbot_sdk import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("wedge")
    async def wedge(self, event: MessageEvent):
        time.sleep(60)
        yield event.plain_result("unreachable")
""",
    )
    opened = asyncio.Event()
    supervisor = RunnerSupervisor(
        plugin_root,
        python_executable=Path(sys.executable),
        env={},
        grants=CapabilitySet.from_ids("storage.kv", "assets.transfer", "message.send"),
        config=None,
        capability_handler=no_capabilities,
        logger=logging.getLogger(__name__),
        on_circuit_open=opened.set,
        timing=SupervisorTiming(
            max_crashes=2,
            base_backoff=0.05,
            ping_interval=0.1,
            ping_timeout=0.2,
            ping_max_misses=2,
        ),
    )
    try:
        await supervisor.start()
        first = supervisor.require_client()
        wedged = asyncio.create_task(anext(first.invoke("wedge", make_event())))
        try:
            await wait_for_client(supervisor, timeout=20, old_client=first)
        finally:
            wedged.cancel()
            await asyncio.gather(wedged, return_exceptions=True)
        replacement = supervisor.require_client()
        assert supervisor.restart_count == 1
        assert supervisor.last_error["code"] == "heartbeat_timeout"
        assert supervisor.missed_heartbeats == 0
        assert await replacement.ping()
        replacement.kill_process()
        await asyncio.wait_for(opened.wait(), timeout=15)
        assert supervisor.failed and supervisor.next_retry_at is None
        with pytest.raises(CircuitOpenError):
            supervisor.require_client()
    finally:
        await supervisor.stop()
