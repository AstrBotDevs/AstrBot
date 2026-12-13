import asyncio
from unittest.mock import AsyncMock

import pytest
from astrbot_sdk.errors import Conflict
from astrbot_sdk.events import UMO, MessageType

from astrbot.core.star.sdk_bridge.services.sessions import (
    SessionWaitService,
    _session_wait_interceptor,
)
from tests.unit.sdk_runtime import core_event

KEY = "webchat:FriendMessage:user-1"
PAYLOAD = {
    "waiter_id": "w1",
    "key": KEY,
    "umo": UMO(
        platform_id="webchat", message_type=MessageType.PRIVATE, session_id="user-1"
    ),
    "timeout": 30,
    "umo_scoped": True,
}


@pytest.fixture
def waiter():
    client = AsyncMock()
    service = SessionWaitService("a", lambda: client)
    yield service, client
    service.close()


@pytest.mark.asyncio
async def test_only_owner_can_replace_or_rearm(waiter):
    service, client = waiter
    other = SessionWaitService("b", AsyncMock)
    await service.handle("register", PAYLOAD)
    with pytest.raises(Conflict):
        await other.handle("register", {**PAYLOAD, "waiter_id": "w2"})
    with pytest.raises(Conflict):
        await other.handle("rearm", {"waiter_id": "w1", "timeout": 5})
    await service.handle("register", {**PAYLOAD, "waiter_id": "w2"})
    client.session_timeout.assert_awaited_once_with("w1")
    service.close()
    try:
        await other.handle("register", PAYLOAD)
    finally:
        other.close()


@pytest.mark.asyncio
async def test_rearmed_deadline_notifies_runner_and_releases_key(waiter):
    service, client = waiter
    expired = asyncio.Event()
    client.session_timeout.side_effect = lambda waiter_id: expired.set()
    await service.handle("register", PAYLOAD)
    await service.handle("rearm", {"waiter_id": "w1", "timeout": 0.01})
    await asyncio.wait_for(expired.wait(), timeout=2)
    await service.handle("register", {**PAYLOAD, "waiter_id": "w2"})
    client.session_timeout.assert_awaited_once_with("w1")


@pytest.mark.asyncio
async def test_interceptor_stops_only_matching_session(waiter):
    service, client = waiter
    client.session_consider.return_value = {
        "matches": [{"waiter_id": "w1", "key": KEY}]
    }
    await service.handle("register", PAYLOAD)
    other = core_event()
    other.unified_msg_origin = "webchat:GroupMessage:group-9"
    await _session_wait_interceptor(other)
    assert not other.is_stopped()
    client.session_consider.assert_not_awaited()
    event = core_event()
    await _session_wait_interceptor(event)
    assert event.is_stopped()
    assert client.session_matched.await_args.args[0] == "w1"
