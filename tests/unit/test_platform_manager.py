import asyncio

import pytest

from astrbot.core.platform import manager as platform_manager
from astrbot.core.platform.manager import PlatformManager, PlatformTasks


@pytest.mark.asyncio
async def test_stop_platform_task_times_out_during_cleanup(monkeypatch, caplog):
    monkeypatch.setattr(
        platform_manager, "PLATFORM_TASK_STOP_TIMEOUT", 0.01, raising=False
    )
    monkeypatch.setattr(platform_manager.logger, "propagate", True)
    manager = PlatformManager(
        {"platform": [], "platform_settings": {}}, asyncio.Queue()
    )
    cleanup = asyncio.Event()

    async def run():
        try:
            await cleanup.wait()
        finally:
            await cleanup.wait()

    run_task = asyncio.create_task(run(), name="platform_test")
    wrapper = asyncio.create_task(manager._task_wrapper(run_task))
    manager._platform_tasks["client"] = PlatformTasks(run=run_task, wrapper=wrapper)
    await asyncio.sleep(0)

    stop = asyncio.create_task(manager._stop_platform_task("client"))
    try:
        _, pending = await asyncio.wait({stop}, timeout=1)
        assert not pending, "Platform shutdown is still waiting for adapter cleanup"
        await stop
        assert run_task.cancelling()
        assert not run_task.done()
        assert "Stopping platform task platform_test timed out" in caplog.text
    finally:
        cleanup.set()
        await asyncio.gather(stop, run_task, wrapper, return_exceptions=True)
