import asyncio
import json
from types import SimpleNamespace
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
async def test_streaming_preserves_file_attachments(mode, tmp_path, monkeypatch):
    monkeypatch.setattr(Metric, "upload", AsyncMock())
    success = SimpleNamespace(success=lambda: True)
    bot = MagicMock()
    bot.im.v1.file.acreate = AsyncMock(
        return_value=SimpleNamespace(
            success=lambda: True, data=SimpleNamespace(file_key="file_test")
        )
    )
    bot.im.v1.message.areply = AsyncMock(return_value=success)
    bot.cardkit.v1.card.acreate = AsyncMock(
        return_value=SimpleNamespace(
            success=lambda: mode != "card-fallback",
            data=SimpleNamespace(card_id="card_test"),
            code=1,
            msg="card unavailable",
        )
    )
    bot.cardkit.v1.card_element.acontent = AsyncMock(return_value=success)
    bot.cardkit.v1.card.asettings = AsyncMock(return_value=success)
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
    path = tmp_path / "test.txt"
    path.write_text("stream attachment", encoding="utf-8")
    attachment = File(file=str(path), name=path.name)

    async def chunks():
        if mode == "file-only":
            yield MessageChain([attachment])
        else:
            yield MessageChain([Plain("Here "), attachment, Plain("is ")])
            yield MessageChain([Plain("the file.")])

    await event.send_streaming(chunks())
    await asyncio.sleep(0)

    replies = [call.args[0] for call in bot.im.v1.message.areply.await_args_list]
    file_replies = [r for r in replies if r.request_body.msg_type == "file"]
    assert len(file_replies) == 1
    assert file_replies[0].message_id == "om_inbound"
    assert json.loads(file_replies[0].request_body.content) == {"file_key": "file_test"}
    bot.im.v1.file.acreate.assert_awaited_once()
    upload = bot.im.v1.file.acreate.await_args.args[0].request_body
    assert (upload.file_type, upload.file_name) == ("stream", "test.txt")
    assert event._has_send_oper

    if mode == "mixed":
        assert [r.request_body.msg_type for r in replies] == ["interactive", "file"]
        update = bot.cardkit.v1.card_element.acontent.await_args.args[0]
        assert update.request_body.content == "Here is the file."
        bot.cardkit.v1.card.asettings.assert_awaited_once()
    elif mode == "file-only":
        assert [r.request_body.msg_type for r in replies] == ["file"]
        bot.cardkit.v1.card.acreate.assert_not_awaited()
    else:
        assert [r.request_body.msg_type for r in replies] == ["post", "file"]
        post = json.loads(replies[0].request_body.content)
        assert post["zh_cn"]["content"] == [
            [{"tag": "md", "text": "Here is the file."}]
        ]
