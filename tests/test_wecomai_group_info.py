from unittest.mock import AsyncMock, Mock

import pytest

from astrbot.api.event import MessageChain

from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_adapter import (
    WecomAIBotAdapter,
)
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_event import (
    WecomAIBotMessageEvent,
)
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_queue_mgr import (
    WecomAIQueueMgr,
)
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_server import (
    WecomAIBotServer,
)
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_utils import (
    WecomAIBotConstants,
)


@pytest.mark.asyncio
async def test_wecomai_group_message_includes_chat_id():
    adapter = WecomAIBotAdapter.__new__(WecomAIBotAdapter)
    adapter.bot_name = "AstrBot"
    adapter.encoding_aes_key = ""
    payload = {
        "message_data": {
            "chattype": "group",
            "chatid": "group-chat-1",
            "from": {"userid": "sender"},
            "msgtype": "text",
            "text": {"content": "hello"},
        },
        "session_id": "wecomai:group-chat-1",
    }

    message = await adapter.convert_message(payload)

    assert message.group is not None
    assert message.group.group_id == "group-chat-1"

    event = WecomAIBotMessageEvent(
        message_str=message.message_str,
        message_obj=message,
        platform_meta=PlatformMetadata(
            name="wecom_ai_bot",
            description="WeCom AI Bot",
            id="wecom-ai-bot",
        ),
        session_id=message.session_id,
        api_client=None,
        queue_mgr=WecomAIQueueMgr(),
    )
    assert await event.get_group() is message.group


@pytest.mark.asyncio
async def test_wecomai_overload_sends_user_visible_terminal():
    adapter = WecomAIBotAdapter.__new__(WecomAIBotAdapter)
    event = Mock()
    error_message = MessageChain().message(
        "AstrBot is busy processing messages. Please try again shortly."
    )
    event.plain_result.return_value = error_message
    event.send = AsyncMock()
    adapter.create_event = Mock(return_value=event)
    adapter.commit_event = Mock(return_value=False)

    await adapter.handle_msg(object())

    assert event.send.await_args_list[0].args == (error_message,)
    assert event.send.await_args_list[1].args[0].chain == []


@pytest.mark.asyncio
async def test_wecomai_webhook_rejection_returns_retryable_status():
    adapter = WecomAIBotAdapter.__new__(WecomAIBotAdapter)
    adapter.api_client = Mock()
    adapter.queue_mgr = WecomAIQueueMgr()
    adapter.only_use_webhook_url_to_send = False
    adapter.initial_respond_text = ""
    adapter.convert_message = AsyncMock(return_value=object())
    adapter.handle_msg = AsyncMock(return_value=False)

    server = WecomAIBotServer.__new__(WecomAIBotServer)
    server.message_handler = adapter._process_message
    server.api_client = Mock()
    server.api_client.decrypt_message = AsyncMock(
        return_value=(
            WecomAIBotConstants.SUCCESS,
            {
                "msgtype": "text",
                "chattype": "single",
                "from": {"userid": "user-1"},
                "text": {"content": "hello"},
            },
        )
    )

    class Request:
        args = {
            "msg_signature": "signature",
            "timestamp": "123",
            "nonce": "nonce",
        }

        async def get_data(self):
            return b"encrypted"

    response = await server.handle_callback(Request())

    assert response[1] == 503
    assert response[0] == (
        "AstrBot is busy processing messages. Please try again shortly."
    )
    adapter.handle_msg.assert_awaited_once_with(
        adapter.convert_message.return_value,
        report_overload=False,
    )
    assert not adapter.queue_mgr.pending_responses


@pytest.mark.asyncio
async def test_wecomai_handle_msg_does_not_swallow_creation_errors():
    adapter = WecomAIBotAdapter.__new__(WecomAIBotAdapter)
    adapter.create_event = Mock(side_effect=RuntimeError("event creation failed"))

    with pytest.raises(RuntimeError, match="event creation failed"):
        await adapter.handle_msg(object())
