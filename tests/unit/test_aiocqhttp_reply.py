"""测试 aiocqhttp 平台中私聊环境下引用回复（Reply）的消息发送行为。

Bug 背景：在私聊中引用上文消息时，OneBot 协议端返回
ActionFailed status='failed', retcode=100, wording='message not found'。

根因：Reply.toDict() 继承了 BaseMessageComponent.toDict()，
会将所有非 None 的默认字段（chain, sender_id, qq, seq 等）序列化到
OneBot 协议的 message 数组中。OneBot V11 标准只期望
{"type": "reply", "data": {"id": "..."}}，多余的字段可能导致
协议端（napcat/Lagrange）查找消息时失败。
"""

from unittest.mock import AsyncMock

import pytest

import astrbot.core.message.components as Comp
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.pipeline.respond.stage import RespondStage
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)
from astrbot.core.star.star_handler import EventType

# ============================================================
# Reply.toDict() 输出格式测试
# ============================================================


@pytest.mark.asyncio
async def test_parse_onebot_json_reply_produces_extra_fields():
    """_parse_onebot_json 处理 Reply 时会输出多余字段。

    这验证了 bug 的链路：从 Reply 组件 → _parse_onebot_json →
    OneBot 协议 payload，多余字段一直传递到 send_private_msg。
    """
    chain = MessageChain([Comp.Reply(id="123456"), Comp.Plain("你好")])

    data = await AiocqhttpMessageEvent._parse_onebot_json(chain)

    assert len(data) == 2
    replySegment = data[0]
    assert replySegment["type"] == "reply"

    # 检查 reply 段的 data 中是否有多余字段
    extraFields = [k for k in replySegment["data"] if k != "id"]
    if extraFields:
        pytest.fail(
            f"_parse_onebot_json 输出的 reply 段包含了多余的 data 字段: "
            f"{extraFields}。这些字段可能被 OneBot 协议端误解析，"
            f"导致 message not found 错误。\n"
            f"完整 reply 段: {replySegment}"
        )


# ============================================================
# 私聊发送路径测试
# ============================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("is_group", "method_name", "target_key", "session_id"),
    [
        (False, "send_private_msg", "user_id", "987654"),
        (True, "send_group_msg", None, "123456"),
    ],
)
async def test_send_msg_with_reply_uses_standard_segment(
    is_group, method_name, target_key, session_id
):
    bot = AsyncMock()
    chain = MessageChain([Comp.Reply(id="123456"), Comp.Plain("你好")])

    await AiocqhttpMessageEvent.send_message(
        bot=bot,
        message_chain=chain,
        event=None,
        is_group=is_group,
        session_id=session_id,
    )

    method = getattr(bot, method_name)
    method.assert_awaited_once()

    callArgs = method.call_args
    if target_key:
        assert callArgs.kwargs[target_key] == int(session_id)
    messages = callArgs.kwargs["message"]
    replySegment = messages[0]
    assert replySegment["type"] == "reply"
    assert replySegment["data"] == {"id": "123456"}


# ============================================================
# Reply 组件只传 id 时的正确 OneBot 格式测试
# ============================================================


def test_reply_to_dict_matches_onebot_v11_format():
    """OneBot V11 标准 reply 段格式：
    {"type": "reply", "data": {"id": "..."}}
    """
    expected = {
        "type": "reply",
        "data": {"id": "123456"},
    }

    reply = Comp.Reply(id="123456")
    actual = reply.toDict()

    assert actual == expected, (
        f"Reply.toDict() 输出不符合 OneBot V11 标准。\n期望: {expected}\n实际: {actual}"
    )


@pytest.fixture
def event(monkeypatch) -> AiocqhttpMessageEvent:
    monkeypatch.setattr(
        "astrbot.core.platform.astr_message_event.Metric.upload", AsyncMock()
    )
    message = AstrBotMessage()
    message.sender = MessageMember("123", "Alice")
    message.type = MessageType.FRIEND_MESSAGE
    message.message = [Comp.Plain("/help")]
    meta = PlatformMetadata("aiocqhttp", "test", "bot")
    return AiocqhttpMessageEvent("/help", message, meta, "123", AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("group_id", [None, "456"], ids=["private", "group"])
async def test_sent_ids_accumulate_across_replies(event, group_id):
    event.message_obj.group_id = group_id
    send = event.bot.send_group_msg if group_id else event.bot.send_private_msg
    send.side_effect = [{"message_id": -42}, None, {}, {"message_id": 87}]
    event.bot.call_action.return_value = {"message_id": 36, "forward_id": "other"}

    for text in ("hello", "no response", "missing ID"):
        assert await event.send(event.plain_result(text)) is None
    node = Comp.Node([Comp.Plain("details")])
    file = Comp.File.fromURL("https://example.org/menu.txt")
    await event.send(MessageChain([node, file]))

    assert event.get_extra("_sent_message_ids") == [-42, 36, 87]


@pytest.mark.asyncio
async def test_sent_ids_preserve_partial_success(event):
    event.bot.call_action.side_effect = [{"message_id": 15}, RuntimeError("failed")]
    node = Comp.Node([Comp.Plain("details")])

    with pytest.raises(RuntimeError, match="failed"):
        await event.send(MessageChain([node, node]))

    assert event.get_extra("_sent_message_ids") == [15]


@pytest.mark.asyncio
async def test_after_message_sent_sees_all_segment_ids(event, monkeypatch):
    event.bot.send_private_msg.side_effect = [{"message_id": 101}, {"message_id": 102}]
    event.set_result(event.chain_result([Comp.Plain("first"), Comp.Plain("second")]))
    stage = RespondStage()
    stage.platform_settings = {}
    stage.enable_seg = True
    stage.only_llm_result = False
    monkeypatch.setattr(stage, "_calc_comp_interval", AsyncMock(return_value=0))
    snapshots = []

    async def capture(event, hook_type):
        if hook_type == EventType.OnAfterMessageSentEvent:
            # Later sends must not change what the hook saw at dispatch time.
            snapshots.append(event.get_extra("_sent_message_ids", []).copy())
        return False

    monkeypatch.setattr("astrbot.core.pipeline.respond.stage.call_event_hook", capture)
    await stage.process(event)

    assert snapshots == [[101, 102]]
