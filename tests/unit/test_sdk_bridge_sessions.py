import asyncio
from unittest.mock import AsyncMock

import pytest
from astrbot_sdk.errors import CapabilityDenied, Conflict
from astrbot_sdk.events import UMO, MessageType

from astrbot.core.message.components import Image
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.star.sdk_bridge.services.assets import (
    AssetStore,
    AssetTransferService,
)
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
def waiter(tmp_path):
    client = AsyncMock()
    service = SessionWaitService("a", lambda: client, AssetStore(tmp_path, "a"), {})
    yield service, client
    service.close()


@pytest.mark.asyncio
async def test_only_owner_can_replace_or_rearm(waiter, tmp_path):
    service, client = waiter
    other = SessionWaitService("b", AsyncMock, AssetStore(tmp_path, "b"), {})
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


@pytest.mark.asyncio
async def test_only_matched_media_outlives_follow_up_until_parent_finishes(tmp_path):
    client = AsyncMock()
    assets = AssetStore(tmp_path / "assets", "a")
    parent = core_event()
    sources = {"live": parent}
    service = SessionWaitService("a", lambda: client, assets, sources)
    transfer = AssetTransferService(assets, sources)
    image = tmp_path / "photo.png"
    image.write_bytes(b"abc")
    try:
        with event_context(parent):
            await service.handle("register", {**PAYLOAD, "media_source_token": "live"})
            client.session_consider.return_value = {"matches": []}
            ignored = core_event("", Image.fromFileSystem(image))
            with event_context(ignored):
                await _session_wait_interceptor(ignored)
                assert not ignored.is_stopped()
                assert not ignored._temporary_local_files
                ref = client.session_consider.await_args.args[0].message.chain[0].source
                with assets.call_scope(parent), pytest.raises(CapabilityDenied):
                    assets.resolve(ref)
            client.session_matched.assert_not_awaited()
            client.session_consider.return_value = {
                "matches": [{"waiter_id": "w1", "key": KEY}]
            }
            follow_up = core_event("", Image.fromFileSystem(image))
            follow_up.track_temporary_local_file(str(image))
            with event_context(follow_up):
                await _session_wait_interceptor(follow_up)
                assert follow_up.is_stopped()
            asset = client.session_matched.await_args.args[1].message.chain[0].source
            assert asset == client.session_consider.await_args.args[0].message.chain[0].source
            payload = {"asset_id": asset.id, "offset": 0, "length": 3}
            assert (await transfer.handle("read", payload))["data"] == "YWJj"
        assert not image.exists()
        with pytest.raises(CapabilityDenied):
            await transfer.handle("read", payload)
    finally:
        service.close()
