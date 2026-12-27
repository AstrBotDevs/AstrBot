import asyncio
import json
from types import SimpleNamespace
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


class _FakeConnection:
    def __init__(self) -> None:
        self.parser = {}
        self.sessions = []

    def add(self, session) -> None:
        self.sessions.append(session)


class _FakeWebSocket:
    def __init__(self) -> None:
        self.closed = False
        self.close = AsyncMock()


def _make_websocket(adapter):
    token = SimpleNamespace(
        access_token="token",
        check_token=AsyncMock(),
        get_string=lambda: "token",
    )
    session = {
        "session_id": "old-session",
        "last_seq": 42,
        "intent": 1,
        "token": token,
        "url": "wss://example.invalid",
        "shards": {"shard_id": 0, "shard_count": 1},
    }
    connection = _FakeConnection()
    websocket = qq.ManagedBotWebSocket(session, connection, adapter.client)
    return websocket, session, connection


@pytest.mark.asyncio
async def test_qq_invalid_session_reconnects_with_identify(adapter):
    websocket, session, connection = _make_websocket(adapter)
    ws = _FakeWebSocket()

    async def close_while_not_requeued():
        assert connection.sessions == []

    ws.close = AsyncMock(side_effect=close_while_not_requeued)
    await websocket.on_message(ws, json.dumps({"op": 9}))

    assert websocket._can_reconnect is False
    assert session["session_id"] == ""
    assert session["last_seq"] == 0
    assert connection.sessions == [session]
    ws.close.assert_awaited_once()

    websocket.send_msg = AsyncMock()
    await websocket.on_connected(_FakeWebSocket())
    payload = json.loads(websocket.send_msg.await_args.args[0])
    assert payload["op"] == websocket.WS_IDENTITY


@pytest.mark.asyncio
async def test_qq_invalid_session_requeues_only_once(adapter):
    websocket, session, connection = _make_websocket(adapter)

    await websocket.on_message(_FakeWebSocket(), json.dumps({"op": 9}))
    await websocket.on_error(RuntimeError("socket failed"))
    await websocket.on_closed(1006, "connection lost")

    assert connection.sessions == [session]


@pytest.mark.asyncio
async def test_qq_error_with_resume_disabled_clears_session(adapter):
    websocket, session, connection = _make_websocket(adapter)
    websocket._can_reconnect = False

    await websocket.on_error(RuntimeError("boom"))

    assert session["session_id"] == ""
    assert session["last_seq"] == 0
    assert connection.sessions == [session]


@pytest.mark.asyncio
async def test_qq_invalid_session_skips_requeue_during_shutdown(adapter):
    websocket, session, connection = _make_websocket(adapter)
    adapter.client.shutdown_event.set()
    ws = _FakeWebSocket()

    await websocket.on_message(ws, json.dumps({"op": 9}))

    assert connection.sessions == []
    ws.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_qq_normal_close_preserves_session_for_resume(adapter):
    websocket, session, connection = _make_websocket(adapter)

    await websocket.on_closed(1006, "connection lost")

    assert session["session_id"] == "old-session"
    assert session["last_seq"] == 42
    assert connection.sessions == [session]


@pytest.mark.asyncio
async def test_qq_normal_error_preserves_session_for_resume(adapter):
    websocket, session, connection = _make_websocket(adapter)

    await websocket.on_error(RuntimeError("transient failure"))

    assert session["session_id"] == "old-session"
    assert session["last_seq"] == 42
    assert connection.sessions == [session]


@pytest.mark.asyncio
async def test_qq_auth_failure_close_resets_token(adapter):
    websocket, session, connection = _make_websocket(adapter)

    await websocket.on_closed(4004, "authentication failed")

    assert session["token"].access_token is None
    assert connection.sessions == [session]


@pytest.mark.asyncio
async def test_qq_invalid_session_requeues_when_close_fails(adapter):
    websocket, session, connection = _make_websocket(adapter)
    ws = _FakeWebSocket()
    ws.close = AsyncMock(side_effect=RuntimeError("close failed"))

    with pytest.raises(RuntimeError, match="close failed"):
        await websocket.on_message(ws, json.dumps({"op": 9}))

    assert session["session_id"] == ""
    assert connection.sessions == [session]
    await websocket.on_error(RuntimeError("close failed"))
    assert connection.sessions == [session]


@pytest.mark.asyncio
async def test_qq_requeued_socket_ignores_late_callbacks(adapter):
    websocket, session, connection = _make_websocket(adapter)
    await websocket.on_message(_FakeWebSocket(), json.dumps({"op": 9}))
    session["session_id"] = "new-session"
    session["last_seq"] = 7

    await websocket.on_closed(1006, "late close")
    await websocket.on_error(RuntimeError("late error"))

    assert session["session_id"] == "new-session"
    assert session["last_seq"] == 7
    assert connection.sessions == [session]
