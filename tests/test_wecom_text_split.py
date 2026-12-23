import pytest
from wechatpy.client.api.base import BaseWeChatAPI

from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    PlatformMetadata,
)
from astrbot.core.platform.sources.wecom.wecom_event import WecomPlatformEvent
from astrbot.core.platform.sources.wecom.wecom_kf_message import WeChatKFMessage

# WeCom text message content is limited to 2048 bytes (UTF-8); the server
# truncates anything beyond that, so the excess text is silently lost.
WECOM_TEXT_LIMIT_BYTES = 2048


def _event(client) -> WecomPlatformEvent:
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "100001"
    message.session_id = "alice"
    message.message_id = "message-1"
    message.sender = MessageMember("alice", "Alice")
    message.message = []
    message.message_str = ""
    message.raw_message = {}
    return WecomPlatformEvent(
        message_str="",
        message_obj=message,
        platform_meta=PlatformMetadata("wecom", "WeCom", "test-wecom"),
        session_id=message.session_id,
        client=client,
    )


@pytest.mark.asyncio
async def test_wecom_customer_service_splits_long_chinese_text_by_utf8_bytes(
    monkeypatch,
):
    """A 2048-character window of CJK text is 6144 bytes and gets truncated."""
    delivered: list[str] = []

    def post(self, url, **kwargs):
        content = kwargs["data"]["text"]["content"]
        # The server keeps only the first 2048 bytes of the content.
        kept = content.encode("utf-8")[:WECOM_TEXT_LIMIT_BYTES].decode(
            "utf-8", errors="ignore"
        )
        delivered.append(kept)
        return {"errcode": 0, "errmsg": "ok"}

    monkeypatch.setattr(BaseWeChatAPI, "_post", post)

    class CustomerServiceClient:
        def __init__(self) -> None:
            self.kf_message = WeChatKFMessage()

    text = "这是一段很长的中文回复内容，用于验证分段发送。" * 60
    await _event(CustomerServiceClient()).send(MessageChain([Plain(text)]))

    assert "".join(delivered) == text
