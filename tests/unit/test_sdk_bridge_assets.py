import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from astrbot_plugin.errors import CapabilityDenied, InvalidRequest, RateLimited

from astrbot.core.message import components
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.star.sdk_bridge.services.assets import (
    _EXPIRY_TIMERS,
    AssetStore,
    AssetTransferService,
)
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_inbound_media_is_shared_only_within_its_event(tmp_path):
    store = AssetStore(tmp_path / "assets", "author/plugin")
    foreign = AssetStore(tmp_path / "assets", "other/plugin")
    service = AssetTransferService(store, {}, lambda: tmp_path)
    original = tmp_path / "input.png"
    original.write_bytes(b"image")
    event = core_event()
    with event_context(event):
        with pytest.raises(InvalidRequest):
            store.lazy_media(event, original)
        local = store.lazy_media(event, original, trusted_local=True)
        inline = store.lazy_media(event, "data:audio/wav;base64,YWJj")
        assert store.lazy_media(event, "data:audio/wav;base64,YWJj") == inline
        unused = store.lazy_media(event, "base64://invalid")
        assert not list((tmp_path / "assets").rglob("ast_*"))
        assert foreign.lazy_media(event, original.as_uri(), trusted_local=True) == local
        assert foreign.resolve(local) == original.resolve()
        with AssetStore.call_scope(core_event()), pytest.raises(CapabilityDenied):
            foreign.resolve(local)
        request = {"asset_id": inline.id}
        stat, chunk = await asyncio.gather(
            service.handle("stat", request),
            service.handle("read", {**request, "offset": 0, "length": 3}),
        )
        assert stat["media_type"] == "audio/wav" and stat["size"] == 3
        assert chunk["data"] == "YWJj"
        decoded = store.resolve(inline)
        assert decoded == foreign.resolve(inline)
        assert foreign.lazy_media(event, "data:audio/wav;base64,YWJj") == inline
        assert not list((tmp_path / "assets").rglob("ast_*"))
        info = await service.handle("stat", {"asset_id": local.id, "local_file": True})
        assert (tmp_path / info["file_ticket"]).read_bytes() == b"image"
        encoded = store.lazy_media(event, "base64://YQ==")
        await store.materialize(encoded.id)
        assert store.resolve(encoded).read_bytes() == b"a"
        original.write_bytes(b"changed")
        with pytest.raises(InvalidRequest, match="changed"):
            store.read(local.id, 0, 2)
    assert original.read_bytes() == b"changed"
    assert not decoded.exists()
    assert not list((tmp_path / "assets").rglob("ast_*"))
    for asset in (local, inline, unused):
        with pytest.raises(CapabilityDenied):
            store.resolve(asset)


@pytest.mark.asyncio
async def test_core_video_path_outlives_sdk_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.assets.get_astrbot_temp_path",
        lambda: str(tmp_path),
    )
    store = AssetStore(tmp_path / "assets", "author/plugin")
    video = components.Video.fromBase64("dmlkZW8=")
    event = core_event("video", video)
    with event_context(event):
        ref = store.lazy_media(event, video.file)
        await store.materialize(ref.id)
        path = Path(await video.convert_to_file_path())
        assert path == store.resolve(ref)
    assert path.read_bytes() == b"video"
    with pytest.raises(CapabilityDenied):
        store.resolve(ref)


@pytest.mark.asyncio
async def test_explicit_event_media_handoff_survives_cleanup(tmp_path):
    store = AssetStore(tmp_path, "a/b_c")
    event = core_event()
    with event_context(event):
        ref = store.lazy_media(event, "base64://YQ==")
        await store.materialize(ref.id)
        original = store.resolve(ref)
        with pytest.raises(InvalidRequest), store.call_scope(event):
            rejected = store.resolve(ref, retain=True)
            raise InvalidRequest("turn rejected")
        assert not rejected.exists()
        with store.call_scope(event):
            history = store.resolve(ref, retain=True)
        assert history.parent == tmp_path / "a" / "b_c" / ".history"
    assert not original.exists()
    AssetStore.cleanup_plugin_assets(tmp_path, "a/b_c")
    later = core_event()
    with event_context(later):
        assert store.resolve(store.lazy_media(later, history)).read_bytes() == b"a"
        with pytest.raises(InvalidRequest):
            AssetStore(tmp_path, "a_b/c").lazy_media(later, history)
        with pytest.raises(CapabilityDenied):
            store.resolve(ref)


@pytest.mark.asyncio
async def test_lazy_media_download_rejects_private_destinations(tmp_path):
    store = AssetStore(tmp_path, "author/plugin")
    event = core_event()
    with event_context(event):
        asset = store.lazy_media(event, "http://127.0.0.1/file")
        with pytest.raises(InvalidRequest, match="public address"):
            await store.materialize(asset.id)


@pytest.mark.asyncio
async def test_store_chunked_upload_lifecycle(tmp_path: Path, monkeypatch) -> None:
    store = AssetStore(tmp_path, "author/plugin")
    upload_id = store.begin_pending({"filename": "big.bin", "size": 11})
    store.append_pending(upload_id, 0, b"hello ")
    store.append_pending(upload_id, 1, b"world")
    asset = await store.commit_pending(upload_id)
    assert asset.size == 11
    assert store.read(asset.id, 0, 11) == b"hello world"

    with pytest.raises(CapabilityDenied):
        AssetStore(tmp_path, "other/plugin").resolve(asset)
    with pytest.raises(InvalidRequest):
        bad = store.begin_pending({"size": 100})
        store.append_pending(bad, 0, b"short")
        await store.commit_pending(bad)
    monkeypatch.setattr(
        "astrbot.core.star.sdk_bridge.services.assets._MAX_ASSET_BYTES", 4
    )
    with pytest.raises(RateLimited):
        store.put(b"large", filename=None, media_type=None)
    with pytest.raises(RateLimited):
        store.begin_pending({"size": 5})

    orphan = store.begin_pending({"size": 1})
    pending = tmp_path / "author" / "plugin" / "pending"
    assert list(pending.glob("*.part"))
    store.abort_pending(orphan)
    assert not list(pending.iterdir())


@pytest.mark.asyncio
async def test_local_tickets_are_scoped_and_cannot_replace_assets(
    tmp_path, require_symlink
):
    store = AssetStore(tmp_path / "assets", "author/plugin")
    local = AssetTransferService(store, {}, lambda: tmp_path)
    request = {"size": 3, "local_file": True}
    upload = await local.handle("upload_begin", request)
    ticket = tmp_path / upload["file_ticket"]
    other = tmp_path / "other"
    other.write_bytes(b"abc")
    ticket.symlink_to(other)
    with pytest.raises(InvalidRequest):
        await local.handle("upload_commit", upload)
    assert not ticket.exists() and other.read_bytes() == b"abc"

    upload = await local.handle("upload_begin", request)
    ticket = tmp_path / upload["file_ticket"]
    ticket.write_bytes(b"abc")
    ref = (await local.handle("upload_commit", upload))["asset"]
    assert not ticket.exists()
    read = {"asset_id": ref.id, "local_file": True}
    copy = tmp_path / (await local.handle("stat", read))["file_ticket"]
    copy.write_bytes(b"xyz")
    copy.unlink()
    assert store.read(ref.id, 0, 3) == b"abc"

    # An external peer cannot opt in by setting a field on the request.
    remote = AssetTransferService(store, {})
    assert "file_ticket" not in await remote.handle("stat", read)
    assert "file_ticket" not in await remote.handle("upload_begin", request)
    store.abort_all_pending()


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
        AssetStore.cleanup_plugin_assets(tmp_path, "author/plugin")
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
async def test_retain_takes_an_independent_snapshot_with_upload_lifetimes(tmp_path):
    store = AssetStore(tmp_path, "author/plugin")
    event = core_event()
    service = AssetTransferService(store, {"live": event})
    original = tmp_path / "report.txt"
    original.write_bytes(b"original")
    with event_context(event):
        ref = store.lazy_media(
            event, original, trusted_local=True, media_type="text/plain"
        )
        saved = (await service.handle("retain", {"asset_id": ref.id}))["asset"]
        assert saved.id != ref.id
        assert (saved.filename, saved.media_type, saved.size) == (
            "report.txt",
            "text/plain",
            8,
        )
        assert store.resolve(ref) == original.resolve()
        original.write_bytes(b"modified")
        scoped = (
            await service.handle(
                "retain", {"asset_id": saved.id, "source_token": "live"}
            )
        )["asset"]
        assert store.read(scoped.id, 0, 8) == b"original"
    with pytest.raises(CapabilityDenied):
        store.resolve(scoped)
    assert store.read(saved.id, 0, 8) == b"original"
    timed = (
        await service.handle("retain", {"asset_id": saved.id, "ttl_seconds": 0.05})
    )["asset"]
    store.release(saved.id)
    assert store.read(timed.id, 0, 8) == b"original"
    await asyncio.sleep(0.1)
    with pytest.raises(CapabilityDenied):
        store.resolve(timed)


@pytest.mark.asyncio
async def test_retain_enforces_source_access_and_quota(tmp_path, monkeypatch):
    store = AssetStore(tmp_path, "author/plugin")
    service = AssetTransferService(store, {})
    other = AssetStore(tmp_path, "other/plugin").put(
        b"foreign", filename=None, media_type=None
    )
    event = core_event()
    with event_context(event):
        ref = store.lazy_media(event, "base64://YQ==")
        monkeypatch.setattr(
            "astrbot.core.star.sdk_bridge.services.assets._MAX_TOTAL_BYTES", 0
        )
        with pytest.raises(RateLimited):
            await service.handle("retain", {"asset_id": ref.id})
        assert store.read(ref.id, 0, 1) == b"a"
    for source in (ref, other):
        with pytest.raises(CapabilityDenied):
            await service.handle("retain", {"asset_id": source.id})
    assert not list((tmp_path / "author").rglob("*.bin"))


@pytest.mark.asyncio
async def test_uninstall_assets_respects_owner_and_legacy_history(tmp_path):
    root = tmp_path / "assets"
    AssetStore.cleanup_plugin_assets(root, "a_b/c")
    assert not root.exists()
    store = AssetStore(root, "a_b/c")
    other = AssetStore(root, "a/b_c")
    ref = store.put(b"history", filename=None, media_type=None)
    original = store.resolve(ref)
    history = store.resolve(ref, retain=True)
    foreign = other.put(b"foreign", filename=None, media_type=None)
    assert original.parent == root / "a_b" / "c"
    assert history.parent == original.parent / ".history"
    assert other.resolve(foreign).parent == root / "a" / "b_c"
    assert not (root / "a_b_c").exists()
    legacy = store.resolve(store.put(b"old", filename=None, media_type=None))
    legacy.with_suffix(".json").write_text("{}", encoding="utf-8")
    expiring = store.resolve(
        store.put(b"temporary", filename=None, media_type=None, ttl_seconds=3600)
    )
    timer = _EXPIRY_TIMERS[expiring]

    event = core_event()
    with event_context(event):
        if history.samefile(original):
            media = store.lazy_media(event, history)
            assert store.read(media.id, 0, 7) == b"history"
        with pytest.raises(InvalidRequest):
            other.lazy_media(event, history)
    AssetStore.cleanup_plugin_assets(root, "a_b/c")
    with pytest.raises(InvalidRequest):
        store.lazy_media(event, history)

    for path in (original, expiring):
        assert not path.exists() and not path.with_suffix(".json").exists()
    assert timer.cancelled() and expiring not in _EXPIRY_TIMERS
    assert history.read_bytes() == b"history"
    assert other.resolve(foreign).read_bytes() == b"foreign"
    assert legacy.read_bytes() == b"old" and legacy.with_suffix(".json").exists()


def test_flat_uploads_and_history_keep_their_paths_and_owners(tmp_path):
    """Old paths can be embedded in conversations and shared by colliding IDs."""
    owner = "a_b/c"
    flat = tmp_path / "a_b_c"
    retained = flat / "retained"
    retained.mkdir(parents=True)
    old = flat / "ast_0123456789abcdef.bin"
    old.write_bytes(b"old")
    old.with_suffix(".json").write_text(json.dumps({"owner": owner}), "utf-8")
    link = retained / old.name
    link.hardlink_to(old)
    history = tmp_path / ".history" / hashlib.sha256(owner.encode()).hexdigest()
    history.mkdir(parents=True)
    item = history / ("0" * 32 + ".bin")
    item.write_bytes(b"event")
    store = AssetStore(tmp_path, owner)
    foreign = AssetStore(tmp_path, "a/b_c")
    assert store.read(old.stem, 0, 3) == b"old"
    with pytest.raises(CapabilityDenied):
        foreign.read(old.stem, 0, 3)
    with event_context(event := core_event()):
        for path in (link, item):
            assert store.resolve(store.lazy_media(event, path)).samefile(path)
            with pytest.raises(InvalidRequest):
                foreign.lazy_media(event, path, trusted_local=True)
    AssetStore.cleanup_plugin_assets(tmp_path, "a/b_c")
    assert old.is_file()
    AssetStore.cleanup_plugin_assets(tmp_path, owner)
    assert not old.exists() and not old.with_suffix(".json").exists()
    assert link.read_bytes() == b"old" and item.read_bytes() == b"event"


def test_uninstall_assets_skips_linked_namespaces_and_descriptors(
    tmp_path, require_symlink
):
    root = tmp_path / "assets"
    store = AssetStore(root, "author/plugin")
    path = store.resolve(store.put(b"keep", filename=None, media_type=None))
    directory = path.parent
    author = directory.parent
    actual = author.rename(tmp_path / "actual")
    author.symlink_to(actual, target_is_directory=True)
    with pytest.raises(ValueError):
        AssetStore(root, "author/plugin")
    AssetStore.cleanup_plugin_assets(root, "author/plugin")
    assert path.read_bytes() == b"keep"
    author.unlink()
    actual.rename(author)
    moved = directory.rename(tmp_path / "elsewhere")
    directory.symlink_to(moved, target_is_directory=True)
    AssetStore.cleanup_plugin_assets(root, "author/plugin")
    assert path.read_bytes() == b"keep"
    directory.unlink()
    moved.rename(directory)

    for entry in (path, path.with_suffix(".json")):
        outside = entry.rename(tmp_path / entry.name)
        entry.symlink_to(outside)
        AssetStore.cleanup_plugin_assets(root, "author/plugin")
        assert path.read_bytes() == b"keep" and entry.is_symlink()
        entry.unlink()
        outside.rename(entry)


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
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.message_components import File

class TestPlugin(Star):
    @on.command("roundtrip")
    async def roundtrip(self, event: MessageEvent):
        asset = await self.context.assets.upload(b"report-body", filename="r.txt")
        path = await self.context.assets.download(asset)
        await self.context.messages.send(
            event.umo,
            File.from_bytes(path.read_bytes(), media_type="text/plain", filename="r.txt"),
        )
        path.unlink()
        yield event.image_result(b"fake-png-data" * 32768)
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
            assert image.read_bytes() == b"fake-png-data" * 32768
            transfer_dir = bridge.runtime.host.transfer_dir()
            assert transfer_dir and not list(transfer_dir.iterdir())
        assert not image.exists()
        sent_chain = context.send_message.await_args.args[1]
        assert Path(sent_chain.chain[0].file).read_bytes() == b"report-body"
    finally:
        await bridge.stop()
    assert not transfer_dir.exists()


@pytest.mark.asyncio
async def test_stdio_download_and_forward_an_event_image(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "astrbot.core.star.runtime.sdk._asset_root", lambda: tmp_path / "assets"
    )
    root = tmp_path / "media_echo"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.errors import CapabilityDenied

class TestPlugin(Star):
    @on.command("echo")
    async def echo(self, event: MessageEvent):
        if hasattr(self, "previous"):
            try:
                await self.context.assets.download(self.previous)
            except CapabilityDenied:
                yield event.plain_result("expired")
            return
        self.previous = event.message.chain[0].source
        path = await self.context.assets.download(self.previous)
        assert path.read_bytes() == b"image"
        path.unlink()
        yield event.image_result(self.previous)
""",
        capabilities=[{"id": "assets.transfer"}],
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        event = core_event("echo", components.Image.fromBytes(b"image"))
        with event_context(event):
            await bridge.invoke("echo", event)
            image = Path(event.get_result().chain[0].path)
            assert image.read_bytes() == b"image"
            assert not list((tmp_path / "assets").rglob("ast_*"))
        assert not image.exists()
        other = core_event("echo")
        with event_context(other):
            await bridge.invoke("echo", other)
            assert other.get_result().chain[0].text == "expired"
    finally:
        await bridge.stop()


@pytest.mark.asyncio
async def test_stdio_retain_and_replay_in_a_later_event(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    monkeypatch.setattr("astrbot.core.star.runtime.sdk._asset_root", lambda: assets)
    root = tmp_path / "media_replay"
    write_sdk_plugin(
        root,
        """
from astrbot_plugin import MessageEvent, Star, on

class TestPlugin(Star):
    @on.command("save")
    async def save(self, event: MessageEvent):
        self.saved = await self.context.assets.retain(event.message.chain[0].source)

    @on.command("replay")
    async def replay(self, event: MessageEvent):
        yield event.image_result(self.saved)
        await self.context.assets.release(self.saved)
""",
    )
    bridge = SDKTestPlugin(root, MagicMock())
    try:
        await bridge.start()
        event = core_event("save", components.Image.fromBytes(b"image"))
        with event_context(event):
            await bridge.invoke("save", event)
        replay = core_event("replay")
        with event_context(replay):
            await bridge.invoke("replay", replay)
            assert Path(replay.get_result().chain[0].path).read_bytes() == b"image"
        assert not list(assets.rglob("ast_*"))
    finally:
        await bridge.stop()
