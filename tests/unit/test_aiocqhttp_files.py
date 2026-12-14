from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from aiocqhttp import Event

import astrbot.api  # noqa: F401  # Initialize API before platform adapters.
from astrbot.core.message.components import File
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
async def test_at_segment_preserved_when_group_member_lookup_fails():
    import asyncio

    from aiocqhttp.exceptions import ActionFailed

    from astrbot.core.message.components import At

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
                {"type": "at", "data": None},
                {"type": "at", "data": {"qq": "123"}},
                {"type": "at", "data": {"qq": "999999"}},
                {"type": "at", "data": {"qq": "888888"}},
                {"type": "text", "data": {"text": " hello"}},
            ],
        }
    )

    async def fake_call_action(*, action, user_id=None, **kwargs):
        if action == "get_group_member_info" and user_id in {123, 999999}:
            raise ActionFailed({"status": "failed", "retcode": 1200})
        if action == "get_group_member_info" and user_id == 888888:
            return {"card": "", "nickname": "Alice"}
        if action == "get_stranger_info" and user_id == 888888:
            raise ActionFailed({"status": "failed", "retcode": 1200})
        raise AssertionError(f"unexpected action {action} for {user_id}")

    adapter = AiocqhttpAdapter.__new__(AiocqhttpAdapter)
    adapter.bot = SimpleNamespace(call_action=AsyncMock(side_effect=fake_call_action))

    result = await adapter._convert_handle_message_event(event)

    ats = [part for part in result.message if isinstance(part, At)]
    assert [(str(part.qq), part.name) for part in ats] == [
        ("123", ""),
        ("999999", ""),
        ("888888", "Alice"),
    ]
    assert "hello" in result.message_str
    assert "@Alice(888888)" in result.message_str

    # Task cancellation must propagate rather than being swallowed.
    adapter.bot = SimpleNamespace(
        call_action=AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await adapter._convert_handle_message_event(event)
