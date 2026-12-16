from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from wechatpy.enterprise import parse_message

from astrbot.api.event import MessageChain
from astrbot.api.message_components import (
    ActionRow,
    Button,
    ButtonInteraction,
    Plain,
)
from astrbot.api.platform import (
    AstrBotMessage,
    MessageMember,
    MessageType,
    PlatformMetadata,
)
from astrbot.core.event_bus import EventQueue
from astrbot.core.platform.button_interaction import (
    decode_button_callback,
    encode_button_callback,
)
from astrbot.core.platform.sources.wecom import wecom_adapter as wecom_adapter_module
from astrbot.core.platform.sources.wecom.wecom_adapter import (
    WecomPlatformAdapter,
    WecomServer,
)
from astrbot.core.platform.sources.wecom.wecom_event import WecomPlatformEvent
from astrbot.core.platform.sources.wecom.wecom_kf_message import WeChatKFMessage


def _message() -> AstrBotMessage:
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "100001"
    message.session_id = "alice"
    message.message_id = "message-1"
    message.sender = MessageMember("alice", "Alice")
    message.message = []
    message.message_str = ""
    message.raw_message = {}
    return message


def _event(client) -> WecomPlatformEvent:
    message = _message()
    return WecomPlatformEvent(
        message_str="",
        message_obj=message,
        platform_meta=PlatformMetadata("wecom", "WeCom", "test-wecom"),
        session_id=message.session_id,
        client=client,
    )


def _row() -> ActionRow:
    return ActionRow(
        fallback_text="Choose an action",
        buttons=[
            Button(
                id="approve",
                label="Approve",
                style=Button.Style.SUCCESS,
                action=Button.CallbackAction(data={"request_id": 42}),
            ),
            Button(
                id="docs",
                label="Documentation",
                action=Button.UrlAction(url="https://example.com/docs"),
            ),
        ],
    )


@pytest.mark.asyncio
async def test_wecom_application_sends_action_row_as_template_card():
    class AppClient:
        def __init__(self) -> None:
            self.message = MagicMock()

    client = AppClient()

    await _event(client).send(MessageChain([_row()]))

    client.message.send.assert_called_once()
    args, kwargs = client.message.send.call_args
    assert args == ("100001", "alice")
    payload = kwargs["msg"]
    assert payload["msgtype"] == "template_card"
    card = payload["template_card"]
    assert card["card_type"] == "button_interaction"
    assert card["main_title"] == {"title": "Choose an action"}
    assert card["task_id"].startswith("astrbot_")
    callback_button, url_button = card["button_list"]
    assert callback_button["type"] == 0
    assert callback_button["style"] == 4
    action_id, data = decode_button_callback(callback_button["key"])
    assert action_id == "approve"
    assert data == {"request_id": 42}
    assert url_button == {
        "text": "Documentation",
        "style": 1,
        "type": 1,
        "url": "https://example.com/docs",
    }


@pytest.mark.asyncio
async def test_wecom_customer_service_sends_action_row_as_menu():
    kf_message = MagicMock(spec=WeChatKFMessage)

    class CustomerServiceClient:
        def __init__(self) -> None:
            self.kf_message = kf_message

    await _event(CustomerServiceClient()).send(MessageChain([_row()]))

    kf_message.send_msgmenu.assert_called_once()
    user_id, open_kfid, head, menu, tail = kf_message.send_msgmenu.call_args.args
    assert (user_id, open_kfid, head, tail) == (
        "alice",
        "100001",
        "Choose an action",
        "",
    )
    action_id, data = decode_button_callback(menu[0]["click"]["id"])
    assert action_id == "approve"
    assert data == {"request_id": 42}
    assert menu[1] == {
        "type": "view",
        "view": {
            "url": "https://example.com/docs",
            "content": "Documentation",
        },
    }


@pytest.mark.asyncio
async def test_wecom_template_card_callback_becomes_button_interaction():
    callback = encode_button_callback("approve", {"request_id": 42})
    raw_message = parse_message(
        "<xml>"
        "<ToUserName><![CDATA[corp]]></ToUserName>"
        "<FromUserName><![CDATA[alice]]></FromUserName>"
        "<CreateTime>1700000000</CreateTime>"
        "<MsgType><![CDATA[event]]></MsgType>"
        "<Event><![CDATA[template_card_event]]></Event>"
        f"<EventKey><![CDATA[{callback}]]></EventKey>"
        "<TaskId><![CDATA[task-1]]></TaskId>"
        "<CardType><![CDATA[button_interaction]]></CardType>"
        "<ResponseCode><![CDATA[response-1]]></ResponseCode>"
        "<AgentID>100001</AgentID>"
        "</xml>"
    )
    adapter = object.__new__(WecomPlatformAdapter)
    adapter.agent_id = None
    adapter.handle_msg = AsyncMock()

    message = await adapter.convert_message(raw_message)

    assert message is not None
    assert message.message_str == "approve"
    assert message.message_id == "response-1"
    assert message.session_id == "alice"
    interaction = message.message[0]
    assert isinstance(interaction, ButtonInteraction)
    assert interaction.action_id == "approve"
    assert interaction.data == {"request_id": 42}
    assert interaction.interaction_id == "response-1"
    assert interaction.source_message_id == "task-1"
    adapter.handle_msg.assert_awaited_once_with(message)


@pytest.mark.asyncio
async def test_wecom_foreign_customer_service_menu_stays_plain_text():
    adapter = object.__new__(WecomPlatformAdapter)
    adapter._wechat_kf_seen_text_messages = {}
    adapter.handle_msg = AsyncMock()

    message = await adapter.convert_wechat_kf_message(
        {
            "msgtype": "text",
            "external_userid": "customer-1",
            "open_kfid": "kf-1",
            "msgid": "click-2",
            "text": {"content": "Another menu", "menu_id": "foreign-menu"},
        }
    )

    assert message is not None
    assert message.message_str == "Another menu"
    assert len(message.message) == 1
    assert isinstance(message.message[0], Plain)
    assert message.message[0].text == "Another menu"
    adapter.handle_msg.assert_awaited_once_with(message)


@pytest.mark.asyncio
async def test_wecom_expired_menu_does_not_become_regular_message(monkeypatch):
    from astrbot.core.platform import button_interaction

    clock = [100.0]
    monkeypatch.setattr(button_interaction.time, "time", lambda: clock[0])
    adapter = object.__new__(WecomPlatformAdapter)
    adapter.handle_msg = AsyncMock()
    callback = encode_button_callback("approve", expires_at=160)
    clock[0] = 160.0

    message = await adapter.convert_wechat_kf_message(
        {
            "msgtype": "text",
            "external_userid": "customer-1",
            "open_kfid": "kf-1",
            "msgid": "click-1",
            "text": {"content": "Approve", "menu_id": callback},
        }
    )

    assert isinstance(message.message[0], ButtonInteraction)
    assert message.message[0].callback_data == callback
    adapter.handle_msg.assert_awaited_once_with(message)


@pytest.mark.asyncio
async def test_wecom_customer_service_menu_click_becomes_button_interaction():
    adapter = object.__new__(WecomPlatformAdapter)
    adapter._wechat_kf_seen_text_messages = {}
    adapter.handle_msg = AsyncMock()
    callback = encode_button_callback("approve", {"request_id": 42})

    message = await adapter.convert_wechat_kf_message(
        {
            "msgtype": "text",
            "external_userid": "customer-1",
            "open_kfid": "kf-1",
            "msgid": "click-1",
            "text": {"content": "Approve", "menu_id": callback},
        }
    )

    assert message is not None
    assert message.message_str == "approve"
    interaction = message.message[0]
    assert isinstance(interaction, ButtonInteraction)
    assert interaction.action_id == "approve"
    assert interaction.data == {"request_id": 42}
    assert interaction.interaction_id == "click-1"
    assert interaction.source_message_id is None
    adapter.handle_msg.assert_awaited_once_with(message)


@pytest.mark.asyncio
@pytest.mark.parametrize("queue_full", [False, True])
async def test_wecom_webhook_reports_event_queue_admission(monkeypatch, queue_full):
    event_queue = EventQueue(maxsize=8)
    if queue_full:
        for _ in range(7):
            event_queue.put_nowait(SimpleNamespace(event_kind="message"))

    adapter = object.__new__(WecomPlatformAdapter)
    adapter._event_queue = event_queue
    event = MagicMock()
    event.get_platform_id.return_value = "wecom"
    event.unified_msg_origin = "wecom:friend:alice"
    adapter.create_event = MagicMock(return_value=event)
    message = _message()

    async def callback(_parsed_message):
        return await adapter.handle_msg(message)

    server = object.__new__(WecomServer)
    server.crypto = MagicMock()
    server.crypto.decrypt_message.return_value = "<xml/>"
    server.callback = callback
    monkeypatch.setattr(
        wecom_adapter_module, "parse_message", MagicMock(return_value=object())
    )

    class Request:
        args = {
            "msg_signature": "signature",
            "timestamp": "123",
            "nonce": "nonce",
        }

        async def get_data(self):
            return b"<xml/>"

    response = await server.handle_callback(Request())

    if queue_full:
        assert response.status_code == 503
        assert event.trace.record.call_args.kwargs["status"] == "overloaded"
        assert event_queue.rejected_count == 1
    else:
        assert response == "success"
        assert event_queue.qsize() == 1
