import asyncio
from unittest.mock import AsyncMock

import pytest

from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.platform import Platform, PlatformStatus
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.lark.lark_adapter import LarkPlatformAdapter


class _ReturningPlatform(Platform):
    async def run(self) -> None:
        return None

    def meta(self) -> PlatformMetadata:
        return PlatformMetadata(name="fake", description="fake", id="fake-id")


class _FailingLoginPlatform(_ReturningPlatform):
    async def run(self) -> None:
        self.record_error("login denied")


@pytest.mark.asyncio
async def test_clean_run_exit_marks_platform_stopped(astrbot_config):
    manager = PlatformManager(astrbot_config, asyncio.Queue())
    platform = _ReturningPlatform({"id": "fake-id"}, asyncio.Queue())

    await manager._task_wrapper(asyncio.create_task(platform.run()), platform)

    assert platform.status == PlatformStatus.STOPPED
    assert platform.get_stats()["status"] == "stopped"


@pytest.mark.asyncio
async def test_run_exit_keeps_error_recorded_by_adapter(astrbot_config):
    manager = PlatformManager(astrbot_config, asyncio.Queue())
    platform = _FailingLoginPlatform({"id": "fake-id"}, asyncio.Queue())

    await manager._task_wrapper(asyncio.create_task(platform.run()), platform)

    assert platform.get_stats()["status"] == "error"


@pytest.mark.asyncio
async def test_lark_webhook_adapter_stays_running_until_terminated(astrbot_config):
    manager = PlatformManager(astrbot_config, asyncio.Queue())
    lark = LarkPlatformAdapter(
        {
            "id": "lark-test",
            "app_id": "cli_test",
            "app_secret": "secret",
            "lark_connection_mode": "webhook",
            "webhook_uuid": "uuid",
        },
        {},
        asyncio.Queue(),
    )
    lark._refresh_bot_info = AsyncMock()
    wrapper = asyncio.create_task(
        manager._task_wrapper(asyncio.create_task(lark.run()), lark)
    )

    await asyncio.sleep(0.05)
    assert lark.get_stats()["status"] == "running"

    await lark.terminate()
    await asyncio.wait_for(wrapper, 1)
    assert lark.get_stats()["status"] == "stopped"
