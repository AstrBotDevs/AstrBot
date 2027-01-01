import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call
from weakref import WeakValueDictionary

import pytest
from aiocqhttp import Event
from aiocqhttp.exceptions import ActionFailed
from quart.testing import WebsocketResponseError

import astrbot.api  # noqa: F401  # Initialize API before platform adapters.
from astrbot.core.message.components import At, File
from astrbot.core.platform.sources.aiocqhttp import (
    aiocqhttp_platform_adapter as adapter_mod,
)
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
    AiocqhttpAdapter,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("message_type", ["group", "private"])
@pytest.mark.parametrize("leading_text", [False, True])
async def test_each_file_segment_resolves_its_own_id(message_type, leading_text):
    segments = [
        {"type": "file", "data": {"file_id": "first", "file": "first.pdf"}},
        {"type": "file", "data": {"file_id": "second", "file": "second.xlsx"}},
    ]
    if leading_text:
        segments.insert(0, {"type": "text", "data": {"text": "Read these"}})
    event = Event.from_payload(
        {
            "post_type": "message",
            "message_type": message_type,
            "self_id": 123,
            "user_id": 456,
            "group_id": 789,
            "sender": {"user_id": 456, "nickname": "Tester"},
            "message_id": 1,
            "message": segments,
        }
    )
    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(
        call_action=AsyncMock(
            side_effect=[
                {"url": "https://example.com/first", "file_name": "first.pdf"},
                {"url": "https://example.com/second", "file_name": "second.xlsx"},
            ]
        )
    )
    result = await adapter._convert_handle_message_event(event)
    extra = {"group_id": 789} if message_type == "group" else {}
    adapter.bot.call_action.assert_has_awaits(
        [
            call(
                action=f"get_{message_type}_file_url",
                file_id=file_id,
                self_id=123,
                **extra,
            )
            for file_id in ["first", "second"]
        ]
    )
    files = [part for part in result.message if isinstance(part, File)]
    assert [(part.name, part.url) for part in files] == [
        ("first.pdf", "https://example.com/first"),
        ("second.xlsx", "https://example.com/second"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("message_type", ["group", "private"])
@pytest.mark.parametrize(
    "url",
    [
        "http://undefined:undefinedundefined&isthumb=0",
        "https://bad host/document.docx",
    ],
)
async def test_invalid_direct_file_url_falls_back_to_file_api(message_type, url):
    event = Event.from_payload(
        {
            "post_type": "message",
            "message_type": message_type,
            "self_id": 123,
            "user_id": 456,
            "group_id": 789,
            "sender": {"user_id": 456, "nickname": "Tester"},
            "message_id": 1,
            "message": [
                {
                    "type": "file",
                    "data": {
                        "file_id": "file-id",
                        "file": "document.docx",
                        "url": url,
                    },
                }
            ],
        }
    )
    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(
        call_action=AsyncMock(
            return_value={
                "url": "https://example.com/document.docx",
                "file_name": "document.docx",
            }
        )
    )

    result = await adapter._convert_handle_message_event(event)

    extra = {"group_id": 789} if message_type == "group" else {}
    adapter.bot.call_action.assert_awaited_once_with(
        action=f"get_{message_type}_file_url",
        file_id="file-id",
        self_id=123,
        **extra,
    )
    files = [part for part in result.message if isinstance(part, File)]
    assert [(part.name, part.url) for part in files] == [
        ("document.docx", "https://example.com/document.docx")
    ]


@pytest.mark.asyncio
async def test_valid_direct_file_url_scheme_is_normalized():
    event = Event.from_payload(
        {
            "post_type": "message",
            "message_type": "private",
            "self_id": 123,
            "user_id": 456,
            "sender": {"user_id": 456, "nickname": "Tester"},
            "message_id": 1,
            "message": [
                {
                    "type": "file",
                    "data": {
                        "file": "document.docx",
                        "url": "HTTPS://example.com/document.docx",
                    },
                }
            ],
        }
    )
    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(call_action=AsyncMock())

    result = await adapter._convert_handle_message_event(event)

    adapter.bot.call_action.assert_not_awaited()
    files = [part for part in result.message if isinstance(part, File)]
    assert [(part.name, part.url) for part in files] == [
        ("document.docx", "https://example.com/document.docx")
    ]


@pytest.mark.asyncio
async def test_file_url_lookup_cancellation_propagates():
    event = Event.from_payload(
        {
            "post_type": "message",
            "message_type": "private",
            "self_id": 123,
            "user_id": 456,
            "sender": {"user_id": 456, "nickname": "Tester"},
            "message_id": 1,
            "message": [
                {
                    "type": "file",
                    "data": {"file_id": "file-id", "file": "document.docx"},
                }
            ],
        }
    )
    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(
        call_action=AsyncMock(side_effect=asyncio.CancelledError)
    )

    with pytest.raises(asyncio.CancelledError):
        await adapter._convert_handle_message_event(event)


@pytest.mark.asyncio
async def test_messages_from_same_conversation_are_enqueued_in_order():
    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter._message_locks = WeakValueDictionary()
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    committed = []

    async def fake_convert_message(event):
        if event["message_id"] == "1":
            first_started.set()
            await release_first.wait()
        return event

    async def fake_handle_msg(message):
        committed.append(message["message_id"])

    adapter.convert_message = fake_convert_message
    adapter.handle_msg = fake_handle_msg
    first = asyncio.create_task(
        adapter._handle_message_event(
            {"message_type": "private", "user_id": 456, "message_id": "1"}
        )
    )
    await first_started.wait()
    second = asyncio.create_task(
        adapter._handle_message_event(
            {"message_type": "private", "user_id": 456, "message_id": "2"}
        )
    )
    for _ in range(3):
        await asyncio.sleep(0)
    assert not second.done()
    assert committed == []

    release_first.set()
    await asyncio.gather(first, second)
    assert committed == ["1", "2"]


def test_wsr_reconnect_old_disconnect_does_not_evict_new_api_client(monkeypatch):
    import asyncio

    bot = AiocqhttpAdapter(
        {"id": "t", "ws_reverse_host": "127.0.0.1", "ws_reverse_port": 6199},
        {},
        asyncio.Queue(),
    ).bot
    old_ws, new_ws = object(), object()
    bot._wsr_api_clients["123"] = new_ws
    for ws, expected in ((old_ws, new_ws), (new_ws, None)):
        monkeypatch.setattr(
            adapter_mod,
            "websocket",
            SimpleNamespace(
                _get_current_object=lambda w=ws: w, headers={"X-Self-ID": "123"}
            ),
        )
        bot._remove_wsr_api_client()
        assert bot._wsr_api_clients.get("123") is expected


@pytest.mark.asyncio
async def test_http_post_rejected_while_authenticated_wsr_works():
    payload = {
        "post_type": "message",
        "message_type": "private",
        "sub_type": "friend",
        "self_id": 123456,
        "user_id": 456,
        "message_id": 1,
        "message": [{"type": "text", "data": {"text": "hello"}}],
        "raw_message": "hello",
        "sender": {"user_id": 456, "nickname": "Tester"},
    }
    base_cfg = {"id": "onebot", "ws_reverse_host": "127.0.0.1", "ws_reverse_port": 6199}

    for token, auth in (("", None), ("secret", None), ("secret", "Bearer secret")):
        queue: asyncio.Queue = asyncio.Queue()
        client = AiocqhttpAdapter(
            {**base_cfg, "ws_reverse_token": token}, {}, queue
        ).bot.server_app.test_client()
        headers = {"X-Self-ID": "123456", **({"Authorization": auth} if auth else {})}
        resp = await client.post("/", json=payload, headers=headers)
        assert resp.status_code == 405
        assert queue.empty()

    queue = asyncio.Queue()
    client = AiocqhttpAdapter(
        {**base_cfg, "ws_reverse_token": "secret"}, {}, queue
    ).bot.server_app.test_client()
    ws_headers = {"X-Self-ID": "123456", "X-Client-Role": "event"}
    for auth, expected_status in ((None, 401), ("Bearer wrong", 403)):
        headers = {**ws_headers, **({"Authorization": auth} if auth else {})}
        with pytest.raises(WebsocketResponseError) as exc:
            async with client.websocket("/ws", headers=headers) as ws:
                await asyncio.wait_for(ws.receive(), timeout=2.0)
        assert exc.value.response.status_code == expected_status

    async with client.websocket(
        "/ws", headers={**ws_headers, "Authorization": "Bearer secret"}
    ) as ws:
        await ws.send_json(payload)
        event = await asyncio.wait_for(queue.get(), timeout=2.0)
    assert event.message_str == "hello"


@pytest.mark.asyncio
async def test_at_segment_preserved_when_group_member_lookup_fails():
    event = Event.from_payload(
        {
            "post_type": "message",
            "message_type": "group",
            "self_id": 123,
            "user_id": 456,
            "group_id": 789,
            "sender": {"user_id": 456, "nickname": "Tester"},
            "message_id": 2,
            "message": [
                {"type": "at", "data": "bad"},
                {"type": "at", "data": {"qq": "abc"}},
                {"type": "at", "data": {"qq": "123"}},
                {"type": "at", "data": {"qq": "999999"}},
                {"type": "at", "data": {"qq": "888888"}},
                {"type": "text", "data": {"text": " hello"}},
            ],
        }
    )

    async def fake_call_action(*, action, user_id=None, **kwargs):
        if action == "get_group_member_info" and user_id == 888888:
            return {"card": "", "nickname": "Alice"}
        raise ActionFailed({"status": "failed", "retcode": 1200})

    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(call_action=AsyncMock(side_effect=fake_call_action))
    result = await adapter._convert_handle_message_event(event)

    assert adapter.bot.call_action.await_count == 4
    assert [(str(p.qq), p.name) for p in result.message if isinstance(p, At)] == [
        ("123", ""),
        ("999999", ""),
        ("888888", "Alice"),
    ]
    assert result.message_str == " @Alice(888888) hello"

    adapter.bot = SimpleNamespace(
        call_action=AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await adapter._convert_handle_message_event(event)
