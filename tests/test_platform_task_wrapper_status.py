"""Tests for PlatformManager._task_wrapper terminal status handling."""

from __future__ import annotations

import asyncio
from asyncio import Queue

from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.platform import Platform, PlatformStatus
from astrbot.core.platform.platform_metadata import PlatformMetadata


class _StubPlatform(Platform):
    def __init__(
        self,
        fail: bool = False,
        record_error_then_return: bool = False,
        webhook: bool = False,
    ) -> None:
        config = {"id": "stub"}
        if webhook:
            config.update({"unified_webhook_mode": True, "webhook_uuid": "stub-uuid"})
        super().__init__(config, Queue())
        self._fail = fail
        self._record_error_then_return = record_error_then_return

    async def run(self) -> None:
        if self._fail:
            raise RuntimeError("boom")
        if self._record_error_then_return:
            self.record_error("terminal failure")

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(name="stub", description="stub", id="stub")


def test_adapter_returning_normally_is_marked_stopped():
    # Regression for #12170: run() returning without error left the platform
    # status at RUNNING, so the dashboard showed a dead adapter as healthy.
    platform = _StubPlatform()

    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        task = asyncio.create_task(platform.run())
        await manager._task_wrapper(task, platform=platform)

    asyncio.run(main())
    assert platform.status == PlatformStatus.STOPPED


def test_adapter_raising_is_still_marked_error():
    platform = _StubPlatform(fail=True)

    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        task = asyncio.create_task(platform.run())
        await manager._task_wrapper(task, platform=platform)

    asyncio.run(main())
    assert platform.status == PlatformStatus.ERROR


def test_recorded_error_is_not_overwritten_by_stopped():
    # Adapters such as Telegram record a terminal error and then return
    # normally; the dashboard must keep showing ERROR, not STOPPED.
    platform = _StubPlatform(record_error_then_return=True)

    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        task = asyncio.create_task(platform.run())
        await manager._task_wrapper(task, platform=platform)

    asyncio.run(main())
    assert platform.status == PlatformStatus.ERROR


def test_webhook_adapter_returning_stays_running():
    # Lark in webhook mode returns from run() while unified webhook
    # callbacks keep being routed to it, so it is still running.
    platform = _StubPlatform(webhook=True)

    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        task = asyncio.create_task(platform.run())
        await manager._task_wrapper(task, platform=platform)

    asyncio.run(main())
    assert platform.status == PlatformStatus.RUNNING


def test_recorded_error_survives_start_platform_task():
    # _start_platform_task schedules run() before the wrapper, so an adapter
    # that records an error and returns immediately does so before the
    # wrapper first runs; the wrapper must not overwrite ERROR with RUNNING
    # (which the terminal-status branch would then turn into STOPPED).
    platform = _StubPlatform(record_error_then_return=True)

    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        manager._platform_tasks = {}
        manager._start_platform_task("stub", platform)
        tasks = manager._platform_tasks[platform.client_self_id]
        await asyncio.gather(tasks.run, tasks.wrapper)

    asyncio.run(main())
    assert platform.status == PlatformStatus.ERROR


def test_recorded_error_survives_start_platform_task_webhook():
    # Same startup race in unified webhook mode: ERROR must not be
    # overwritten and then kept as RUNNING by the webhook guard.
    platform = _StubPlatform(record_error_then_return=True, webhook=True)

    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        manager._platform_tasks = {}
        manager._start_platform_task("stub", platform)
        tasks = manager._platform_tasks[platform.client_self_id]
        await asyncio.gather(tasks.run, tasks.wrapper)

    asyncio.run(main())
    assert platform.status == PlatformStatus.ERROR
