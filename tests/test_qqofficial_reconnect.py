import asyncio
from unittest.mock import AsyncMock, MagicMock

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
async def test_qq_login_recovers_after_transient_and_empty_responses(
    adapter, monkeypatch
):
    user = {"id": "123", "username": "test"}
    gateway = {"session_start_limit": {"max_concurrency": 1}}
    client = adapter.client
    monkeypatch.setattr(qq, "LOGIN_RETRY_DELAY", 0)
    monkeypatch.setattr(
        client.http,
        "login",
        AsyncMock(
            side_effect=[
                aiohttp.ClientConnectionError("DNS failure"),
                TimeoutError(),
                None,
                user,
                user,
            ]
        ),
    )
    monkeypatch.setattr(
        client.api, "get_ws_url", AsyncMock(side_effect=[None, gateway])
    )

    async def ready(_token):
        assert client.robot.id == 123
        assert adapter.status == PlatformStatus.ERROR
        assert len(adapter.errors) == 1
        await client.on_ready()

    monkeypatch.setattr(client, "_bot_init", ready)
    await asyncio.wait_for(adapter.run(), timeout=1)

    assert adapter.status == PlatformStatus.RUNNING
    assert adapter.last_error is None


@pytest.mark.asyncio
async def test_qq_login_propagates_non_retryable_errors(adapter, monkeypatch):
    for exc in (
        RuntimeError("Invalid appid or secret"),
        aiohttp.ClientSSLError(MagicMock(), OSError("cert verify failed")),
    ):
        monkeypatch.setattr(adapter.client, "start", AsyncMock(side_effect=exc))
        with pytest.raises(type(exc)):
            await asyncio.wait_for(adapter.run(), timeout=1)


@pytest.mark.asyncio
async def test_qq_terminate_interrupts_login_retry(adapter, monkeypatch):
    attempted = asyncio.Event()

    async def start(**_kwargs):
        attempted.set()
        raise TimeoutError

    monkeypatch.setattr(adapter.client, "start", start)
    task = asyncio.create_task(adapter.run())
    await asyncio.wait_for(attempted.wait(), timeout=1)
    await adapter.terminate()
    await asyncio.wait_for(task, timeout=1)
