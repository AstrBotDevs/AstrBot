from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot_sdk.errors import CapabilityDenied, InvalidRequest, RateLimited

from astrbot.core.star.sdk_bridge.services.assets import AssetStore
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
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.assets._MAX_ASSET_BYTES", 4
    )
    with pytest.raises(RateLimited):
        store.put(b"large", filename=None, media_type=None)
    with pytest.raises(InvalidRequest):
        bad = store.begin_pending({"size": 100})
        store.append_pending(bad, 0, b"short")
        store.commit_pending(bad)

    orphan = store.begin_pending({"size": 1})
    store.abort_pending(orphan)
    assert not list((tmp_path / "author_plugin" / "pending").glob("*"))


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
from astrbot_sdk import MessageEvent, Plugin, on
from astrbot_sdk.message_components import File, Image

class TestPlugin(Plugin):
    @on.command("roundtrip")
    async def roundtrip(self, event: MessageEvent):
        asset = await self.ctx.assets.upload(b"report-body", filename="r.txt")
        path = await self.ctx.assets.download(asset)
        await self.ctx.messages.send(
            event.umo,
            File.from_bytes(path.read_bytes(), media_type="text/plain", filename="r.txt"),
        )
        yield event.reply(Image.from_bytes(b"fake-png-data", media_type="image/png"))
""",
        capabilities=[{"id": "message.send"}],
    )
    bridge = SDKTestPlugin(root, context)
    try:
        await bridge.start()
        event = core_event("roundtrip")
        await bridge.invoke("roundtrip", event)
        assert Path(event.get_result().chain[0].path).read_bytes() == b"fake-png-data"
        sent_chain = context.send_message.await_args.args[1]
        assert Path(sent_chain.chain[0].file).read_bytes() == b"report-body"
    finally:
        await bridge.stop()
