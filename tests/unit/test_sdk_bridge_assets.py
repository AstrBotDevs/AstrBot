import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot_sdk.errors import CapabilityDenied, InvalidRequest, RateLimited

from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.star.sdk_bridge.services.assets import (
    AssetStore,
    AssetTransferService,
)
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


def test_store_chunked_upload_lifecycle(tmp_path: Path, monkeypatch) -> None:
    store = AssetStore(tmp_path, "author/plugin")
    upload_id = store.begin_pending({"filename": "big.bin", "size": 11})
    store.append_pending(upload_id, 0, b"hello ")
    store.append_pending(upload_id, 1, b"world")
    asset = store.commit_pending(upload_id)
    assert asset.size == 11
    assert store.read(asset.id, 0, 11) == b"hello world"

    with pytest.raises(CapabilityDenied):
        AssetStore(tmp_path, "other/plugin").resolve(asset)
    with pytest.raises(InvalidRequest):
        bad = store.begin_pending({"size": 100})
        store.append_pending(bad, 0, b"short")
        store.commit_pending(bad)
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.assets._MAX_ASSET_BYTES", 4
    )
    with pytest.raises(RateLimited):
        store.put(b"large", filename=None, media_type=None)
    with pytest.raises(RateLimited):
        store.begin_pending({"size": 5})

    orphan = store.begin_pending({"size": 1})
    store.abort_pending(orphan)
    assert not list((tmp_path / "author_plugin" / "pending").glob("*"))


@pytest.mark.asyncio
async def test_asset_cleanup_respects_delivery_and_history(tmp_path):
    store = AssetStore(tmp_path, "author/plugin")
    event = core_event()
    service = AssetTransferService(store, {"live": event})
    with pytest.raises(InvalidRequest):
        await service.handle(
            "upload_scoped", {"data": "YQ==", "source_token": "expired"}
        )
    with event_context(event):
        result = await service.handle(
            "upload_scoped", {"data": "YQ==", "source_token": "live"}
        )
        reply = store.resolve(result["asset"])
        asset = store.put(b"b", filename=None, media_type=None, ttl_seconds=3600)
        await service.handle("release", {"asset_id": asset.id, "source_token": "live"})
        released = store.resolve(asset)
        history = store.resolve(asset, retain=True)
        assert reply.read_bytes() == b"a" and released.read_bytes() == b"b"
    assert not reply.exists() and not released.exists()
    assert history.read_bytes() == b"b"

    asset = store.put(b"c", filename=None, media_type=None, ttl_seconds=0.05)
    path = store.resolve(asset)
    with store.call_scope():
        reader = store.resolve(asset)
        await asyncio.sleep(0.1)
        assert not path.exists() and reader.read_bytes() == b"c"
    assert not reader.exists()


@pytest.mark.asyncio
async def test_bridge_assets_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    context = MagicMock()
    context.send_message = AsyncMock(return_value=True)
    root = tmp_path / "assets_bridge_e2e"
    write_sdk_plugin(
        root,
        """
from astrbot_sdk import MessageEvent, Star, on
from astrbot_sdk.message_components import File

class TestPlugin(Star):
    @on.command("roundtrip")
    async def roundtrip(self, event: MessageEvent):
        asset = await self.context.assets.upload(b"report-body", filename="r.txt")
        path = await self.context.assets.download(asset)
        await self.context.messages.send(
            event.umo,
            File.from_bytes(path.read_bytes(), media_type="text/plain", filename="r.txt"),
        )
        yield event.image_result(b"fake-png-data")
""",
        capabilities=[{"id": "message.send"}],
    )
    bridge = SDKTestPlugin(root, context)
    try:
        await bridge.start()
        event = core_event("roundtrip")
        with event_context(event):
            await bridge.invoke("roundtrip", event)
            image = Path(event.get_result().chain[0].path)
            assert image.read_bytes() == b"fake-png-data"
        assert not image.exists()
        sent_chain = context.send_message.await_args.args[1]
        assert Path(sent_chain.chain[0].file).read_bytes() == b"report-body"
    finally:
        await bridge.stop()
