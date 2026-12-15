import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import dingtalk_stream
import pytest

from astrbot.api.message_components import (
    ActionRow,
    At,
    Button,
    ButtonInteraction,
    Plain,
)
from astrbot.core.message.message_event_result import MessageChain
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.button_interaction import (
    decode_button_callback,
    encode_button_callback,
)
from astrbot.core.platform.message_session import MessageSession
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.platform.sources.dingtalk import dingtalk_adapter
from astrbot.core.platform.sources.dingtalk.dingtalk_adapter import (
    DINGTALK_BUTTON_CARD_TEMPLATE_ID,
    DINGTALK_RECONNECT_INITIAL_DELAY,
    DINGTALK_RECONNECT_MAX_DELAY,
    DingtalkPlatformAdapter,
    _dingtalk_reconnect_delay,
)
from astrbot.core.platform.sources.dingtalk.dingtalk_event import (
    DingtalkMessageEvent,
)


def _dingtalk_group_message(**payload) -> dingtalk_stream.ChatbotMessage:
    """Build a DingTalk group callback message for adapter tests.

    Args:
        **payload: Callback fields that vary between test cases.

    Returns:
        A parsed DingTalk chatbot message.
    """
    return dingtalk_stream.ChatbotMessage.from_dict(
        {
            "conversationId": "conversation",
            "conversationType": "2",
            "createAt": 1_700_000_000_000,
            "msgId": "message",
            "senderId": "sender",
            "senderNick": "sender",
            "chatbotUserId": "bot",
            **payload,
        }
    )


@pytest.mark.parametrize(
    ("retry_count", "expected"),
    [
        (0, DINGTALK_RECONNECT_INITIAL_DELAY),
        (-1, DINGTALK_RECONNECT_INITIAL_DELAY),
        (1, 10),
        (2, 20),
        (3, 40),
        (4, 80),
        (20, DINGTALK_RECONNECT_MAX_DELAY),
    ],
)
def test_dingtalk_reconnect_delay_backs_off_and_is_clamped(retry_count, expected):
    assert _dingtalk_reconnect_delay(retry_count) == expected


def test_message_chain_plain_text_extracts_text_only():
    assert (
        DingtalkPlatformAdapter._message_chain_plain_text(
            MessageChain([Plain("hello"), Plain(" world")])
        )
        == "hello world"
    )
    assert (
        DingtalkPlatformAdapter._message_chain_plain_text(
            MessageChain([Plain("hello"), At(qq="user-id")])
        )
        is None
    )
    assert DingtalkPlatformAdapter._message_chain_plain_text(MessageChain()) is None


@pytest.mark.asyncio
async def test_send_by_session_prefers_card_for_plain_text(monkeypatch):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot-code"
    adapter.config = {"id": "dingtalk"}
    adapter.send_plain_text_as_card = True
    adapter.send_text_card_by_session = AsyncMock(return_value=True)
    adapter.send_message_chain_to_group = AsyncMock()
    base_send_calls = []

    async def base_send(self, session, message_chain):
        base_send_calls.append((self, session, message_chain))

    monkeypatch.setattr(dingtalk_adapter.Platform, "send_by_session", base_send)

    session = MessageSession("dingtalk", MessageType.GROUP_MESSAGE, "conversation-id")
    message = MessageChain([Plain("card content")])

    await adapter.send_by_session(session, message)

    adapter.send_text_card_by_session.assert_awaited_once_with(session, "card content")
    adapter.send_message_chain_to_group.assert_not_awaited()
    assert base_send_calls == [(adapter, session, message)]


@pytest.mark.asyncio
async def test_send_by_session_falls_back_when_card_send_fails(monkeypatch):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot-code"
    adapter.config = {"id": "dingtalk"}
    adapter.send_plain_text_as_card = True
    adapter.send_text_card_by_session = AsyncMock(return_value=False)
    adapter.send_message_chain_to_group = AsyncMock()
    base_send_calls = []

    async def base_send(self, session, message_chain):
        base_send_calls.append((self, session, message_chain))

    monkeypatch.setattr(dingtalk_adapter.Platform, "send_by_session", base_send)

    session = MessageSession("dingtalk", MessageType.GROUP_MESSAGE, "conversation-id")
    message = MessageChain([Plain("fallback content")])

    await adapter.send_by_session(session, message)

    adapter.send_text_card_by_session.assert_awaited_once_with(
        session,
        "fallback content",
    )
    adapter.send_message_chain_to_group.assert_awaited_once_with(
        open_conversation_id="conversation-id",
        robot_code="robot-code",
        message_chain=message,
    )
    assert base_send_calls == [(adapter, session, message)]


@pytest.mark.asyncio
async def test_send_by_session_keeps_plain_text_normal_when_card_toggle_is_off(
    monkeypatch,
):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot-code"
    adapter.config = {"id": "dingtalk"}
    adapter.send_plain_text_as_card = False
    adapter.send_text_card_by_session = AsyncMock()
    adapter.send_message_chain_to_group = AsyncMock()
    base_send_calls = []

    async def base_send(self, session, message_chain):
        base_send_calls.append((self, session, message_chain))

    monkeypatch.setattr(dingtalk_adapter.Platform, "send_by_session", base_send)

    session = MessageSession("dingtalk", MessageType.GROUP_MESSAGE, "conversation-id")
    message = MessageChain([Plain("normal content")])

    await adapter.send_by_session(session, message)

    adapter.send_text_card_by_session.assert_not_awaited()
    adapter.send_message_chain_to_group.assert_awaited_once_with(
        open_conversation_id="conversation-id",
        robot_code="robot-code",
        message_chain=message,
    )
    assert base_send_calls == [(adapter, session, message)]


@pytest.mark.asyncio
async def test_send_by_session_keeps_mixed_messages_on_normal_path(monkeypatch):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot-code"
    adapter.config = {"id": "dingtalk"}
    adapter.send_plain_text_as_card = True
    adapter.send_text_card_by_session = AsyncMock()
    adapter.send_message_chain_to_group = AsyncMock()
    base_send_calls = []

    async def base_send(self, session, message_chain):
        base_send_calls.append((self, session, message_chain))

    monkeypatch.setattr(dingtalk_adapter.Platform, "send_by_session", base_send)

    session = MessageSession("dingtalk", MessageType.GROUP_MESSAGE, "conversation-id")
    message = MessageChain([Plain("hello"), At(qq="user-id")])

    await adapter.send_by_session(session, message)

    adapter.send_text_card_by_session.assert_not_awaited()
    adapter.send_message_chain_to_group.assert_awaited_once_with(
        open_conversation_id="conversation-id",
        robot_code="robot-code",
        message_chain=message,
    )
    assert base_send_calls == [(adapter, session, message)]


@pytest.mark.asyncio
async def test_proactive_card_is_created_then_finalized(monkeypatch):
    class FakeResponse:
        status = 200

        async def text(self):
            return "{}"

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

    class FakeSession:
        def __init__(self):
            self.post_calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        def post(self, url, **kwargs):
            self.post_calls.append((url, kwargs))
            return FakeResponse()

    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.card_template_id = "template-id"
    adapter.card_content_key = "content"
    adapter.client_id = "robot-code"
    adapter.get_access_token = AsyncMock(return_value="access-token")
    adapter._finalize_proactive_card = AsyncMock(return_value=True)
    http_session = FakeSession()
    monkeypatch.setattr(
        dingtalk_adapter.aiohttp,
        "ClientSession",
        lambda: http_session,
    )

    session = MessageSession("dingtalk", MessageType.GROUP_MESSAGE, "conversation-id")
    result = await adapter.send_text_card_by_session(session, "future task result")

    assert result is True
    _, post_kwargs = http_session.post_calls[0]
    assert post_kwargs["json"]["cardData"]["cardParamMap"] == {"content": ""}
    out_track_id = post_kwargs["json"]["outTrackId"]
    adapter._finalize_proactive_card.assert_awaited_once_with(
        http_session=http_session,
        access_token="access-token",
        out_track_id=out_track_id,
        content="future task result",
    )


@pytest.mark.asyncio
async def test_proactive_card_animation_streams_full_content_in_steps(monkeypatch):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.animate_proactive_card = True
    adapter.card_update_interval = 0.35
    adapter._put_card_streaming_content = AsyncMock(return_value=True)
    sleep = AsyncMock()
    monkeypatch.setattr(dingtalk_adapter.asyncio, "sleep", sleep)
    http_session = object()
    content = "abcdefghijklmnopqrstuvwxyz1234"

    result = await adapter._finalize_proactive_card(
        http_session=http_session,
        access_token="access-token",
        out_track_id="out-track-id",
        content=content,
    )

    assert result is True
    assert adapter._put_card_streaming_content.await_args_list == [
        call(
            http_session=http_session,
            access_token="access-token",
            out_track_id="out-track-id",
            content="",
            is_final=False,
        ),
        call(
            http_session=http_session,
            access_token="access-token",
            out_track_id="out-track-id",
            content=content[:8],
            is_final=False,
        ),
        call(
            http_session=http_session,
            access_token="access-token",
            out_track_id="out-track-id",
            content=content[:16],
            is_final=False,
        ),
        call(
            http_session=http_session,
            access_token="access-token",
            out_track_id="out-track-id",
            content=content[:24],
            is_final=False,
        ),
        call(
            http_session=http_session,
            access_token="access-token",
            out_track_id="out-track-id",
            content=content,
            is_final=True,
        ),
    ]
    assert sleep.await_count == 4


@pytest.mark.asyncio
async def test_proactive_card_animation_can_be_disabled():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.animate_proactive_card = False
    adapter._put_card_streaming_content = AsyncMock(return_value=True)
    http_session = object()

    result = await adapter._finalize_proactive_card(
        http_session=http_session,
        access_token="access-token",
        out_track_id="out-track-id",
        content="complete result",
    )

    assert result is True
    adapter._put_card_streaming_content.assert_awaited_once_with(
        http_session=http_session,
        access_token="access-token",
        out_track_id="out-track-id",
        content="complete result",
        is_final=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("update_succeeded", "session_retained"),
    [(True, False), (False, True)],
)
async def test_final_message_card_update_tracks_failure_for_cleanup(
    monkeypatch,
    update_succeeded,
    session_retained,
):
    class FakeClientSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter._card_sessions = {"card-token": "card-instance-id"}
    adapter.get_access_token = AsyncMock(return_value="access-token")
    adapter._put_card_streaming_content = AsyncMock(
        return_value=update_succeeded,
    )
    http_session = FakeClientSession()
    monkeypatch.setattr(
        dingtalk_adapter.aiohttp,
        "ClientSession",
        lambda: http_session,
    )

    result = await adapter.send_card_message(
        card_token="card-token",
        content="complete result",
        is_final=True,
    )

    assert result is update_succeeded
    assert ("card-token" in adapter._card_sessions) is session_retained
    adapter._put_card_streaming_content.assert_awaited_once_with(
        http_session=http_session,
        access_token="access-token",
        out_track_id="card-instance-id",
        content="complete result",
        is_final=True,
    )


@pytest.mark.asyncio
async def test_mark_message_card_failed_updates_status_and_cleans_session(
    monkeypatch,
):
    captured = {}

    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        async def text(self):
            return ""

    class FakeClientSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

        def put(self, url, headers, json, **kwargs):
            captured.update(url=url, headers=headers, json=json)
            return FakeResponse()

    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.card_content_key = "content"
    adapter._card_sessions = {"card-token": "card-instance-id"}
    adapter.get_access_token = AsyncMock(return_value="access-token")
    monkeypatch.setattr(
        dingtalk_adapter.aiohttp,
        "ClientSession",
        FakeClientSession,
    )

    result = await adapter.mark_message_card_failed(
        card_token="card-token",
        content="fallback notice",
    )

    assert result is True
    assert "card-token" not in adapter._card_sessions
    assert captured["url"] == "https://api.dingtalk.com/v1.0/card/instances"
    assert captured["json"] == {
        "outTrackId": "card-instance-id",
        "cardData": {
            "cardParamMap": {
                "content": "fallback notice",
                "flowStatus": dingtalk_stream.AICardStatus.FAILED.value,
            },
        },
    }


@pytest.mark.asyncio
async def test_event_streams_accumulated_content_without_consuming_generator(
    monkeypatch,
):
    adapter = SimpleNamespace(
        card_template_id="template-id",
        card_update_interval=0.35,
        create_message_card=AsyncMock(return_value="card-token"),
        send_card_message=AsyncMock(return_value=True),
        send_message_chain_with_incoming=AsyncMock(),
    )
    event = DingtalkMessageEvent.__new__(DingtalkMessageEvent)
    event.adapter = adapter
    event.message_obj = SimpleNamespace(
        raw_message=SimpleNamespace(conversation_type="2"),
        message_id="message-id",
    )
    base_stream_calls = []

    async def base_send_streaming(self, generator, use_fallback=False):
        base_stream_calls.append((self, generator, use_fallback))

    monkeypatch.setattr(
        AstrMessageEvent,
        "send_streaming",
        base_send_streaming,
    )

    yielded = []

    async def generate():
        for text in ("first", " second"):
            yielded.append(text)
            yield MessageChain([Plain(text)])

    generator = generate()
    await event.send_streaming(generator, use_fallback=True)

    assert yielded == ["first", " second"]
    assert base_stream_calls == [(event, generator, True)]
    assert adapter.send_card_message.await_args_list == [
        call(card_token="card-token", content="first", is_final=False),
        call(card_token="card-token", content="first second", is_final=True),
    ]
    adapter.send_message_chain_with_incoming.assert_not_awaited()


@pytest.mark.asyncio
async def test_event_card_send_does_not_duplicate_normal_message(monkeypatch):
    adapter = SimpleNamespace(
        send_plain_text_as_card=True,
        _message_chain_plain_text=lambda message: message.chain[0].text,
        send_text_card_with_incoming=AsyncMock(return_value=True),
        send_message_chain_with_incoming=AsyncMock(),
    )
    incoming_message = SimpleNamespace(conversation_type="2")
    event = DingtalkMessageEvent.__new__(DingtalkMessageEvent)
    event.adapter = adapter
    event.message_obj = SimpleNamespace(
        raw_message=incoming_message,
        message_id="message-id",
    )
    base_send = AsyncMock()
    monkeypatch.setattr(AstrMessageEvent, "send", base_send)
    message = MessageChain([Plain("card content")])

    await event.send(message)

    adapter.send_text_card_with_incoming.assert_awaited_once_with(
        incoming_message=incoming_message,
        message_id="message-id",
        content="card content",
    )
    adapter.send_message_chain_with_incoming.assert_not_awaited()
    base_send.assert_awaited_once_with(message)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("use_card", [False, True])
@pytest.mark.parametrize(
    "message_type",
    [MessageType.GROUP_MESSAGE, MessageType.FRIEND_MESSAGE],
)
async def test_card_callback_reply_preserves_session_routing(
    monkeypatch, streaming, use_card, message_type
):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot-code"
    adapter.card_template_id = "template-id"
    adapter.send_plain_text_as_card = use_card
    adapter.create_message_card = AsyncMock()
    adapter.send_text_card_with_incoming = AsyncMock()
    adapter.send_text_card_by_session = AsyncMock(return_value=True)
    adapter.send_message_chain_with_incoming = AsyncMock()
    adapter.send_message_chain_to_group = AsyncMock()
    adapter.send_message_chain_to_user = AsyncMock()
    adapter._get_sender_staff_id = AsyncMock(return_value="staff-id")
    monkeypatch.setattr(dingtalk_adapter.Platform, "send_by_session", AsyncMock())
    base_send = AsyncMock()
    monkeypatch.setattr(AstrMessageEvent, "send", base_send)
    monkeypatch.setattr(AstrMessageEvent, "send_streaming", AsyncMock())

    event = DingtalkMessageEvent.__new__(DingtalkMessageEvent)
    event.adapter = adapter
    event.platform_meta = SimpleNamespace(id="dingtalk")
    event.session = MessageSession("dingtalk", message_type, "conversation-id")
    event.message_obj = SimpleNamespace(
        raw_message=dingtalk_stream.CallbackMessage(),
        message_id="interaction-id",
        type=message_type,
    )
    if streaming:

        async def generate():
            yield MessageChain([Plain("complete")])
            yield MessageChain([Plain(" result")])

        await event.send_streaming(generate())
    else:
        await event.send(MessageChain([Plain("complete result")]))

    adapter.create_message_card.assert_not_awaited()
    adapter.send_text_card_with_incoming.assert_not_awaited()
    adapter.send_message_chain_with_incoming.assert_not_awaited()
    base_send.assert_awaited_once()
    if use_card:
        adapter.send_text_card_by_session.assert_awaited_once_with(
            MessageSession("dingtalk", message_type, "conversation-id"),
            "complete result",
        )
        adapter.send_message_chain_to_group.assert_not_awaited()
        adapter.send_message_chain_to_user.assert_not_awaited()
    else:
        adapter.send_text_card_by_session.assert_not_awaited()
        if message_type == MessageType.GROUP_MESSAGE:
            adapter.send_message_chain_to_group.assert_awaited_once_with(
                open_conversation_id="conversation-id",
                robot_code="robot-code",
                message_chain=base_send.await_args.args[0],
            )
            adapter.send_message_chain_to_user.assert_not_awaited()
        else:
            adapter.send_message_chain_to_user.assert_awaited_once_with(
                staff_id="staff-id",
                robot_code="robot-code",
                message_chain=base_send.await_args.args[0],
            )
            adapter.send_message_chain_to_group.assert_not_awaited()


@pytest.mark.asyncio
async def test_event_falls_back_to_normal_message_when_card_finalize_fails(
    monkeypatch,
):
    adapter = SimpleNamespace(
        card_template_id="template-id",
        card_update_interval=0.35,
        create_message_card=AsyncMock(return_value="card-token"),
        send_card_message=AsyncMock(side_effect=[False, False]),
        mark_message_card_failed=AsyncMock(return_value=True),
        send_message_chain_with_incoming=AsyncMock(),
    )
    incoming_message = SimpleNamespace(conversation_type="2")
    event = DingtalkMessageEvent.__new__(DingtalkMessageEvent)
    event.adapter = adapter
    event.message_obj = SimpleNamespace(
        raw_message=incoming_message,
        message_id="message-id",
    )
    base_send = AsyncMock()
    base_send_streaming = AsyncMock()
    monkeypatch.setattr(AstrMessageEvent, "send", base_send)
    monkeypatch.setattr(AstrMessageEvent, "send_streaming", base_send_streaming)

    async def generate():
        yield MessageChain([Plain("first")])
        yield MessageChain([Plain(" second")])

    await event.send_streaming(generate())

    adapter.mark_message_card_failed.assert_awaited_once_with(
        card_token="card-token",
        content="卡片输出失败，完整回复已通过普通消息发送。",
    )
    adapter.send_message_chain_with_incoming.assert_awaited_once()
    fallback = adapter.send_message_chain_with_incoming.await_args.kwargs
    assert fallback["incoming_message"] is incoming_message
    assert len(fallback["message_chain"].chain) == 1
    assert fallback["message_chain"].chain[0].text == "first second"
    base_send.assert_awaited_once_with(fallback["message_chain"])


@pytest.mark.asyncio
async def test_send_text_card_with_incoming_marks_card_failed_on_finalize_failure():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.card_template_id = "template-id"
    adapter.create_message_card = AsyncMock(return_value="card-instance-id")
    adapter.send_card_message = AsyncMock(return_value=False)
    adapter.mark_message_card_failed = AsyncMock(return_value=True)
    incoming_message = SimpleNamespace(conversation_type="2")

    result = await adapter.send_text_card_with_incoming(
        incoming_message=incoming_message,
        message_id="message-id",
        content="plain reply",
    )

    assert result is False
    adapter.mark_message_card_failed.assert_awaited_once_with(
        card_token="card-instance-id",
        content=dingtalk_adapter.DINGTALK_CARD_FALLBACK_NOTICE,
    )


@pytest.mark.asyncio
async def test_create_message_card_isolates_sessions_for_same_message_id(monkeypatch):
    created_ids = iter(["instance-1", "instance-2"])

    class FakeAICardReplier:
        def __init__(self, client, incoming_message):
            self.client = client
            self.incoming_message = incoming_message

        async def async_create_and_deliver_card(self, template_id, card_data):
            return next(created_ids)

    monkeypatch.setattr(
        dingtalk_adapter.dingtalk_stream,
        "AICardReplier",
        FakeAICardReplier,
    )
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.card_template_id = "template-id"
    adapter.card_content_key = "content"
    adapter.client_ = object()
    adapter._card_sessions = {}
    incoming_message = SimpleNamespace(conversation_type="2")

    token_1 = await adapter.create_message_card("same-msg-id", incoming_message)
    token_2 = await adapter.create_message_card("same-msg-id", incoming_message)

    assert token_1 == "instance-1"
    assert token_2 == "instance-2"
    assert adapter._card_sessions == {
        "instance-1": "instance-1",
        "instance-2": "instance-2",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_interrupted_stream_marks_partial_card_failed(
    monkeypatch, error,
):
    adapter = SimpleNamespace(
        card_template_id="template-id",
        card_update_interval=0.35,
        create_message_card=AsyncMock(return_value="card-token"),
        send_card_message=AsyncMock(return_value=True),
        mark_message_card_failed=AsyncMock(return_value=True),
        send_message_chain_with_incoming=AsyncMock(),
    )
    event = DingtalkMessageEvent.__new__(DingtalkMessageEvent)
    event.adapter = adapter
    event.message_obj = SimpleNamespace(
        raw_message=SimpleNamespace(conversation_type="2"),
        message_id="message-id",
    )
    monkeypatch.setattr(AstrMessageEvent, "send_streaming", AsyncMock())

    async def broken_generator():
        yield MessageChain([Plain("partial")])
        raise error("stream interrupted")

    with pytest.raises(error, match="stream interrupted"):
        await event.send_streaming(broken_generator())

    assert not any(c.kwargs["is_final"] for c in adapter.send_card_message.await_args_list)
    adapter.mark_message_card_failed.assert_awaited_once_with(
        card_token="card-token",
        content="回复生成中断，请重试。",
    )
    adapter.send_message_chain_with_incoming.assert_not_awaited()


@pytest.mark.asyncio
async def test_dingtalk_reconnect_delay_wakes_on_terminate(monkeypatch):
    class ObservedEvent:
        def __init__(self) -> None:
            self._event = threading.Event()
            self.wait_started = threading.Event()
            self.wait_timeout: float | None = None

        def is_set(self) -> bool:
            return self._event.is_set()

        def set(self) -> None:
            self._event.set()

        def wait(self, timeout: float | None = None) -> bool:
            self.wait_timeout = timeout
            self.wait_started.set()
            return self._event.wait(timeout)

    class FailingClient:
        websocket = None

        async def start(self) -> None:
            raise RuntimeError("connect failed")

    terminated_event = ObservedEvent()
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_ = FailingClient()
    adapter._shutdown_event = threading.Event()
    adapter._terminated_event = terminated_event

    monkeypatch.setattr(dingtalk_adapter, "_dingtalk_reconnect_delay", lambda _: 60)

    run_task = asyncio.create_task(adapter.run())
    try:
        wait_started = await asyncio.to_thread(terminated_event.wait_started.wait, 1)
        assert wait_started
        assert terminated_event.wait_timeout == 60

        await adapter.terminate()
        await asyncio.wait_for(run_task, timeout=1)
    finally:
        if not run_task.done():
            await adapter.terminate()
            run_task.cancel()
            await asyncio.gather(run_task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("use_markdown", "expected_key", "expected_param"),
    [
        (None, "sampleMarkdown", {"title": "AstrBot", "text": "first\nsecond"}),
        (False, "sampleText", {"content": "first\nsecond"}),
    ],
)
async def test_dingtalk_text_respects_markdown_mode(
    use_markdown,
    expected_key,
    expected_param,
):
    sent = []
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)

    async def capture_message(open_conversation_id, robot_code, msg_key, msg_param):
        sent.append((open_conversation_id, robot_code, msg_key, msg_param))

    adapter._send_group_message = capture_message
    chain = MessageChain().message("first\nsecond").use_markdown(use_markdown)

    await adapter._send_message_chain("group", "conversation", "robot", chain)

    assert sent == [("conversation", "robot", expected_key, expected_param)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {
            "atUsers": [{"dingtalkId": "bot"}],
            "isInAtList": True,
            "msgtype": "text",
            "text": {"content": " /server"},
        },
        {
            "atUsers": [{"dingtalkId": "bot"}],
            "isInAtList": True,
            "msgtype": "richText",
            "content": {
                "richText": [
                    {"text": "@ExampleBot"},
                    {"text": "/server"},
                ]
            },
        },
    ],
)
async def test_dingtalk_self_mention_produces_consistent_command_text(payload):
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)

    result = await adapter.convert_msg(_dingtalk_group_message(**payload))

    assert result.message_str == "/server"
    assert len(result.message) == 2
    assert isinstance(result.message[0], At)
    assert result.message[0].qq == "bot"
    assert isinstance(result.message[1], Plain)
    assert result.message[1].text == "/server"


@pytest.mark.asyncio
async def test_dingtalk_group_message_includes_available_group_details():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    message = _dingtalk_group_message(
        conversationTitle="AstrBot Group",
        isAdmin=True,
        msgtype="text",
        text={"content": "hello"},
    )

    result = await adapter.convert_msg(message)

    assert result.group is not None
    assert result.group.group_id == "conversation"
    assert result.group.group_name == "AstrBot Group"
    assert result.group.group_admins is None

    event = DingtalkMessageEvent(
        result.message_str,
        result,
        PlatformMetadata(name="dingtalk", description="DingTalk", id="dingtalk"),
        result.session_id,
    )
    assert await event.get_group() is result.group


@pytest.mark.asyncio
async def test_dingtalk_rich_text_preserves_non_self_mention_text():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    message = _dingtalk_group_message(
        atUsers=[{"dingtalkId": "another-user"}],
        isInAtList=False,
        msgtype="richText",
        content={
            "richText": [
                {"text": "@AnotherUser"},
                {"text": "/server"},
            ]
        },
    )

    result = await adapter.convert_msg(message)

    assert result.message_str == "@AnotherUser/server"
    assert len(result.message) == 3
    assert isinstance(result.message[0], At)
    assert result.message[0].qq == "another-user"
    assert isinstance(result.message[1], Plain)
    assert result.message[1].text == "@AnotherUser"
    assert isinstance(result.message[2], Plain)
    assert result.message[2].text == "/server"


@pytest.mark.asyncio
async def test_dingtalk_rich_text_preserves_other_leading_mention():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    message = _dingtalk_group_message(
        atUsers=[{"dingtalkId": "another-user"}, {"dingtalkId": "bot"}],
        isInAtList=True,
        msgtype="richText",
        content={
            "richText": [
                {"text": "@AnotherUser"},
                {"text": "@ExampleBot"},
                {"text": "/server"},
            ]
        },
    )

    result = await adapter.convert_msg(message)

    assert result.message_str == "@AnotherUser@ExampleBot/server"
    assert isinstance(result.message[0], At)
    assert result.message[0].qq == "another-user"
    assert isinstance(result.message[1], At)
    assert result.message[1].qq == "bot"
    assert isinstance(result.message[2], Plain)
    assert result.message[2].text == "@AnotherUser"


def test_dingtalk_card_callback_converts_to_button_interaction():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot"
    callback = dingtalk_stream.CallbackMessage()
    callback.headers.message_id = "interaction"
    callback.headers.time = 1_700_000_000_000
    callback.data = {
        "userId": "user",
        "spaceType": "IM_GROUP",
        "spaceId": "conversation",
        "outTrackId": "card-instance",
        "content": json.dumps(
            {
                "cardPrivateData": {
                    "actionIds": [encode_button_callback("approve", {"item": 1})]
                }
            }
        ),
    }

    result = adapter.convert_card_callback(callback)

    assert result is not None
    assert result.session_id == "conversation"
    assert result.group_id == "conversation"
    assert result.message_str == "approve"
    assert result.message_id == "interaction"
    assert result.timestamp == 1_700_000_000
    assert len(result.message) == 1
    interaction = result.message[0]
    assert isinstance(interaction, ButtonInteraction)
    assert interaction.action_id == "approve"
    assert interaction.data == {"item": 1}
    assert interaction.source_message_id == "card-instance"


def test_dingtalk_card_callback_resolves_payload_from_action_params():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    adapter.client_id = "robot"
    callback = dingtalk_stream.CallbackMessage()
    callback.headers.message_id = "interaction"
    callback.data = {
        "userId": "user",
        "spaceType": "IM_GROUP",
        "spaceId": "conversation",
        "outTrackId": "card-instance",
        "content": json.dumps(
            {
                "cardPrivateData": {
                    "actionIds": ["single_button_node_ocljy2j7wg2"],
                    "params": {
                        "id": encode_button_callback(
                            "approve",
                            {"item": 1},
                        ),
                        "text": "Approve",
                    },
                }
            }
        ),
    }

    result = adapter.convert_card_callback(callback)

    assert result is not None
    interaction = result.message[0]
    assert isinstance(interaction, ButtonInteraction)
    assert interaction.action_id == "approve"
    assert interaction.data == {"item": 1}


def test_dingtalk_card_callback_ignores_foreign_action():
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)
    callback = dingtalk_stream.CallbackMessage()
    callback.data = {
        "content": json.dumps({"cardPrivateData": {"actionIds": ["foreign-action"]}})
    }

    assert adapter.convert_card_callback(callback) is None


@pytest.mark.asyncio
async def test_dingtalk_button_card_maps_callback_and_url_actions(monkeypatch):
    posted = {}

    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def text(self):
            return "OK"

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        def post(self, url, *, headers, json):
            posted.update(url=url, headers=headers, json=json)
            return FakeResponse()

    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)

    async def get_access_token():
        return "token"

    adapter.get_access_token = get_access_token
    monkeypatch.setattr(dingtalk_adapter.aiohttp, "ClientSession", FakeSession)
    rows = [
        ActionRow(
            buttons=[
                Button(
                    id="approve",
                    label="Approve",
                    action=Button.CallbackAction(data={"item": 1}),
                    style=Button.Style.SUCCESS,
                ),
                Button(
                    id="docs",
                    label="Docs",
                    action=Button.UrlAction(url="https://example.com/docs"),
                    style=Button.Style.PRIMARY,
                ),
            ]
        )
    ]

    sent = await adapter._send_button_card(
        "group",
        "conversation",
        "robot",
        "Choose",
        rows,
    )

    assert sent is True
    payload = posted["json"]
    assert payload["cardTemplateId"] == DINGTALK_BUTTON_CARD_TEMPLATE_ID
    assert payload["callbackType"] == "STREAM"
    assert payload["openSpaceId"] == "dtv1.card//IM_GROUP.conversation"
    card_data = payload["cardData"]["cardParamMap"]
    assert card_data["staticMsgContent"] == "Choose"
    buttons = json.loads(card_data["sys_full_json_obj"])["msgButtons"]
    assert decode_button_callback(buttons[0]["id"]) == (
        "approve",
        {"item": 1},
    )
    assert buttons[0]["request"] is True
    assert buttons[0]["color"] == "green"
    assert buttons[1]["url"] == "https://example.com/docs"
    assert buttons[1]["iosUrl"] == "https://example.com/docs"
    assert "request" not in buttons[1]


@pytest.mark.asyncio
async def test_dingtalk_buttons_fall_back_to_markdown_when_card_fails():
    sent = []
    adapter = DingtalkPlatformAdapter.__new__(DingtalkPlatformAdapter)

    async def fail_button_card(**kwargs):
        return False

    async def capture_message(open_conversation_id, robot_code, msg_key, msg_param):
        sent.append((msg_key, msg_param))

    adapter._send_button_card = fail_button_card
    adapter._send_group_message = capture_message
    chain = MessageChain(
        [
            Plain("Choose"),
            ActionRow(
                buttons=[
                    Button(
                        id="approve",
                        label="Approve",
                        action=Button.CallbackAction(data={"item": 1}),
                    ),
                    Button(
                        id="docs",
                        label="Docs",
                        action=Button.UrlAction(url="https://example.com/docs"),
                    ),
                ]
            ),
        ]
    )

    await adapter._send_message_chain("group", "conversation", "robot", chain)

    assert sent == [
        (
            "sampleMarkdown",
            {
                "title": "AstrBot",
                "text": "Choose\n[Approve]\n[Docs](https://example.com/docs)",
            },
        )
    ]
