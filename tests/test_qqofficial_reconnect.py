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
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from qqbot import EventType, TransportError, WebSocketOptions

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"op": 10, "d": {"heartbeat_interval": 60000}})
        login = await ws.receive_json()
        assert login["op"] == 2
        assert login["d"]["intents"] == int(adapter.intents)
        assert adapter.status == PlatformStatus.ERROR
        assert len(adapter.errors) == 1
        await ws.send_json(
            {
                "op": 0,
                "t": "READY",
                "s": 1,
                "d": {"session_id": "s", "user": {"id": "123"}},
            }
        )
        await ws.receive()
        return ws

    app = web.Application()
    app.router.add_get("/", socket)
    async with TestServer(app) as server:
        await adapter.client.close()
        client = qq.QQOfficialClient(
            "123", "dummy", adapter, base_url=str(server.make_url("/"))
        )
        adapter.client = client
        gateway = {"url": str(server.make_url("/").with_scheme("ws"))}
        monkeypatch.setattr(
            client.gateway,
            "bot",
            AsyncMock(
                side_effect=[
                    TransportError("DNS failure"),
                    TransportError("Timeout"),
                    {},
                    gateway,
                ]
            ),
        )
        monkeypatch.setattr(client, "get_access_token", AsyncMock(return_value="token"))
        monkeypatch.setattr(
            qq,
            "WebSocketOptions",
            lambda **kw: WebSocketOptions(initial_backoff=0.01, **kw),
        )

        @client.on(EventType.READY)
        async def ready(event):
            assert event.raw_data["user"]["id"] == "123"
            client.stop()

        await asyncio.wait_for(adapter.run(), timeout=2)
        await adapter.terminate()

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

    from qqbot import TransportError

    async def discover():
        attempted.set()
        raise TransportError("unavailable")

    monkeypatch.setattr(adapter.client.gateway, "bot", discover)
    task = asyncio.create_task(adapter.run())
    await asyncio.wait_for(attempted.wait(), timeout=1)
    await adapter.terminate()
    await asyncio.wait_for(task, timeout=1)
