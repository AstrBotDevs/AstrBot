import asyncio
from unittest.mock import AsyncMock

import aiohttp
import botpy.errors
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
@pytest.mark.parametrize(
    "errors",
    [
        (aiohttp.ClientConnectionError("DNS failure"), TimeoutError()),
        (
            aiohttp.ClientPayloadError("Incomplete response"),
            botpy.errors.ServerError("503"),
        ),
    ],
    ids=["connection-timeout", "payload-server"],
)
async def test_qq_login_recovers_after_network_outage(adapter, monkeypatch, errors):
    attempts = 0

    async def start(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= len(errors):
            raise errors[attempts - 1]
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
@pytest.mark.parametrize("empty_endpoint", ["/users/@me", "/gateway/bot"])
async def test_qq_login_retries_missing_response(adapter, monkeypatch, empty_endpoint):
    user = {"id": "123", "username": "test"}
    gateway = {"session_start_limit": {"max_concurrency": 1}}
    client = adapter.client
    monkeypatch.setattr(qq, "LOGIN_RETRY_DELAY", 0)
    login = AsyncMock(return_value=user)
    get_ws_url = AsyncMock(return_value=gateway)
    if empty_endpoint == "/users/@me":
        login.side_effect = [None, user]
    else:
        get_ws_url.side_effect = [None, gateway]
    monkeypatch.setattr(client.http, "login", login)
    monkeypatch.setattr(client.api, "get_ws_url", get_ws_url)

    async def ready(token):
        assert client.robot.id == 123
        assert adapter.status == PlatformStatus.ERROR
        await client.on_ready()

    monkeypatch.setattr(client, "_bot_init", ready)
    await asyncio.wait_for(adapter.run(), timeout=1)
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
