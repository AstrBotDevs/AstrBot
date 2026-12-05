from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from astrbot.api.platform import Group
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)


@pytest.mark.asyncio
async def test_aiocqhttp_get_group_enriches_inbound_group():
    event = AiocqhttpMessageEvent.__new__(AiocqhttpMessageEvent)
    event.message_obj = SimpleNamespace(
        group=Group(group_id="123", group_name="Inbound name"),
        group_id="123",
        self_id="bot-1",
    )
    event.bot = SimpleNamespace(
        call_action=AsyncMock(
            side_effect=[
                {"group_name": "Fetched name", "member_count": 2},
                [
                    {"user_id": 1, "role": "owner", "nickname": "Owner"},
                    {"user_id": 2, "role": "admin", "nickname": "Admin"},
                ],
            ],
        )
    )

    group = await event.get_group()

    assert group.group_name == "Fetched name"
    assert group.group_owner == "1"
    assert group.group_admins == ["2"]
    assert group.member_count == 2
    assert [member.user_id for member in group.members] == ["1", "2"]


@pytest.mark.asyncio
async def test_aiocqhttp_get_group_keeps_partial_info_when_members_fail():
    event = AiocqhttpMessageEvent.__new__(AiocqhttpMessageEvent)
    event.message_obj = SimpleNamespace(
        group=Group(group_id="123", group_name="Inbound name"),
        group_id="123",
        self_id="bot-1",
    )
    event.bot = SimpleNamespace(
        call_action=AsyncMock(
            side_effect=[
                {"group_name": "Fetched name", "member_count": 8},
                RuntimeError("member API unavailable"),
            ],
        )
    )

    group = await event.get_group()

    assert group.group_name == "Fetched name"
    assert group.member_count == 8
    assert group.members is None


@pytest.mark.asyncio
async def test_aiocqhttp_get_group_keeps_inbound_info_when_group_info_fails():
    event = AiocqhttpMessageEvent.__new__(AiocqhttpMessageEvent)
    event.message_obj = SimpleNamespace(
        group=Group(group_id="123", group_name="Inbound name"),
        group_id="123",
        self_id="bot-1",
    )
    event.bot = SimpleNamespace(
        call_action=AsyncMock(
            side_effect=[
                RuntimeError("group API unavailable"),
                [],
            ],
        )
    )

    group = await event.get_group()

    assert group is event.message_obj.group
    assert group.group_name == "Inbound name"
    assert group.member_count == 0
    assert group.members == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("group_id", "expected_api_group_id"),
    [
        (456, 456),
        ("room-alpha", "room-alpha"),
    ],
)
async def test_aiocqhttp_get_group_honors_explicit_group_id(
    group_id,
    expected_api_group_id,
):
    event = AiocqhttpMessageEvent.__new__(AiocqhttpMessageEvent)
    event.message_obj = SimpleNamespace(
        group=Group(group_id="123", group_name="Current group"),
        group_id="123",
        self_id="bot-1",
    )
    event.bot = SimpleNamespace(
        call_action=AsyncMock(
            side_effect=[
                {"group_name": "Explicit group", "member_count": 0},
                [],
            ],
        )
    )

    group = await event.get_group(group_id=group_id)

    assert group.group_id == str(group_id)
    assert group.group_name == "Explicit group"
    assert group is not event.message_obj.group
    assert event.bot.call_action.await_args_list == [
        call(
            "get_group_info",
            group_id=expected_api_group_id,
            self_id="bot-1",
        ),
        call(
            "get_group_member_list",
            group_id=expected_api_group_id,
            self_id="bot-1",
        ),
    ]


@pytest.mark.asyncio
async def test_aiocqhttp_result_store_guard_ignores_done_and_cancelled_futures():
    import asyncio

    import aiocqhttp
    from aiocqhttp.api_impl import ResultStore

    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
        AiocqhttpAdapter,
        _patch_aiocqhttp_result_store,
    )

    original_add = ResultStore.add
    seq_cancelled = 990001
    seq_done = 990002
    try:
        # Adapter initialization installs the guard automatically.
        AiocqhttpAdapter(
            platform_config={
                "id": "qq-test",
                "ws_reverse_host": "127.0.0.1",
                "ws_reverse_port": 6199,
            },
            platform_settings={},
            event_queue=asyncio.Queue(),
        )
        guarded_add = ResultStore.add
        assert getattr(guarded_add, "_astrbot_guarded", False) is True
        # Idempotent on repeated calls.
        _patch_aiocqhttp_result_store()
        assert ResultStore.add == guarded_add
        assert aiocqhttp.ResultStore is ResultStore

        loop = asyncio.get_running_loop()

        cancelled_future = loop.create_future()
        cancelled_future.cancel()
        ResultStore._futures[seq_cancelled] = cancelled_future

        # Must not raise InvalidStateError or remove the entry owned by fetch().
        aiocqhttp.ResultStore.add(
            {"echo": {"seq": seq_cancelled}, "status": "ok", "data": {}}
        )
        assert seq_cancelled in ResultStore._futures
        assert cancelled_future.cancelled()

        pending_future = loop.create_future()
        ResultStore._futures[seq_done] = pending_future
        first_payload = {"echo": {"seq": seq_done}, "status": "ok", "data": {"id": 1}}
        duplicate_payload = {
            "echo": {"seq": seq_done},
            "status": "ok",
            "data": {"id": 2},
        }
        ResultStore.add(first_payload)
        assert pending_future.result() == first_payload

        # Duplicate echo after completion must not raise InvalidStateError.
        ResultStore.add(duplicate_payload)
        assert seq_done in ResultStore._futures
        assert pending_future.result() == first_payload

        # Non-dict JSON payloads and malformed echo fields must be ignored safely.
        ResultStore.add(["unexpected"])
        ResultStore.add({"echo": "not-a-dict", "status": "ok"})
        ResultStore.add({"echo": {"seq": "not-an-int"}, "status": "ok"})
        ResultStore.add({"echo": {"seq": True}, "status": "ok"})
    finally:
        ResultStore._futures.pop(seq_cancelled, None)
        ResultStore._futures.pop(seq_done, None)
        ResultStore.add = original_add
