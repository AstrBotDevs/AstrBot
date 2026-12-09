import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.api.message_components import File, Plain
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.lark.lark_event import LarkMessageEvent
from astrbot.core.utils.metrics import Metric


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["file-only", "mixed", "card-fallback"])
async def test_streaming_preserves_file_attachments(mode, monkeypatch):
    monkeypatch.setattr(Metric, "upload", AsyncMock())
    bot = MagicMock()
    bot.im.v1.message.areply = AsyncMock()
    bot.im.v1.message.areply.return_value.success = lambda: True
    monkeypatch.setattr(
        LarkMessageEvent, "_upload_lark_file", AsyncMock(return_value="file_test")
    )
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.message_id = "om_inbound"
    message.sender = MessageMember(user_id="ou_user", nickname="User")
    event = LarkMessageEvent(
        "send a file",
        message,
        PlatformMetadata(name="lark", description="Lark", id="lark-test"),
        "ou_user",
        bot,
    )
    card_ids = [None] if mode == "card-fallback" else ["card_1", "card_2"]
    monkeypatch.setattr(
        event, "_create_streaming_card", AsyncMock(side_effect=card_ids)
    )
    card_text = {}

    async def update_text(card_id, content, sequence):
        card_text[card_id] = content
        return True

    monkeypatch.setattr(event, "_update_streaming_text", update_text)
    monkeypatch.setattr(event, "_close_streaming_mode", AsyncMock())
    attachment = File(file="report.txt", name="report.txt")

    async def chunks():
        if mode == "file-only":
            yield MessageChain([attachment])
        else:
            yield MessageChain([Plain("Report:"), attachment, Plain("See ")])
            yield MessageChain([Plain("page 2.")])

    await event.send_streaming(chunks())
    await asyncio.sleep(0)

    delivered = []
    for call in bot.im.v1.message.areply.await_args_list:
        body = call.args[0].request_body
        content = json.loads(body.content)
        if body.msg_type == "file":
            delivered.append(content["file_key"])
        elif mode == "mixed":
            assert body.msg_type == "interactive"
            delivered.append(card_text[content["data"]["card_id"]])
        else:
            assert body.msg_type == "post"
            delivered.append(content["zh_cn"]["content"][0][0]["text"])

    expected = (
        ["file_test"]
        if mode == "file-only"
        else ["Report:", "file_test", "See page 2."]
    )
    assert delivered == expected
    Metric.upload.assert_awaited_once()
