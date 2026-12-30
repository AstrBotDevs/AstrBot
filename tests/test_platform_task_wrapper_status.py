"""Tests for PlatformManager._task_wrapper terminal status handling."""

from __future__ import annotations

import asyncio
from asyncio import Queue

from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.platform import Platform, PlatformStatus
from astrbot.core.platform.platform_metadata import PlatformMetadata


class _StubPlatform(Platform):
    def __init__(self, fail: bool = False) -> None:
        super().__init__({"id": "stub"}, Queue())
        self._fail = fail

    async def run(self) -> None:
        if self._fail:
            raise RuntimeError("boom")

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(name="stub", description="stub", id="stub")


def _run_wrapper(platform: _StubPlatform) -> None:
    async def main() -> None:
        manager = PlatformManager.__new__(PlatformManager)
        task = asyncio.create_task(platform.run())
        await manager._task_wrapper(task, platform=platform)

    asyncio.run(main())


def test_adapter_returning_normally_is_marked_stopped():
    # Regression for #12170: run() returning without error left the platform
    # status at RUNNING, so the dashboard showed a dead adapter as healthy.
    platform = _StubPlatform()
    _run_wrapper(platform)
    assert platform.status == PlatformStatus.STOPPED


def test_adapter_raising_is_still_marked_error():
    platform = _StubPlatform(fail=True)
    _run_wrapper(platform)
    assert platform.status == PlatformStatus.ERROR
