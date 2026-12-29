"""Behavioral contract for runtime turns, independent of native model execution."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentRole,
    AgentSession,
    InputReceipt,
    Principal,
    PrincipalType,
    SessionState,
    TurnResult,
    TurnStatus,
    get_agent_permissions,
)
from astrbot.core.agent_chat import bind_chat_event
from astrbot.core.agent_service import AgentService
from astrbot.core.message.components import Image
from astrbot.core.pipeline.process_stage.follow_up import try_capture_follow_up
from astrbot.core.platform.astr_message_event import (
    current_message_event,
    streaming_response_event,
)
from astrbot.core.platform.message_type import MessageType


class RecordingSession(AgentSession):
    def __init__(self):
        super().__init__("conversation", runtime_name="recording")
        self.entered = asyncio.Queue()
        self.release = asyncio.Event()
        self.saved = []

    async def execute_turn(self, turn):
        await self.entered.put(turn)
        await self.release.wait()
        self.saved.append(turn.id)
        assert turn.input.content is not None
        return TurnResult(content=(PlainOutput(text=turn.input.content[0].text),))

    async def history(self):
        return list(self.saved)


def make_input(text="hello", *, sender="alice", role=AgentRole.MEMBER):
    return AgentInput(
        permissions=AgentPermissions(role),
        content=[PlainInput(text=text)],
        sender_id=sender,
    )


@pytest.mark.asyncio
async def test_queued_cancellation_does_not_release_an_earlier_turn():
    session = RecordingSession()
    assert session.state == SessionState.IDLE
    first = await session.run_turn(make_input("first"))
    assert session.state == SessionState.QUEUED
    assert session.pending_turn_count == 1
    await session.entered.get()
    assert session.state == SessionState.RUNNING
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(first.result(), 0.01)
    assert not first.done
    second = await first.follow_up(make_input("second"))
    third = await first.follow_up(make_input("third"))
    assert session.pending_turn_count == 2
    await second.cancel()
    await asyncio.sleep(0)
    assert session.entered.empty()
    session.release.set()
    assert (await first.result()).text == "first"
    assert (await third.result()).text == "third"
    assert (await second.result()).status == TurnStatus.CANCELLED
    assert session.saved == [first.id, third.id]
    assert session.state == SessionState.IDLE
    await session.close()
    assert session.state == SessionState.CLOSED


@pytest.mark.asyncio
async def test_bounded_turn_admission_keeps_order_and_reuses_cancelled_slot():
    session = RecordingSession()
    try:
        first = await session.run_turn(make_input("first"), max_pending_turns=2)
        assert await asyncio.wait_for(session.entered.get(), 1) is first

        results = await asyncio.gather(
            session.run_turn(make_input("second"), max_pending_turns=2),
            session.run_turn(make_input("third"), max_pending_turns=2),
            session.run_turn(make_input("overflow"), max_pending_turns=2),
            return_exceptions=True,
        )
        second, third, overflow = results
        assert isinstance(overflow, asyncio.QueueFull)
        assert session.pending_turn_count == 2
        assert session.active_turn is first

        await second.cancel()
        assert session.pending_turn_count == 1
        replacement = await session.run_turn(
            make_input("replacement"), max_pending_turns=2
        )
        session.release.set()
        assert (await first.result()).text == "first"
        assert (await third.result()).text == "third"
        assert (await replacement.result()).text == "replacement"
        assert session.saved == [first.id, third.id, replacement.id]
        assert session.pending_turn_count == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_idle_session_does_not_count_first_turn_as_pending_wait():
    session = RecordingSession()
    try:
        first = await session.run_turn(make_input("first"), max_pending_turns=1)
        second = await session.run_turn(make_input("second"), max_pending_turns=1)
        with pytest.raises(asyncio.QueueFull):
            await session.run_turn(make_input("overflow"), max_pending_turns=1)
        assert session.pending_turn_count == 2
        assert session.active_turn is None
        assert await asyncio.wait_for(session.entered.get(), 1) is first
        assert session.pending_turn_count == 1
        session.release.set()
        assert (await first.result()).text == "first"
        assert (await second.result()).text == "second"
        assert session.saved == [first.id, second.id]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_idle_admission_exempts_next_runnable_turn_after_cancel_request():
    session = RecordingSession()
    try:
        first = await session.run_turn(make_input("first"), max_pending_turns=1)
        first.request_stop()
        second = await session.run_turn(make_input("second"), max_pending_turns=1)
        third = await session.run_turn(make_input("third"), max_pending_turns=1)
        with pytest.raises(asyncio.QueueFull):
            await session.run_turn(make_input("overflow"), max_pending_turns=1)
        assert await asyncio.wait_for(session.entered.get(), 1) is second
        session.release.set()
        assert (await first.result()).status == TurnStatus.CANCELLED
        assert (await second.result()).text == "second"
        assert (await third.result()).text == "third"
        assert session.saved == [second.id, third.id]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_cancellation_before_runtime_entry_prevents_side_effects():
    """A cancellation between scheduling the runtime and entering it wins."""
    session = RecordingSession()
    session.release.set()
    try:
        turn = await session.run_turn(make_input())
        # Queue cancellation behind the dispatcher but ahead of its child task.
        await asyncio.create_task(turn.cancel())
        assert session.entered.empty()
        assert (await turn.result()).status == TurnStatus.CANCELLED
        assert [event.type async for event in turn.events()] == [
            "turn.started",
            "turn.finished",
        ]
        next_turn = await session.run_turn(make_input("next"))
        assert (await next_turn.result()).text == "next"
        assert session.saved == [next_turn.id]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_async_cancel_hook_prevents_queued_turn_from_running_after_slot_release():
    cancel_entered = asyncio.Event()
    cancel_release = asyncio.Event()

    class SlowCancelSession(RecordingSession):
        async def cancel_turn(self, turn) -> None:
            cancel_entered.set()
            await cancel_release.wait()

    session = SlowCancelSession()
    try:
        first = await session.run_turn(make_input("first"), max_pending_turns=1)
        assert await asyncio.wait_for(session.entered.get(), 1) is first
        second = await session.run_turn(make_input("second"), max_pending_turns=1)

        cancel_task = asyncio.create_task(second.cancel())
        await asyncio.wait_for(cancel_entered.wait(), 1)
        third = await session.run_turn(make_input("third"), max_pending_turns=1)

        session.release.set()
        assert (await first.result()).text == "first"
        assert (await second.result()).status == TurnStatus.CANCELLED
        assert (await third.result()).text == "third"
        assert session.saved == [first.id, third.id]

        cancel_release.set()
        await cancel_task
    finally:
        cancel_release.set()
        await session.close()


@pytest.mark.asyncio
async def test_close_cancels_active_and_queued_turns_without_deleting_history():
    session = RecordingSession()
    first = await session.run_turn(make_input())
    await session.entered.get()
    second = await first.follow_up(make_input())
    await session.close()
    assert (await first.result()).status == TurnStatus.CANCELLED
    assert (await second.result()).status == TurnStatus.CANCELLED
    assert not session.saved
    with pytest.raises(ValueError, match="closed"):
        await session.run_turn(make_input())


@pytest.mark.asyncio
async def test_steering_allows_other_senders_within_session_permissions():
    session = RecordingSession()
    event = SimpleNamespace(
        unified_msg_origin="test:GroupMessage:room",
        get_sender_id=lambda: "alice",
        plugins_name=None,
    )
    service = AgentService(context=None, runtimes={})
    turn = await service.start_chat_turn(
        session, make_input(), event, admit=AsyncMock(return_value=True)
    )
    await session.entered.get()

    def handle_steering(target, input):
        assert target is turn and input.sender_id == "bob"
        assert current_message_event.get() is None
        assert streaming_response_event.get() is None
        return InputReceipt()

    session.steer_turn = handle_steering
    chat = service.chat_for(turn)
    assert chat is not None and not hasattr(turn, "host")
    assert turn.steer(make_input()) is None
    assert chat.steer(make_input(), event, send_to_user=False) is None
    assert chat.steer(make_input(role=AgentRole.ADMIN), event) is None
    plugin = make_input()
    plugin.permissions = AgentPermissions(
        principal=Principal(PrincipalType.PLUGIN, "test/weather")
    )
    assert chat.steer(plugin, event) is None
    other = SimpleNamespace(
        unified_msg_origin="test:GroupMessage:other",
        get_sender_id=lambda: "bob",
        plugins_name=None,
    )
    assert chat.steer(make_input(sender="bob"), other) is None
    other.unified_msg_origin = event.unified_msg_origin
    other.plugins_name = ["other_plugin"]
    assert chat.steer(make_input(sender="bob"), other) is None
    other.plugins_name = None
    token = streaming_response_event.set(other)
    try:
        with bind_chat_event(other):
            receipt = chat.steer(make_input(sender="bob"), other)
            assert current_message_event.get() is other
            assert streaming_response_event.get() is other
    finally:
        streaming_response_event.reset(token)
    assert receipt is not None
    receipt.resolve(False)
    session.release.set()
    await turn.result()
    assert service.chat_for(turn) is None
    assert chat.steer(make_input(), event) is None
    await session.close()


def test_group_follow_up_skips_different_or_missing_sender():
    chat = SimpleNamespace(
        turn=SimpleNamespace(id="t1", input=make_input(sender="alice")),
        steer=MagicMock(return_value=None),
    )

    def make_event(sender_id: str, msg_type: MessageType = MessageType.GROUP_MESSAGE):
        return SimpleNamespace(
            get_extra=lambda *_: None,
            get_sender_id=lambda: sender_id,
            get_self_id=lambda: "bot",
            get_message_type=lambda: msg_type,
            get_message_str=lambda: "hi",
            get_message_outline=lambda: "hi",
            message_obj=SimpleNamespace(message=[]),
            role="member",
        )

    assert try_capture_follow_up(make_event("bob"), chat) is None
    assert try_capture_follow_up(make_event(""), chat) is None
    chat.steer.assert_not_called()

    try_capture_follow_up(make_event("alice"), chat)
    try_capture_follow_up(make_event("bob", MessageType.FRIEND_MESSAGE), chat)
    assert chat.steer.call_count == 2


def test_image_follow_up_skips_steering_to_preserve_attachment():
    chat = SimpleNamespace(
        turn=SimpleNamespace(id="t1", input=make_input(sender="alice")),
        steer=MagicMock(return_value=None),
    )
    event = SimpleNamespace(
        get_extra=lambda *_: None,
        get_sender_id=lambda: "alice",
        get_self_id=lambda: "bot",
        get_message_type=lambda: MessageType.FRIEND_MESSAGE,
        get_message_str=lambda: "",
        get_message_outline=lambda: "[图片]",
        message_obj=SimpleNamespace(message=[Image(file="photo.png")]),
        role="member",
    )

    assert try_capture_follow_up(event, chat) is None
    chat.steer.assert_not_called()


def test_permissions_respect_api_key_administrator_ceiling():
    event = SimpleNamespace(role="admin", get_extra=lambda key: False)
    assert not AgentPermissions.from_event(event).is_admin
    event.get_extra = lambda key: None
    assert AgentPermissions.from_event(event).is_admin


@pytest.mark.asyncio
async def test_cancelled_receipt_waiter_cannot_lose_a_committed_input():
    receipt = InputReceipt()

    async def wait():
        return await receipt

    waiter = asyncio.create_task(wait())
    await asyncio.sleep(0)
    waiter.cancel()
    await asyncio.gather(waiter, return_exceptions=True)
    assert not receipt.done()
    receipt.resolve(True)
    assert await receipt


def test_explicit_permissions_override_mutable_event_role():
    context = SimpleNamespace(
        context=SimpleNamespace(
            permissions=AgentPermissions(AgentRole.MEMBER),
            event=SimpleNamespace(role="admin", get_extra=lambda _: None),
        )
    )
    assert not get_agent_permissions(context).is_admin


@pytest.mark.asyncio
async def test_repeated_close_waits_for_cleanup_without_cancelling_it_twice():
    session = RecordingSession()
    cleaning, release_cleanup = asyncio.Event(), asyncio.Event()

    async def execute(turn):
        await session.entered.put(turn)
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release_cleanup.wait()

    session.execute_turn = execute
    turn = await session.run_turn(make_input())
    await session.entered.get()
    first_close = asyncio.create_task(session.close())
    await asyncio.wait_for(cleaning.wait(), 1)
    second_close = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    assert not first_close.done() and not second_close.done()
    release_cleanup.set()
    await asyncio.wait_for(asyncio.gather(first_close, second_close), 1)
    assert (await turn.result()).status == TurnStatus.CANCELLED
