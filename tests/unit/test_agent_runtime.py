"""Behavioral contract for runtime turns, independent of native model execution."""

import asyncio
from types import SimpleNamespace

import pytest

from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.output import PlainOutput
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    AgentRole,
    AgentSession,
    InputReceipt,
    SessionState,
    TurnResult,
    TurnStatus,
    get_agent_permissions,
)


class RecordingSession(AgentSession):
    def __init__(self):
        super().__init__("conversation", "test:FriendMessage:alice")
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
    event = SimpleNamespace(
        unified_msg_origin="test:FriendMessage:alice",
        get_sender_id=lambda: sender,
        plugins_name=None,
    )
    return AgentInput(event, AgentPermissions(role), [PlainInput(text=text)])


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
async def test_steering_enforces_reply_envelope_and_session_permissions():
    session = RecordingSession()
    session.umo = "test:GroupMessage:room-1"
    first_input = make_input(sender="alice")
    first_input.event.unified_msg_origin = "test:GroupMessage:room-1"
    turn = await session.run_turn(first_input)
    await session.entered.get()
    session.steer_turn = lambda target, input: InputReceipt()

    def make_group_input(*, sender="alice", role=AgentRole.MEMBER, plugins=None):
        inp = make_input(sender=sender, role=role)
        inp.event.unified_msg_origin = "test:GroupMessage:room-1"
        inp.event.plugins_name = plugins
        return inp

    assert turn.steer(make_group_input(role=AgentRole.ADMIN)) is None
    other_session = make_input(sender="alice")
    other_session.event.unified_msg_origin = "test:GroupMessage:other"
    assert turn.steer(other_session) is None
    assert turn.steer(make_group_input(plugins=["other_plugin"])) is None
    # Different sender in a shared group must NOT hijack the active turn's envelope.
    assert turn.steer(make_group_input(sender="bob")) is None
    # Same sender within matching permissions may steer.
    receipt = turn.steer(make_group_input(sender="alice"))
    assert receipt is not None
    receipt.resolve(False)
    session.release.set()
    await turn.result()
    assert turn.steer(make_group_input(sender="alice")) is None
    await session.close()


@pytest.mark.asyncio
async def test_submit_preserves_fifo_order_when_steer_is_unconsumed():
    class SteerableRecordingSession(RecordingSession):
        def __init__(self):
            super().__init__()
            self.umo = "test:GroupMessage:room-1"
            self.receipts: list[InputReceipt] = []
            self.order: list[str] = []

        def steer_turn(self, turn, input):
            receipt = InputReceipt()
            self.receipts.append(receipt)
            return receipt

        async def execute_turn(self, turn):
            self.order.append(turn.input.content[0].text)
            await self.entered.put(turn)
            await self.release.wait()
            for r in self.receipts:
                if not r.done():
                    r.resolve(False)
            return TurnResult(content=(PlainOutput(text=turn.input.content[0].text),))

    session = SteerableRecordingSession()

    def group_input(text, sender):
        inp = make_input(text, sender=sender)
        inp.event.unified_msg_origin = "test:GroupMessage:room-1"
        return inp

    first = await session.submit(group_input("t1-alice", "alice"))
    await session.entered.get()

    # Same-sender steer offered to t1, followed by a cross-sender queued turn.
    second = await session.submit(group_input("t2-alice-steer", "alice"))
    third = await session.submit(group_input("t3-bob", "bob"))
    assert second.steer is not None
    assert third.steer is None
    # Pending steer fallback is not double-counted while steer is still in flight.
    assert session.pending_turn_count == 1

    # Release t1 without consuming t2's steer: t2 must run strictly before t3.
    session.release.set()
    assert not await second.steer.receipt
    assert (await first.turn.result()).text == "t1-alice"
    assert (await second.turn.result()).text == "t2-alice-steer"
    assert (await third.turn.result()).text == "t3-bob"
    assert session.order == ["t1-alice", "t2-alice-steer", "t3-bob"]
    await session.close()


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
