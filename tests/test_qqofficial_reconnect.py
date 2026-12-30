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


@pytest.mark.asyncio
async def test_qq_websocket_outage_and_resume(adapter, monkeypatch):
    """Keep one outage visible across failed reconnects until the gateway resumes."""
    client = adapter.client
    adapter.status = PlatformStatus.RUNNING
    client._connection = qq.ConnectionSession(
        max_async=2,
        connect=client.bot_connect,
        dispatch=client.ws_dispatch,
        loop=asyncio.get_running_loop(),
        api=client.api,
    )
    requeue = MagicMock(wraps=client._connection.add)
    monkeypatch.setattr(client._connection, "add", requeue)
    monkeypatch.setattr(
        qq.ManagedBotWebSocket, "ws_connect", AsyncMock(side_effect=TimeoutError)
    )
    sessions = [{"shards": {"shard_id": i, "shard_count": 2}} for i in range(2)]
    for session in [*sessions, sessions[0]]:
        await client.bot_connect(session)
    assert adapter.status == PlatformStatus.ERROR
    assert len(adapter.errors) == 1
    assert requeue.call_count == 3

    for index, session in enumerate(sessions):
        ws = qq.ManagedBotWebSocket(session, client._connection, client)
        monkeypatch.setattr(ws, "_send_heart", AsyncMock())
        if index == 0:
            await ws.on_message(None, '{"op":0,"t":"RESUMED","s":1,"d":{}}')
        else:
            await ws.on_message(
                None,
                '{"op":0,"t":"READY","s":1,"d":{"version":1,"session_id":"test",'
                '"shard":[1,2],"user":{"username":"test"}}}',
            )
        await asyncio.sleep(0)
        if index == 0:
            assert adapter.status == PlatformStatus.ERROR
    assert adapter.status == PlatformStatus.RUNNING
    assert adapter.last_error is None


@pytest.mark.asyncio
async def test_qq_stale_socket_exit_after_recovery(adapter, monkeypatch):
    """An old connection can finish closing after its replacement is ready."""
    client = adapter.client
    client._connection = qq.ConnectionSession(
        max_async=1, connect=client.bot_connect, dispatch=client.ws_dispatch,
        loop=asyncio.get_running_loop(), api=client.api,
    )
    session = {"shards": {"shard_id": 0, "shard_count": 1}}
    adapter.record_error("unrelated")
    monkeypatch.setattr(qq.ManagedBotWebSocket, "ws_connect", AsyncMock(side_effect=TimeoutError))
    await client.bot_connect(session)
    assert len(adapter.errors) == 2
    assert "WebSocket" in adapter.last_error.message
    connected = asyncio.Event()
    release = asyncio.Event()

    async def connect(ws):
        if not connected.is_set():
            connected.set()
            await release.wait()
        else:
            await ws.on_message(None, '{"op":0,"t":"RESUMED","s":1,"d":{}}')
            await asyncio.Event().wait()

    monkeypatch.setattr(qq.ManagedBotWebSocket, "_send_heart", AsyncMock())
    monkeypatch.setattr(qq.ManagedBotWebSocket, "ws_connect", connect)
    old = asyncio.create_task(client.bot_connect(session))
    await asyncio.wait_for(connected.wait(), timeout=1)
    current = asyncio.create_task(client.bot_connect(session))
    try:
        await asyncio.sleep(0)
        release.set()
        await old
        assert [error.message for error in adapter.errors] == ["unrelated"]
        assert adapter.status == PlatformStatus.ERROR
    finally:
        current.cancel()
        await asyncio.gather(current, return_exceptions=True)
