import asyncio

import pytest

import astrbot.api.message_components as Comp
from astrbot.core.platform.sources.misskey.misskey_adapter import MisskeyPlatformAdapter


@pytest.mark.asyncio
@pytest.mark.parametrize("room", [False, True], ids=["direct", "room"])
async def test_chat_message_keeps_attached_image(room: bool) -> None:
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
        "text": "How do I solve this?",
        "fileId": image["id"],
        "file": image,
    }
    if room:
        message = await adapter.convert_room_message({**data, "toRoomId": "room-id"})
    else:
        message = await adapter.convert_chat_message(data)

    text, attachment = message.message
    assert isinstance(text, Comp.Plain)
    assert text.text == data["text"]
    assert isinstance(attachment, Comp.Image)
    assert attachment.url == image["url"]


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
