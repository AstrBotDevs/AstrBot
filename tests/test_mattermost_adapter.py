import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

import astrbot.api.message_components as Comp
from astrbot.api.event import MessageChain
from astrbot.api.platform import Group
from astrbot.core.pipeline.preprocess_stage import stage as preprocess_stage
from astrbot.core.platform.button_interaction import (
    decode_button_callback,
    encode_button_callback,
)
from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.sources.mattermost.client import MattermostClient
from astrbot.core.platform.sources.mattermost.mattermost_adapter import (
    MattermostPlatformAdapter,
)
from astrbot.core.utils import media_utils
from astrbot.core.utils.webhook_utils import WebhookConfig
from tests.fixtures.helpers import make_platform_config


def _build_adapter() -> MattermostPlatformAdapter:
    adapter = MattermostPlatformAdapter(
        make_platform_config(
            "mattermost",
            id="test_mattermost",
            mattermost_url="https://chat.example.com",
            mattermost_bot_token="test_token",
            mattermost_reconnect_delay=5.0,
        ),
        {},
        asyncio.Queue(),
    )
    adapter.bot_self_id = "bot-id"
    adapter.bot_username = "bot"
    adapter._mention_pattern = adapter._build_mention_pattern(adapter.bot_username)
    return adapter


@pytest.mark.asyncio
async def test_mattermost_uses_webhook_settings_from_each_load(
    astrbot_config, monkeypatch
):
    config = {
        "type": "mattermost",
        "id": "test_mattermost",
        "enable": True,
        "mattermost_url": "https://chat.example.com",
        "mattermost_bot_token": "test_token",
        "unified_webhook_mode": True,
        "webhook_uuid": "buttons",
    }
    astrbot_config["platform"] = [config]
    astrbot_config["callback_api_base"] = "https://bot.example.com/astrbot/"
    monkeypatch.setenv("DASHBOARD_PORT", "7777")
    monkeypatch.setenv("DASHBOARD_SSL_ENABLE", "true")
    manager = PlatformManager(astrbot_config, asyncio.Queue())
    monkeypatch.setattr(manager, "_start_platform_task", lambda *_: None)
    monkeypatch.setattr(
        MattermostClient, "get_me", AsyncMock(return_value={"id": "bot"})
    )

    await manager.load_platform(config)
    adapter = manager.get_insts()[0]
    assert isinstance(adapter, MattermostPlatformAdapter)
    assert adapter.webhook_config == WebhookConfig(
        "https://bot.example.com/astrbot/", 7777, True
    )
    adapter._running = False
    await adapter.run()
    assert (
        adapter.client.action_callback_url
        == "https://bot.example.com/astrbot/api/platform/webhook/buttons"
    )

    astrbot_config["callback_api_base"] = ""
    await manager.reload(config)
    reloaded = manager.get_insts()[0]
    assert isinstance(reloaded, MattermostPlatformAdapter)
    reloaded._running = False
    await reloaded.run()
    assert reloaded.client.action_callback_url == ""
    await manager.terminate()


@pytest.mark.asyncio
async def test_mattermost_convert_message_strips_leading_self_mention():
    adapter = _build_adapter()

    result = await adapter.convert_message(
        post={
            "id": "post-1",
            "channel_id": "channel-1",
            "user_id": "user-1",
            "message": "@bot /help now",
            "create_at": 1_700_000_000_000,
            "file_ids": [],
        },
        data={
            "channel_type": "O",
            "channel_display_name": "Town Square",
            "sender_name": "alice",
        },
    )

    assert result is not None
    assert result.group == Group(group_id="channel-1", group_name="Town Square")
    assert result.message_str == "/help now"
    assert isinstance(result.message[0], Comp.At)
    assert result.message[0].qq == "bot-id"
    assert any(
        isinstance(component, Comp.Plain) and component.text.strip() == "/help now"
        for component in result.message
    )


@pytest.mark.asyncio
async def test_mattermost_parse_post_attachments_maps_media_types(tmp_path):
    client = MattermostClient("https://chat.example.com", "test_token")

    file_infos = {
        "img": {"name": "image.png", "mime_type": "image/png"},
        "audio": {"name": "voice.ogg", "mime_type": "audio/ogg"},
        "video": {"name": "clip.mp4", "mime_type": "video/mp4"},
        "doc": {"name": "report.pdf", "mime_type": "application/pdf"},
    }

    client.get_file_info = AsyncMock(side_effect=lambda file_id: file_infos[file_id])
    client.download_file = AsyncMock(return_value=b"payload")

    with patch(
        "astrbot.core.platform.sources.mattermost.client.get_astrbot_temp_path",
        MagicMock(return_value=str(tmp_path)),
    ):
        components, temp_paths = await client.parse_post_attachments(
            ["img", "audio", "video", "doc"]
        )

    assert len(components) == 4
    assert isinstance(components[0], Comp.Image)
    assert isinstance(components[1], Comp.Record)
    assert components[1].file == temp_paths[1]
    assert components[1].url == temp_paths[1]
    assert isinstance(components[2], Comp.Video)
    assert isinstance(components[3], Comp.File)
    assert len(temp_paths) == 4

    expected_names = ["image.png", "voice.ogg", "clip.mp4", "report.pdf"]
    for temp_path, expected_name in zip(temp_paths, expected_names):
        path = Path(temp_path)
        assert path.exists()
        assert path.name.endswith(Path(expected_name).suffix)


@pytest.mark.asyncio
async def test_mattermost_repeated_attachment_downloads_use_separate_files(tmp_path):
    client = MattermostClient("https://chat.example.com", "test_token")
    client.get_file_info = AsyncMock(
        return_value={"name": "voice.wav", "mime_type": "audio/wav"}
    )
    client.download_file = AsyncMock(return_value=b"payload")

    with patch(
        "astrbot.core.platform.sources.mattermost.client.get_astrbot_temp_path",
        return_value=str(tmp_path),
    ):
        _, first_paths = await client.parse_post_attachments(["file-id"])
        _, second_paths = await client.parse_post_attachments(["file-id"])

    Path(first_paths[0]).unlink()
    assert Path(second_paths[0]).read_bytes() == b"payload"


@pytest.mark.asyncio
async def test_mattermost_listener_survives_unconvertible_audio(tmp_path):
    adapter = _build_adapter()
    adapter.client.get_file_info = AsyncMock(
        return_value={"name": "voice.ogg", "mime_type": "audio/ogg"}
    )
    adapter.client.download_file = AsyncMock(return_value=b"not audio")

    def posted(post_id: str, file_ids: list[str]) -> MagicMock:
        post = {
            "id": post_id,
            "user_id": "user-id",
            "channel_id": "channel-id",
            "message": post_id,
            "file_ids": file_ids,
        }
        data = {"channel_type": "D", "post": json.dumps(post)}
        return MagicMock(
            type=aiohttp.WSMsgType.TEXT,
            data=json.dumps({"event": "posted", "data": data}),
        )

    ws = AsyncMock()
    ws.__aiter__.return_value = [
        posted("bad-audio", ["file-id"]),
        posted("next", []),
    ]
    adapter.client.ws_connect = AsyncMock(return_value=ws)

    with patch(
        "astrbot.core.platform.sources.mattermost.client.get_astrbot_temp_path",
        return_value=str(tmp_path),
    ):
        await adapter._ws_connect_and_listen()

    first = adapter._event_queue.get_nowait()
    second = adapter._event_queue.get_nowait()
    assert first.message_str == "bad-audio"
    assert isinstance(first.message_obj.message[-1], Comp.Record)
    assert second.message_str == "next"


@pytest.mark.asyncio
async def test_mattermost_send_message_chain_maps_portable_buttons():
    callback_url = "https://bot.example.com/api/platform/webhook/mattermost-callback"
    client = MattermostClient(
        "https://chat.example.com",
        "test_token",
        action_callback_url=callback_url,
    )
    client.create_post = AsyncMock(return_value={"id": "post-1"})

    await client.send_message_chain(
        "channel-1",
        MessageChain(
            [
                Comp.Plain("Review request"),
                Comp.ActionRow(
                    buttons=[
                        Comp.Button(
                            id="approve",
                            label="Approve",
                            action=Comp.Button.CallbackAction(data={"request_id": 42}),
                            style=Comp.Button.Style.SUCCESS,
                        ),
                        Comp.Button(
                            id="details",
                            label="Details",
                            action=Comp.Button.UrlAction(url="https://example.com/42"),
                            style=Comp.Button.Style.PRIMARY,
                        ),
                    ],
                    fallback_text="Review actions",
                ),
            ]
        ),
    )

    payload = client.create_post.await_args.kwargs
    callback_token = payload["props"]["attachments"][0]["actions"][0]["integration"][
        "context"
    ]["astrbot_callback"]
    assert payload["props"] == {
        "attachments": [
            {
                "fallback": "Review actions",
                "text": "Review actions\n[Details](https://example.com/42)",
                "actions": [
                    {
                        "id": "astrbot1b0",
                        "type": "button",
                        "name": "Approve",
                        "style": "success",
                        "integration": {
                            "url": callback_url,
                            "context": {
                                "astrbot_callback": callback_token,
                            },
                        },
                    }
                ],
            }
        ]
    }
    assert decode_button_callback(callback_token) == (
        "approve",
        {"request_id": 42},
    )


@pytest.mark.asyncio
async def test_mattermost_callback_button_degrades_without_public_callback():
    client = MattermostClient("https://chat.example.com", "test_token")
    client.create_post = AsyncMock(return_value={"id": "post-1"})

    await client.send_message_chain(
        "channel-1",
        MessageChain(
            [
                Comp.ActionRow(
                    buttons=[
                        Comp.Button(
                            id="approve",
                            label="Approve",
                            action=Comp.Button.CallbackAction(),
                        )
                    ],
                    fallback_text="Choose an action",
                )
            ]
        ),
    )

    attachment = client.create_post.await_args.kwargs["props"]["attachments"][0]
    assert attachment == {
        "fallback": "Choose an action",
        "text": "Choose an action\nApprove",
    }


@pytest.mark.asyncio
async def test_mattermost_webhook_acknowledges_then_dispatches_button():
    adapter = _build_adapter()
    adapter.client.get_channel = AsyncMock(return_value={"type": "O"})
    callback_token = encode_button_callback(
        "approve",
        {"request_id": 42},
    )

    class FakeRequest:
        async def get_json(self, *, silent: bool = False):
            assert silent is False
            return {
                "trigger_id": "trigger-1",
                "user_id": "user-1",
                "user_name": "alice",
                "channel_id": "channel-1",
                "post_id": "post-1",
                "context": {"astrbot_callback": callback_token},
            }

    response = await adapter.webhook_callback(FakeRequest())

    assert response == {}
    event = await asyncio.wait_for(adapter._event_queue.get(), timeout=2)
    assert event.get_sender_id() == "user-1"
    assert event.get_session_id() == "channel-1"
    interaction = event.get_button_interaction()
    assert interaction is not None
    assert interaction.action_id == "approve"
    assert interaction.data == {"request_id": 42}
    assert interaction.interaction_id == "trigger-1"
    assert interaction.source_message_id == "post-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("image_kind", ["png", "jpeg", "invalid"])
async def test_mattermost_attachments_follow_preprocessing_cleanup_rules(
    tmp_path, monkeypatch, image_kind
):
    import wave

    from PIL import Image as PILImage

    monkeypatch.setattr(media_utils, "get_astrbot_temp_path", lambda: str(tmp_path))
    monkeypatch.setattr(
        preprocess_stage, "get_astrbot_temp_path", lambda: str(tmp_path)
    )
    image_path = tmp_path / f"image.{image_kind}"
    if image_kind == "invalid":
        image_path.write_bytes(b"not an image")
    else:
        PILImage.new("RGB", (2, 2), (255, 0, 0)).save(image_path)
    original_image = image_path.read_bytes()
    audio_path = tmp_path / "voice.wav"
    with wave.open(str(audio_path), "wb") as audio_file:
        audio_file.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio_file.writeframes(b"\x00\x00" * 80)
    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"video")
    document_path = tmp_path / "report.pdf"
    document_path.write_bytes(b"document")
    downloaded_paths = [image_path, audio_path, video_path, document_path]
    image = Comp.Image.fromFileSystem(str(image_path))
    adapter = _build_adapter()
    adapter.client.parse_post_attachments = AsyncMock(
        return_value=(
            [
                image,
                Comp.Record(file=str(audio_path), url=str(audio_path)),
                Comp.Video.fromFileSystem(str(video_path)),
                Comp.File(name="report.pdf", file=str(document_path)),
            ],
            [str(path) for path in downloaded_paths],
        )
    )
    message = await adapter.convert_message(
        post={
            "id": "post-1",
            "channel_id": "channel-1",
            "user_id": "user-1",
            "message": "hello",
            "file_ids": ["img", "audio", "video", "doc"],
        },
        data={"channel_type": "D", "sender_name": "alice"},
    )
    event = adapter.create_event(message)
    assert event._temporary_local_files == []
    stage = preprocess_stage.PreProcessStage()
    stage.config = {}
    stage.platform_settings = {}
    stage.plugin_manager = MagicMock()
    stage.plugin_manager.context.get_config.return_value = {
        "provider_stt_settings": {"enable": False}
    }

    await stage.process(event)
    event.cleanup_temporary_local_files()

    assert image_path.read_bytes() == original_image
    assert not audio_path.exists()
    assert video_path.exists()
    assert document_path.exists()
    assert Path(await image.convert_to_file_path()).exists()
    assert image.file == image.path == image.url == str(image_path)


@pytest.mark.asyncio
async def test_mattermost_get_group_returns_members_and_channel_admins():
    adapter = _build_adapter()
    adapter.client.get_channel = AsyncMock(
        return_value={"id": "channel-1", "display_name": "Town Square"},
    )
    adapter.client.get_channel_stats = AsyncMock(return_value={"member_count": 2})
    adapter.client.get_channel_members = AsyncMock(
        return_value=[
            {"user_id": "user-1", "roles": "channel_user channel_admin"},
            {"user_id": "user-2", "roles": "channel_user", "scheme_admin": True},
        ],
    )
    adapter.client.get_users_by_ids = AsyncMock(
        return_value=[
            {"id": "user-1", "username": "alice", "nickname": "Alice"},
            {"id": "user-2", "username": "bob"},
        ],
    )
    message = await adapter.convert_message(
        post={
            "id": "post-1",
            "channel_id": "channel-1",
            "user_id": "user-1",
            "message": "hello",
            "create_at": 1_700_000_000_000,
            "file_ids": [],
        },
        data={
            "channel_type": "O",
            "channel_display_name": "Cached Name",
            "sender_name": "alice",
        },
    )
    event = adapter.create_event(message)

    group = await event.get_group()

    assert group.group_name == "Town Square"
    assert group.group_owner is None
    assert group.member_count == 2
    assert [member.nickname for member in group.members] == ["Alice", "bob"]
    assert group.group_admins == ["user-1", "user-2"]


@pytest.mark.asyncio
async def test_mattermost_get_group_returns_cached_name_when_lookup_fails():
    adapter = _build_adapter()
    adapter.client.get_channel = AsyncMock(side_effect=RuntimeError("forbidden"))
    message = await adapter.convert_message(
        post={
            "id": "post-1",
            "channel_id": "channel-1",
            "user_id": "user-1",
            "message": "hello",
            "create_at": 1_700_000_000_000,
            "file_ids": [],
        },
        data={
            "channel_type": "O",
            "channel_display_name": "Cached Name",
            "sender_name": "alice",
        },
    )

    group = await adapter.create_event(message).get_group()

    assert group == Group(group_id="channel-1", group_name="Cached Name")
