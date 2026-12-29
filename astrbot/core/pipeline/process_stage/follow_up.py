from __future__ import annotations

import asyncio
from dataclasses import dataclass

from astrbot.core.agent.input import PlainInput
from astrbot.core.agent.runtime import (
    AgentInput,
    AgentPermissions,
    InputReceipt,
)
from astrbot.core.agent_chat import ActiveChat
from astrbot.core.message.components import Image, Reply
from astrbot.core.message.mention_render import follow_up_text
from astrbot.core.platform.astr_message_event import AstrMessageEvent
from astrbot.core.platform.message_type import MessageType

_FOLLOW_UP_ORDER_STATE: dict[str, dict[str, object]] = {}
"""UMO-level follow-up order state.

State fields:
- `statuses`: seq -> {"pending"|"active"|"consumed"|"finished"}
- `next_order`: monotonically increasing sequence allocator
- `next_turn`: next sequence allowed to proceed when not consumed
"""


@dataclass(slots=True)
class FollowUpCapture:
    umo: str
    receipt: InputReceipt
    order_seq: int
    monitor_task: asyncio.Task[None] | None = None
    target_run_id: str | None = None
    release_on_enqueue: bool = False


def _get_follow_up_order_state(umo: str) -> dict[str, object]:
    state = _FOLLOW_UP_ORDER_STATE.get(umo)
    if state is None:
        state = {
            "condition": asyncio.Condition(),
            # Sequence status map for strict in-order resume after unresolved follow-ups.
            "statuses": {},
            # Stable allocator for arrival order; never decreases for the same UMO state.
            "next_order": 0,
            # The sequence currently allowed to continue main internal flow.
            "next_turn": 0,
        }
        _FOLLOW_UP_ORDER_STATE[umo] = state
    return state


def _advance_follow_up_turn_locked(state: dict[str, object]) -> None:
    # Skip slots that are already handled, and stop at the first unfinished slot.
    statuses = state["statuses"]
    assert isinstance(statuses, dict)
    next_turn = state["next_turn"]
    assert isinstance(next_turn, int)

    while True:
        curr = statuses.get(next_turn)
        if curr in ("consumed", "finished"):
            statuses.pop(next_turn, None)
            next_turn += 1
            continue
        break

    state["next_turn"] = next_turn


def _allocate_follow_up_order(umo: str) -> int:
    state = _get_follow_up_order_state(umo)
    next_order = state["next_order"]
    assert isinstance(next_order, int)
    seq = next_order
    state["next_order"] = seq + 1
    statuses = state["statuses"]
    assert isinstance(statuses, dict)
    statuses[seq] = "pending"
    return seq


async def _mark_follow_up_consumed(umo: str, seq: int) -> None:
    state = _FOLLOW_UP_ORDER_STATE.get(umo)
    if not state:
        return
    condition = state["condition"]
    assert isinstance(condition, asyncio.Condition)
    async with condition:
        statuses = state["statuses"]
        assert isinstance(statuses, dict)
        if seq in statuses and statuses[seq] != "finished":
            statuses[seq] = "consumed"
        _advance_follow_up_turn_locked(state)
        condition.notify_all()

        if not statuses:
            _FOLLOW_UP_ORDER_STATE.pop(umo, None)


async def _activate_and_wait_follow_up_turn(umo: str, seq: int) -> None:
    state = _FOLLOW_UP_ORDER_STATE.get(umo)
    if not state:
        return
    condition = state["condition"]
    assert isinstance(condition, asyncio.Condition)
    async with condition:
        statuses = state["statuses"]
        assert isinstance(statuses, dict)
        if seq in statuses:
            statuses[seq] = "active"

        # Strict ordering: only the head (`next_turn`) can continue.
        while True:
            next_turn = state["next_turn"]
            assert isinstance(next_turn, int)
            if next_turn == seq:
                break
            await condition.wait()


async def _finish_follow_up_turn(umo: str, seq: int) -> None:
    state = _FOLLOW_UP_ORDER_STATE.get(umo)
    if not state:
        return
    condition = state["condition"]
    assert isinstance(condition, asyncio.Condition)
    async with condition:
        statuses = state["statuses"]
        assert isinstance(statuses, dict)
        if seq in statuses:
            statuses[seq] = "finished"
        _advance_follow_up_turn_locked(state)
        condition.notify_all()

        if not statuses:
            _FOLLOW_UP_ORDER_STATE.pop(umo, None)


async def _monitor_follow_up_ticket(
    umo: str,
    receipt: InputReceipt,
    order_seq: int,
) -> None:
    """Release captured ordering only after runtime confirms consumption.

    Args:
        umo: Source whose input arrival order is tracked by Core.
        receipt: Runtime-owned durable-consumption acknowledgment.
        order_seq: Core admission order of this input.
    """
    if await receipt:
        await _mark_follow_up_consumed(umo, order_seq)


def _has_image_attachment(event: AstrMessageEvent) -> bool:
    if getattr(event.get_extra("provider_request"), "image_urls", None):
        return True
    stack = list(event.message_obj.message)
    while stack:
        part = stack.pop()
        if isinstance(part, Image):
            return True
        if isinstance(part, Reply) and part.chain:
            stack.extend(part.chain)
    return False


def _has_queued_follow_up(umo: str, chat: ActiveChat) -> bool:
    session = getattr(chat.turn, "session", None)
    if session is not None and session.pending_turn_count > 0:
        return True
    state = _FOLLOW_UP_ORDER_STATE.get(umo)
    if not state:
        return False
    statuses = state["statuses"]
    assert isinstance(statuses, dict)
    return any(status in ("queuing", "active") for status in statuses.values())


def try_capture_follow_up(
    event: AstrMessageEvent, chat: ActiveChat | None = None
) -> FollowUpCapture | None:
    """Offer input to the exact active turn without inspecting a native runner.

    Args:
        event: Incoming message whose caller identity and role remain explicit.
        chat: Exact active turn of this input's selected conversation.

    Returns:
        A capture to await, or None when this input must open a separate turn.
    """
    if chat is None or event.get_extra("agent_stop_requested"):
        return None
    sender_id = event.get_sender_id()
    if event.get_message_type() == MessageType.GROUP_MESSAGE and (
        not sender_id or sender_id != chat.turn.input.sender_id
    ):
        return None
    umo = getattr(event, "unified_msg_origin", "")
    if _has_image_attachment(event) or (umo and _has_queued_follow_up(umo, chat)):
        chat_event = getattr(chat, "event", None)
        if chat_event is not None and (
            chat_event.unified_msg_origin != umo
            or chat_event.plugins_name != event.plugins_name
        ):
            return None
        permissions = AgentPermissions.from_event(event)
        target_permissions = chat.turn.input.permissions
        if (
            permissions.role != target_permissions.role
            or permissions.scope_principal != target_permissions.scope_principal
        ):
            return None
        event.set_extra("_allow_follow_up_without_wake_prefix", True)
        seq = _allocate_follow_up_order(umo)
        statuses = _FOLLOW_UP_ORDER_STATE[umo]["statuses"]
        assert isinstance(statuses, dict)
        statuses[seq] = "queuing"
        receipt = InputReceipt()
        receipt.resolve(False)
        return FollowUpCapture(
            umo=umo,
            receipt=receipt,
            order_seq=seq,
            monitor_task=None,
            target_run_id=chat.turn.id,
            release_on_enqueue=True,
        )
    text, reminder = follow_up_text(event)
    receipt = chat.steer(
        AgentInput(
            permissions=AgentPermissions.from_event(event),
            sender_id=sender_id,
            content=[PlainInput.model_construct(text=text)],
            temporary_text=reminder,
        ),
        event,
    )
    if receipt is None:
        return None
    seq = _allocate_follow_up_order(event.unified_msg_origin)
    monitor = asyncio.create_task(
        _monitor_follow_up_ticket(event.unified_msg_origin, receipt, seq)
    )
    return FollowUpCapture(
        umo=event.unified_msg_origin,
        receipt=receipt,
        order_seq=seq,
        monitor_task=monitor,
        target_run_id=chat.turn.id,
    )


async def prepare_follow_up_capture(capture: FollowUpCapture) -> tuple[bool, bool]:
    """Return `(consumed_marked, activated)` for internal stage branch handling."""
    if await capture.receipt:
        await _mark_follow_up_consumed(capture.umo, capture.order_seq)
        return True, False
    await _activate_and_wait_follow_up_turn(capture.umo, capture.order_seq)
    return False, True


async def finalize_follow_up_capture(
    capture: FollowUpCapture,
    *,
    activated: bool,
    consumed_marked: bool,
) -> None:
    try:
        # Best-effort cancellation: monitor task is auxiliary and should not leak.
        if capture.monitor_task is not None and not capture.monitor_task.done():
            capture.monitor_task.cancel()
            await asyncio.gather(capture.monitor_task, return_exceptions=True)
    finally:
        if activated:
            await _finish_follow_up_turn(capture.umo, capture.order_seq)
        elif not consumed_marked:
            await _mark_follow_up_consumed(capture.umo, capture.order_seq)
