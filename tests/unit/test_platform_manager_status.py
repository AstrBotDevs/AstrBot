import asyncio

import pytest

from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.platform import Platform, PlatformStatus
from astrbot.core.platform.platform_metadata import PlatformMetadata


class _ReturningPlatform(Platform):
    async def run(self) -> None:
        return None

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(name="fake", description="fake", id="fake-id")


@pytest.mark.asyncio
async def test_clean_run_exit_marks_platform_stopped(astrbot_config):
    manager = PlatformManager(astrbot_config, asyncio.Queue())
    platform = _ReturningPlatform({"id": "fake-id"}, asyncio.Queue())

    await manager._task_wrapper(asyncio.create_task(platform.run()), platform)

    assert platform.status == PlatformStatus.STOPPED
    assert platform.get_stats()["status"] == "stopped"
