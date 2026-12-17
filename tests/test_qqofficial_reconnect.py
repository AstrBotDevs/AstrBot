import asyncio

import aiohttp
import pytest
import pytest_asyncio

from astrbot.core.platform.platform import PlatformStatus
from astrbot.core.platform.sources.qqofficial import qqofficial_platform_adapter as qq


@pytest_asyncio.fixture
async def adapter(event_queue):
    return qq.QQOfficialPlatformAdapter(
        {
            "id": "qq-test",
            "appid": "123",
            "secret": "dummy",
            "enable_group_c2c": True,
            "enable_guild_direct_message": False,
        },
        {},
        event_queue,
    )


@pytest.mark.asyncio
async def test_qq_login_recovers_after_network_outage(adapter, monkeypatch):
    attempts = 0

    async def start(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise aiohttp.ClientConnectionError("Temporary failure in name resolution")
        if attempts == 2:
            raise TimeoutError
        assert adapter.status == PlatformStatus.ERROR
        assert len(adapter.errors) == 1
        await adapter.client.on_ready()

    monkeypatch.setattr(adapter.client, "start", start)
    monkeypatch.setattr(qq, "LOGIN_RETRY_DELAY", 0)
    await asyncio.wait_for(adapter.run(), timeout=1)

    assert attempts == 3
    assert adapter.status == PlatformStatus.RUNNING
    assert adapter.last_error is None


@pytest.mark.asyncio
async def test_qq_login_propagates_invalid_credentials(adapter, monkeypatch):
    async def start(**kwargs):
        raise RuntimeError("Invalid appid or secret")

    monkeypatch.setattr(adapter.client, "start", start)
    with pytest.raises(RuntimeError, match="Invalid appid or secret"):
        await asyncio.wait_for(adapter.run(), timeout=1)


@pytest.mark.asyncio
async def test_qq_terminate_interrupts_login_retry(adapter, monkeypatch):
    attempted = asyncio.Event()

    async def start(**kwargs):
        attempted.set()
        raise TimeoutError

    monkeypatch.setattr(adapter.client, "start", start)
    task = asyncio.create_task(adapter.run())
    await asyncio.wait_for(attempted.wait(), timeout=1)
    await adapter.terminate()
    await asyncio.wait_for(task, timeout=1)
