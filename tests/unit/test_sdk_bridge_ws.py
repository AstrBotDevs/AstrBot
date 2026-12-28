"""External plugin Runners over WebSocket: token routing and redial restart."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import websockets
from astrbot_plugin.capabilities import CapabilitySet
from astrbot_plugin.runtime.env import runner_env
from astrbot_plugin.runtime.ws_runner import RUNNER_TOKEN_ENV

from astrbot.core.star.sdk_bridge.runners import ExternalRunner
from astrbot.core.star.sdk_bridge.session import PluginSession
from astrbot.core.star.sdk_bridge.supervisor import (
    RunnerSupervisor,
    SupervisorTiming,
)
from astrbot.core.star.sdk_bridge.ws_listener import ExternalRunnerListener
from tests.unit.sdk_runtime import write_sdk_plugin
from tests.unit.test_sdk_bridge_supervisor import (
    make_event,
    no_capabilities,
    wait_for_client,
)


async def spawn_ws_runner(plugin_root: Path, url: str, token: str):
    """Spawn one SDK Runner process dialed into the test listener."""
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "astrbot_plugin.runtime",
        "--ws",
        url,
        "--plugin-root",
        str(plugin_root),
        env=runner_env({RUNNER_TOKEN_ENV: token}),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )


@pytest.mark.asyncio
async def test_listener_routes_connections_by_token(unused_tcp_port: int) -> None:
    listener = ExternalRunnerListener("127.0.0.1", unused_tcp_port)
    await asyncio.gather(listener.start(), listener.start())
    url = f"ws://127.0.0.1:{listener.port}"
    try:
        claims_a = listener.register("token-a")
        with pytest.raises(ValueError, match="duplicate"):
            listener.register("token-a")

        # A registered token connects and lands in its own claim queue.
        async with websockets.connect(
            url,
            additional_headers={"Authorization": "Bearer token-a"},
            proxy=None,
        ):
            transport = await asyncio.wait_for(claims_a.get(), timeout=5)
            assert not transport.closed
        # The owner observes the peer's close without running a read loop.
        await asyncio.wait_for(transport.wait_closed(), timeout=5)
        assert transport.closed

        # Cancelling a slot also releases sockets queued before the first claim.
        async with websockets.connect(
            url,
            additional_headers={"Authorization": "Bearer token-a"},
            proxy=None,
        ) as pending:
            await listener.unregister("token-a")
            await asyncio.wait_for(pending.wait_closed(), timeout=5)

        # After unregister the same token is rejected again.
        with pytest.raises(websockets.exceptions.InvalidStatus) as exc_info:
            async with websockets.connect(
                url,
                additional_headers={"Authorization": "Bearer token-a"},
                proxy=None,
            ):
                pass
        assert exc_info.value.response.status_code == 401
    finally:
        await listener.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("offline", [True, False])
async def test_cancelling_initial_handshake_releases_external_connection(
    offline, monkeypatch
) -> None:
    """Both an offline slot and an unresponsive peer must stop promptly."""
    listener = ExternalRunnerListener("127.0.0.1", 0)
    ready = asyncio.Event()
    start = listener.start

    async def bind():
        await start()
        ready.set()

    monkeypatch.setattr(listener, "start", bind)
    listeners = {("127.0.0.1", 0): listener}
    session = PluginSession(
        RunnerSupervisor(ExternalRunner(listeners, "127.0.0.1:0", "pending")),
        Path("pending"),
        grants=CapabilitySet(),
        config=None,
        capability_handler=no_capabilities,
    )
    startup = asyncio.create_task(session.start())
    try:
        await asyncio.wait_for(ready.wait(), timeout=5)
        assert session.state(ready=False, published=False) == "waiting_connection"
        if offline:
            await asyncio.wait_for(session.stop(), timeout=5)
            with pytest.raises(asyncio.CancelledError):
                await startup
            return
        async with websockets.connect(
            f"ws://127.0.0.1:{listener.port}",
            additional_headers={"Authorization": "Bearer pending"},
            proxy=None,
        ) as runner:
            await asyncio.wait_for(runner.recv(), timeout=5)
            assert session.state(ready=False, published=False) == "starting"
            startup.cancel()
            with pytest.raises(asyncio.CancelledError):
                await startup
            await asyncio.wait_for(session.stop(), timeout=5)
            await asyncio.wait_for(runner.wait_closed(), timeout=5)
    finally:
        startup.cancel()
        await asyncio.gather(startup, return_exceptions=True)
        await session.stop()
        assert not listeners
        await listener.stop()


@pytest.mark.asyncio
async def test_external_supervisor_waits_for_redial(tmp_path: Path) -> None:
    plugin_root = tmp_path / "ext_sdk"
    write_sdk_plugin(
        plugin_root,
        """
from astrbot_plugin import MessageEvent, Star, on


class TestPlugin(Star):
    @on.command("ok")
    async def ok(self, event: MessageEvent):
        yield event.plain_result(self.config["greeting"])
""",
    )
    listener = ExternalRunnerListener("127.0.0.1", 0)
    await listener.start()
    url = f"ws://127.0.0.1:{listener.port}"
    listeners = {("127.0.0.1", 0): listener}
    session = PluginSession(
        RunnerSupervisor(
            ExternalRunner(listeners, "127.0.0.1:0", "token-1"),
            timing=SupervisorTiming(base_backoff=0.05, max_backoff=0.1),
        ),
        plugin_root,
        grants=CapabilitySet.from_ids("storage.kv", "assets.transfer", "message.send"),
        config={"greeting": "fine"},
        capability_handler=no_capabilities,
    )
    startup = asyncio.create_task(session.start())
    process = await spawn_ws_runner(plugin_root, url, "token-1")
    try:
        await asyncio.wait_for(startup, timeout=10)
        first_client = session.require_client()
        await session.reconfigure({"greeting": "updated"})
        # The runner dies; instead of respawning, the supervisor backs off
        # and waits for the operator's runner to dial back in.
        process.terminate()
        await asyncio.wait_for(process.wait(), timeout=10)
        process = await spawn_ws_runner(plugin_root, url, "token-1")
        await wait_for_client(session, old_client=first_client)
        restarted = session.require_client()
        assert restarted is not first_client
        assert session.restart_count == 1
        assert session.supervisor.last_exit_code is None
        results = [r async for r in restarted.invoke("ok", make_event())]
        assert [r.message.text for r in results if r is not None] == ["updated"]
    finally:
        await session.stop()
        assert not listeners
        await listener.stop()
        if process.returncode is None:
            process.terminate()
            await process.wait()
