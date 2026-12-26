"""Tests for WeCom AI Bot scheduled delivery routing."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.api.event import MessageChain
from astrbot.api.message_components import ActionRow, Button, Image, Plain
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.astr_message_event import event_context
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform import Platform
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_adapter import (
    WecomAIBotAdapter,
)
from astrbot.core.platform.sources.wecom_ai_bot.wecomai_utils import (
    format_session_id,
    parse_session_id,
)


@pytest.fixture(autouse=True)
def stub_platform_send(monkeypatch):
    monkeypatch.setattr(Platform, "send_by_session", AsyncMock())


def _adapter(*, connection_mode="long_connection", only_webhook=False):
    adapter = WecomAIBotAdapter.__new__(WecomAIBotAdapter)
    adapter.connection_mode = connection_mode
    adapter.only_use_webhook_url_to_send = only_webhook
    adapter.long_connection_client = (
        SimpleNamespace(
            send_command=AsyncMock(return_value=True),
            gen_req_id=lambda: "request-1",
        )
        if connection_mode == "long_connection"
        else None
    )
    adapter.webhook_client = SimpleNamespace(send_message_chain=AsyncMock())
    adapter.metadata = PlatformMetadata(
        id="wecom",
        name="wecom_ai_bot",
        description="WeCom AI Bot",
    )
    return adapter


def _wakeup_event(session: MessageSession, source: str = "cron") -> AgentWakeupEvent:
    return AgentWakeupEvent(
        context=SimpleNamespace(),
        session=session,
        platform_meta=PlatformMetadata(
            id=session.platform_id,
            name="wecom_ai_bot",
            description="WeCom AI Bot",
        ),
        prompt="Continue the task.",
        source=source,
        source_id="job-1" if source == "cron" else None,
    )


def test_parse_session_id_keeps_wecomai_chat_ids_with_underscores():
    session_id = format_session_id("wecomai", "room_2")
    assert session_id == "wecom_ai_bot_wecomai_room_2"
    assert parse_session_id(session_id) == ("wecomai", "room_2")
    assert parse_session_id("plain-id") == ("user", "plain-id")


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["cron", "background_task", "plugin"])
@pytest.mark.parametrize(
    ("message_type", "chat_id", "expected_chat_type"),
    [
        (MessageType.FRIEND_MESSAGE, "user_2", 1),
        (MessageType.GROUP_MESSAGE, "room_2", 2),
    ],
)
async def test_wakeup_message_targets_selected_conversation(
    source, message_type, chat_id, expected_chat_type
):
    adapter = _adapter()
    session = MessageSession(
        "wecom",
        message_type,
        format_session_id("wecomai", chat_id),
    )
    row = ActionRow(
        fallback_text="Choose an action",
        buttons=[
            Button(
                id="approve",
                label="Approve",
                action=Button.CallbackAction(data={"request_id": 42}),
            ),
        ],
    )
    chain = MessageChain(chain=[Plain("report"), row])

    with event_context(_wakeup_event(session, source)):
        await adapter.send_by_session(session, chain)

    adapter.webhook_client.send_message_chain.assert_not_awaited()
    assert adapter.long_connection_client.send_command.await_count == 2
    markdown_call, card_call = (
        adapter.long_connection_client.send_command.await_args_list
    )
    assert markdown_call.args[:2] == ("aibot_send_msg", "request-1")
    assert markdown_call.args[2] == {
        "msgtype": "markdown",
        "markdown": {"content": "report"},
        "chatid": chat_id,
        "chat_type": expected_chat_type,
    }
    assert card_call.args[2]["msgtype"] == "template_card"
    assert card_call.args[2]["chatid"] == chat_id
    assert card_call.args[2]["chat_type"] == expected_chat_type


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("connection_mode", "only_webhook"),
    [("webhook", False), ("long_connection", True)],
)
async def test_wakeup_delivery_refuses_to_fall_back_to_webhook(
    connection_mode, only_webhook
):
    adapter = _adapter(
        connection_mode=connection_mode,
        only_webhook=only_webhook,
    )
    session = MessageSession(
        "wecom",
        MessageType.FRIEND_MESSAGE,
        format_session_id("wecomai", "user_2"),
    )

    with (
        event_context(_wakeup_event(session)),
        pytest.raises(RuntimeError, match="长连接"),
    ):
        await adapter.send_by_session(session, MessageChain().message("report"))

    adapter.webhook_client.send_message_chain.assert_not_awaited()


@pytest.mark.asyncio
async def test_scheduled_unsupported_component_does_not_send_partial_report():
    adapter = _adapter()
    session = MessageSession(
        "wecom",
        MessageType.GROUP_MESSAGE,
        format_session_id("wecomai", "room_2"),
    )
    chain = MessageChain(chain=[Plain("report"), Image(file="image.png")])

    with (
        event_context(_wakeup_event(session)),
        pytest.raises(ValueError, match="暂不支持"),
    ):
        await adapter.send_by_session(session, chain)

    adapter.long_connection_client.send_command.assert_not_awaited()
    adapter.webhook_client.send_message_chain.assert_not_awaited()


@pytest.mark.asyncio
async def test_multipart_failure_reports_confirmed_parts():
    adapter = _adapter()
    adapter.long_connection_client.send_command.side_effect = [
        True,
        RuntimeError("lost ack"),
    ]
    session = MessageSession(
        "wecom",
        MessageType.GROUP_MESSAGE,
        format_session_id("wecomai", "room_2"),
    )
    row = ActionRow(
        fallback_text="Choose an action",
        buttons=[
            Button(
                id="approve",
                label="Approve",
                action=Button.CallbackAction(data={"request_id": 42}),
            ),
        ],
    )

    with (
        event_context(_wakeup_event(session)),
        pytest.raises(RuntimeError, match=r"第 2/2 段, 已确认 1 段"),
    ):
        await adapter.send_by_session(
            session, MessageChain(chain=[Plain("report"), row])
        )

    assert adapter.long_connection_client.send_command.await_count == 2


@pytest.mark.asyncio
async def test_non_wakeup_proactive_send_keeps_webhook_behavior():
    adapter = _adapter()
    session = MessageSession(
        "wecom",
        MessageType.FRIEND_MESSAGE,
        format_session_id("wecomai", "user_2"),
    )

    await adapter.send_by_session(session, MessageChain().message("ordinary"))

    adapter.webhook_client.send_message_chain.assert_awaited_once()
    adapter.long_connection_client.send_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_wakeup_preserves_plain_text_whitespace():
    adapter = _adapter()
    session = MessageSession(
        "wecom",
        MessageType.GROUP_MESSAGE,
        format_session_id("wecomai", "room_2"),
    )
    row = ActionRow(
        fallback_text="Choose an action",
        buttons=[
            Button(
                id="approve",
                label="Approve",
                action=Button.CallbackAction(data={"request_id": 42}),
            ),
        ],
    )

    with event_context(_wakeup_event(session)):
        await adapter.send_by_session(
            session,
            MessageChain(chain=[Plain("  before "), row, Plain("\tafter\n")]),
        )

    calls = adapter.long_connection_client.send_command.await_args_list
    assert calls[0].args[2]["markdown"]["content"] == "  before "
    assert calls[-1].args[2]["markdown"]["content"] == "\tafter\n"


@pytest.mark.asyncio
async def test_wakeup_closes_and_reopens_code_fence_across_chunks():
    adapter = _adapter()
    session = MessageSession(
        "wecom",
        MessageType.FRIEND_MESSAGE,
        format_session_id("wecomai", "user_2"),
    )
    code_lines = "".join(f"value_{index} = {index}\n" for index in range(600))
    content = f"intro\n```python\n{code_lines}```\n"

    with event_context(_wakeup_event(session)):
        await adapter.send_by_session(session, MessageChain().message(content))

    calls = adapter.long_connection_client.send_command.await_args_list
    chunks = [call.args[2]["markdown"]["content"] for call in calls]
    assert len(chunks) > 1
    assert all(len(chunk.encode("utf-8")) <= 4096 for chunk in chunks)
    assert chunks[0].startswith("intro\n```python\n")
    assert chunks[0].rstrip().endswith("```")
    assert all(chunk.startswith("```python\n") for chunk in chunks[1:])
    assert chunks[-1].rstrip().endswith("```")
    assert sum(chunk.count("value_") for chunk in chunks) == 600
