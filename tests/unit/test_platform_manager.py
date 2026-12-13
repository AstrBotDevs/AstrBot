import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.platform import manager as platform_manager
from astrbot.core.platform.manager import PlatformManager, PlatformTasks


@pytest.fixture
def manager():
    return PlatformManager({"platform": [], "platform_settings": {}}, asyncio.Queue())


async def wait_for_cleanup(cleanup):
    try:
        await cleanup.wait()
    finally:
        await cleanup.wait()


@pytest.mark.asyncio
async def test_stop_platform_task_times_out_during_cleanup(
    manager, monkeypatch, caplog
):
    timeout = 0.05
    monkeypatch.setattr(platform_manager.logger, "propagate", True)
    cleanup = asyncio.Event()

    run_task = asyncio.create_task(wait_for_cleanup(cleanup), name="platform_test")
    wrapper = asyncio.create_task(manager._task_wrapper(run_task))
    manager._platform_tasks["client"] = PlatformTasks(run=run_task, wrapper=wrapper)
    await asyncio.sleep(0)

    async def stop_platform():
        loop = asyncio.get_running_loop()
        started = loop.time()
        await manager._stop_platform_task("client", timeout)
        assert (
            loop.time() - started
            >= timeout - time.get_clock_info("monotonic").resolution
        )

    stop = asyncio.create_task(stop_platform())
    try:
        _, pending = await asyncio.wait({stop}, timeout=5)
        assert not pending, "Platform shutdown is still waiting for adapter cleanup"
        await stop
        assert run_task.cancelling()
        assert not run_task.done()
        assert "Stopping platform task platform_test timed out" in caplog.text
    finally:
        cleanup.set()
        await asyncio.gather(stop, run_task, wrapper, return_exceptions=True)


@pytest.mark.asyncio
async def test_terminate_times_out_during_adapter_hook(manager, monkeypatch, caplog):
    monkeypatch.setattr(platform_manager, "PLATFORM_SHUTDOWN_TIMEOUT", 0.05)
    monkeypatch.setattr(platform_manager.logger, "propagate", True)
    cleanup = asyncio.Event()
    hook_started = asyncio.get_running_loop().create_future()

    async def terminate():
        hook_started.set_result(asyncio.current_task())
        await wait_for_cleanup(cleanup)

    adapter = SimpleNamespace(
        client_self_id="client", config={"id": "test"}, terminate=terminate
    )
    manager.platform_insts.append(adapter)
    manager._inst_map["test"] = {"inst": adapter, "client_id": "client"}
    run_task = asyncio.create_task(cleanup.wait())
    wrapper = asyncio.create_task(manager._task_wrapper(run_task))
    manager._platform_tasks["client"] = PlatformTasks(run=run_task, wrapper=wrapper)

    stop = asyncio.create_task(manager.terminate())
    try:
        _, pending = await asyncio.wait({stop}, timeout=5)
        assert not pending, "Platform shutdown is still waiting for the terminate hook"
        await stop
        assert hook_started.result().cancelling()
        assert run_task.cancelled()
        assert "Terminating platform adapter test timed out" in caplog.text
    finally:
        cleanup.set()
        await asyncio.gather(stop, run_task, wrapper, return_exceptions=True)
        if hook_started.done():
            await asyncio.gather(hook_started.result(), return_exceptions=True)


@pytest.mark.asyncio
async def test_reload_waits_for_previous_adapter_cleanup(manager, monkeypatch):
    monkeypatch.setattr(platform_manager, "PLATFORM_SHUTDOWN_TIMEOUT", 0.01)
    cleanup = asyncio.Event()
    config = {"id": "test", "enable": True}
    adapter = SimpleNamespace(client_self_id="client", config=config)
    manager.platform_insts.append(adapter)
    manager.platforms_config.append(config)
    manager._inst_map["test"] = {"inst": adapter, "client_id": "client"}
    load_platform = AsyncMock()
    monkeypatch.setattr(manager, "load_platform", load_platform)

    run_task = asyncio.create_task(wait_for_cleanup(cleanup))
    wrapper = asyncio.create_task(manager._task_wrapper(run_task))
    manager._platform_tasks["client"] = PlatformTasks(run=run_task, wrapper=wrapper)
    await asyncio.sleep(0)

    reload_task = asyncio.create_task(manager.reload(config))
    try:
        _, pending = await asyncio.wait({reload_task}, timeout=0.1)
        assert pending
        load_platform.assert_not_awaited()
    finally:
        cleanup.set()
        await asyncio.gather(reload_task, run_task, wrapper, return_exceptions=True)
    await reload_task
    load_platform.assert_awaited_once_with(config)
