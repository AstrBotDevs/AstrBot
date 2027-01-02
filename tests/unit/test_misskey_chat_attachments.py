import asyncio

import pytest

import astrbot.api.message_components as Comp
from astrbot.core.platform.sources.misskey.misskey_adapter import MisskeyPlatformAdapter


@pytest.mark.asyncio
@pytest.mark.parametrize("room", [False, True], ids=["direct", "room"])
@pytest.mark.parametrize("empty_list", [False, True], ids=["single", "empty-list"])
async def test_chat_message_keeps_attached_image(room: bool, empty_list: bool) -> None:
    adapter = MisskeyPlatformAdapter({"id": "misskey-test"}, {}, asyncio.Queue())
    adapter.bot_self_id = "bot-id"
    image = {
        "id": "file-id",
        "name": "question.png",
        "type": "image/png",
        "url": "https://misskey.example/files/question.png",
    }
    data = {
        "id": "message-id",
        "fromUserId": "sender-id",
        "fromUser": {"id": "sender-id", "username": "sender"},
        "text": "/resize",
        "fileId": image["id"],
        "file": image,
    }
    if empty_list:
        data["files"] = []
    if room:
        message = await adapter.convert_room_message({**data, "toRoomId": "room-id"})
    else:
        message = await adapter.convert_chat_message(data)

    text, attachment = message.message
    assert isinstance(text, Comp.Plain)
    assert text.text == data["text"]
    assert message.message_str == data["text"]
    assert isinstance(attachment, Comp.Image)
    assert attachment.url == image["url"]


@pytest.mark.asyncio
async def test_room_message_preserves_existing_file_list_behavior() -> None:
    adapter = MisskeyPlatformAdapter({"id": "misskey-test"}, {}, asyncio.Queue())
    image = {
        "name": "legacy.png",
        "type": "image/png",
        "url": "https://misskey.example/files/legacy.png",
    }
    data = {
        "fromUserId": "sender-id",
        "toRoomId": "room-id",
        "text": "/resize",
        "files": [image],
        "file": {
            **image,
            "name": "fallback.png",
            "url": "https://misskey.example/files/fallback.png",
        },
    }

    message = await adapter.convert_room_message(data)

    text, attachment = message.message
    assert isinstance(text, Comp.Plain)
    assert isinstance(attachment, Comp.Image)
    assert attachment.url == image["url"]
    assert message.message_str == "/resize 图片[legacy.png]"


@pytest.mark.asyncio
@pytest.mark.parametrize("room", [False, True], ids=["direct", "room"])
async def test_single_audio_file_preserves_caption_without_downloading(
    room: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_download(*args, **kwargs):
        pytest.fail("Chat conversion must not resolve a single audio file")

    monkeypatch.setattr(
        "astrbot.core.platform.sources.misskey.misskey_utils.MediaResolver",
        unexpected_download,
    )
    adapter = MisskeyPlatformAdapter({"id": "misskey-test"}, {}, asyncio.Queue())
    data = {
        "fromUserId": "sender-id",
        "text": "caption",
        "file": {"type": "audio/mpeg", "url": "https://misskey.example/voice.mp3"},
    }
    if room:
        message = await adapter.convert_room_message({**data, "toRoomId": "room-id"})
    else:
        message = await adapter.convert_chat_message(data)

    assert message.message_str == "caption"
